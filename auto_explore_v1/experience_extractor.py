"""experience_extractor.py - 基于 LLM 的测试经验提取器

把 auto_explore_v1 生成的 trace_storage JSON 总结成结构化测试经验.

输入: trace_storage JSON 文件, 形如:
    {
      "metadata": {hash, method, test_task, result, timestamp, app_name},
      "test_task": "...",
      "trace": [
        {types, observation, reflection, expectation, action}, ...
      ],
      "bug_reports": [...]
    }

输出 (单个 trace 提取的增量经验, delta experience):
    {
      "state_summary": {
        "page_pattern": "",     # 界面类型
        "description": ""       # 界面描述
      },
      "experiences": [          # 1~2 条经验
        {
          "strategy_type": "",
          "target_widget": "",
          "strategy_description": "",
          "purpose": "",
          "reference_path": [],
          "oracle": [],
          "widget_experience": [],
          "failure_experience": []
        }
      ]
    }

Merge 后聚合经验 (aggregated experience / database 存储):
    {
      "state_id": "state_001",
      "state_summary": { "page_pattern": "", "description": "" },
      "experiences": [ ... ]   # N 条经验
    }

注意:
- Extractor 与 Database 的 schema 完全一样 (state_summary + experiences[]),
  唯一区别是 experiences 数量: Extractor 1~2 条, Database N 条.
- Database 在 state 级额外有 state_id.

用法:
    # 提取单个 trace 文件
    python -m auto_explore_v1.experience_extractor <trace_json_path>

    # 提取某 app 所有 trace (遍历 trace_storage 目录)
    python -m auto_explore_v1.experience_extractor --app broccoli \\
        --trace_dir experiments-explore-v1/broccoli

    # 指定输出文件 / 模型
    python -m auto_explore_v1.experience_extractor trace.json --output exp.json \\
        --model qwen-vl-plus
"""
import argparse
import json
import re
import sys
from pathlib import Path
from typing import Optional

from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.llm.run_llm import run_llm

# config 单例 + api_keys 加载 + prompt 加载, 统一复用 aloha_act (见 prompts.py)
from .prompts import load_prompt, render_prompt, config, load_api_keys

# Windows 控制台默认 GBK, 打印 emoji/中文 会 UnicodeEncodeError; 强制 utf-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


# ───────────────────────── Prompt ─────────────────────────

_SYSTEM_PROMPT = load_prompt("experience_extractor/system.txt")


def _build_user_message(trace_data: dict) -> str:
    """把 trace dict 压成给 LLM 的 user 文本"""
    md = trace_data.get("metadata", {})
    trace = trace_data.get("trace", [])
    bug_reports = trace_data.get("bug_reports", [])

    # 精简 trace, 只留 LLM 需要的字段, 省 token
    trace_compact = []
    for i, step in enumerate(trace):
        trace_compact.append({
            "step": i,
            "types": step.get("types", ""),
            "observation": step.get("observation", ""),
            "reflection": step.get("reflection", ""),
            "expectation": step.get("expectation", ""),
            "action": step.get("action", ""),
        })

    payload = {
        "metadata": md,
        "test_task": trace_data.get("test_task", ""),
        "trace": trace_compact,
        "bug_reports": bug_reports,
    }
    return render_prompt("experience_extractor/user.txt", trace_json=json.dumps(payload, ensure_ascii=False, indent=2))


# ───────────────────────── 核心提取 ─────────────────────────

def extract_experiences(
    trace_data: dict,
    model: Optional[str] = None,
    api_keys: Optional[dict] = None,
    max_tokens: Optional[int] = None,
    temperature: float = 0,
) -> dict:
    """从单个 trace dict 提取增量经验 (delta experience).

    Args:
        trace_data: trace_storage JSON 解析出的 dict
        model: LLM 模型名, None 则从 config.yaml 读 experience_extractor_model
        api_keys: api_keys dict, None 则自动加载
        max_tokens: 单次 LLM 调用 token 上限, None 则读 config.yaml 的 experience_extractor_max_tokens (兜底 2048)
    Returns:
        delta dict: {"state_summary": {"page_pattern": ..., "description": ...}, "experiences": [...]}
    """
    if api_keys is None:
        api_keys = load_api_keys()
    llm = model or config.get("experience_extractor_model", "qwen-vl-plus")
    toks = max_tokens if max_tokens is not None else config.get("experience_extractor_max_tokens", 2048)

    llm_timeout = int(config.get("llm_timeout", 60) or 0) or None
    user_msg = _build_user_message(trace_data)
    text, _usage = run_llm(
        messages=user_msg,
        system=_SYSTEM_PROMPT,
        llm=llm,
        max_tokens=toks,
        temperature=temperature,
        api_keys=api_keys,
        response_format={"type": "json_object"},
        timeout=llm_timeout,
    )

    return _parse_experiences(text)


def _parse_experiences(text: str) -> dict:
    """解析 LLM 返回的 JSON 文本为 delta experience 结构 (容错).

    新 prompt 输出顶层格式:
      { "state_summary": {"page_pattern": ..., "description": ...},
        "experiences": [...] }
    每个 experience 字段:
      strategy_type / target_widget / strategy_description / purpose /
      reference_path / oracle / widget_experience / failure_experience
    若 LLM 误返回旧格式 (state_context/testing_strategy) 或列表, 也做兼容.
    """
    empty_delta = {"state_summary": {"page_pattern": "", "description": ""}, "experiences": []}
    if not text or not text.strip():
        return empty_delta
    text = text.strip()

    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end == -1 or end <= start:
            print(f"⚠️ LLM 返回无法解析为 JSON:\n{text[:200]}...")
            return empty_delta
        try:
            obj = json.loads(text[start:end + 1])
        except json.JSONDecodeError as e:
            print(f"⚠️ JSON 解析失败: {e}\n{text[:200]}...")
            return empty_delta

    if isinstance(obj, list):
        # LLM 误返回列表: 当成 experiences, state_summary 为空
        delta = {
            "state_summary": {"page_pattern": "", "description": ""},
            "experiences": [_migrate_old_experience(e) for e in obj if isinstance(e, dict)],
        }
    elif isinstance(obj, dict):
        # 兼容旧单条经验格式 (state_context + testing_strategy)
        if "state_context" in obj or "testing_strategy" in obj:
            delta = {
                "state_summary": _extract_state_summary(obj),
                "experiences": [_migrate_old_experience(obj)],
            }
        # 兼容旧 wrapper
        elif "experience" in obj and isinstance(obj["experience"], dict):
            exp = _migrate_old_experience(obj["experience"])
            delta = {
                "state_summary": _extract_state_summary(obj),
                "experiences": [exp],
            }
        # 新格式
        elif "state_summary" in obj or "experiences" in obj:
            delta = {
                "state_summary": _extract_state_summary(obj),
                "experiences": [
                    _normalize_experience(e)
                    for e in obj.get("experiences", []) if isinstance(e, dict)
                ],
            }
        else:
            # 未知结构, 当作单条 experience 保留
            delta = {
                "state_summary": {"page_pattern": "", "description": ""},
                "experiences": [_normalize_experience(obj)],
            }
    else:
        return empty_delta

    # 校验 + 过滤无效 experience
    valid = []
    for e in delta["experiences"]:
        missing = _validate_experience(e)
        if missing:
            print(f"⚠️ 经验缺核心字段 {missing}, 跳过: {e}")
            continue
        valid.append(e)
    delta["experiences"] = valid
    return delta


def _extract_state_summary(obj: dict) -> dict:
    """从各种旧/新格式中统一提取 state_summary"""
    if "state_summary" in obj and isinstance(obj["state_summary"], dict):
        ss = obj["state_summary"]
        return {
            "page_pattern": ss.get("page_pattern", ""),
            "description": ss.get("description", ""),
        }
    # 兼容旧 state_context
    sc = obj.get("state_context", {}) if isinstance(obj, dict) else {}
    if not isinstance(sc, dict):
        sc = {}
    return {
        "page_pattern": sc.get("page_pattern", ""),
        "description": sc.get("state_description", ""),
    }


def _migrate_old_experience(e: dict) -> dict:
    """把旧格式经验 (state_context/testing_strategy) 迁移到新格式"""
    if not isinstance(e, dict):
        return _normalize_experience({})

    # 旧 testing_strategy -> 新 strategy_type / target_widget / strategy_description / purpose
    ts = e.get("testing_strategy", {})
    if not isinstance(ts, dict):
        ts = {}
    migrated = {
        "strategy_type": ts.get("name", ""),
        "target_widget": ts.get("target_widget", ""),
        "strategy_description": ts.get("description", ""),
        "purpose": ts.get("purpose", ""),
        "reference_path": e.get("reference_path", []),
        "oracle": e.get("oracle", []),
        "widget_experience": e.get("widget_experience", []),
        "failure_experience": e.get("failure_experience", []),
    }
    return _normalize_experience(migrated)


# 新 schema 单条 experience 的核心必填字段 (缺这些判定为无效经验, 丢弃)
# reference_path / oracle / failure_experience 等缺失可补默认值.
_CORE_FIELDS = {
    "strategy_type",
    "target_widget",
}


def _validate_experience(e: dict) -> set:
    """校验单条经验, 返回缺失的【核心】字段集合 (空集=通过).

    非核心字段缺失不丢弃, 会在 _normalize_experience 里补默认值.
    """
    return _CORE_FIELDS - set(e.keys())


def _normalize_experience(e: dict) -> dict:
    """补全 experience 所有字段默认值, 保证输出 schema 完整 (原地修改并返回)"""
    e.setdefault("strategy_type", "")
    e.setdefault("target_widget", "")
    e.setdefault("strategy_description", "")
    e.setdefault("purpose", "")
    e.setdefault("reference_path", [])
    e.setdefault("oracle", [])
    e.setdefault("widget_experience", [])
    e.setdefault("failure_experience", [])
    return e


# ───────────────────────── Markdown 解析 (droidagent report) ─────────────────────────

def parse_markdown_report(md_text: str, md_path: str | Path = "") -> dict:
    """把 droidagent 的 markdown report 解析成 trace_storage 兼容的 dict.

    markdown 格式:
        # <任务描述>
        * Task Result: **SUCCESS/FAILURE**
        * Task Summary: <总结>
        ## Action N
        * Action: <动作描述>
        ```json
        {'action_type': 'touch', ...}   (单引号 dict)
        ```
        ### State Change
        <img src="...prev..." /> ➡️ <img src="...next..." />
        * Observation: <观察描述>

    转成:
        {
          "metadata": {test_task, result, app_name, source},
          "test_task": "...",
          "trace": [
            {types, observation, reflection, expectation, action, prev_screenshot, next_screenshot}
          ],
          "bug_reports": []
        }
    """
    md_path = Path(md_path) if md_path else Path("")
    app_name = ""
    if md_path.parent.parent.name and md_path.parent.name:
        # reports/<app>/task_N.md → app = parent.name
        app_name = md_path.parent.name

    lines = md_text.splitlines()

    # 1. 标题 (第 1 行 # 开头) → test_task
    test_task = ""
    for line in lines:
        if line.startswith("# "):
            test_task = line[2:].strip()
            break

    # 2. Task Result
    result = "unknown"
    for line in lines:
        low = line.lower()
        if "task result" in low:
            if "green" in low or "success" in low:
                result = "pass"
            elif "red" in low or "failure" in low:
                result = "fail"
            break

    # 3. Task Summary
    task_summary = ""
    for line in lines:
        if line.strip().startswith("* Task Summary:"):
            task_summary = line.split("Task Summary:", 1)[1].strip()
            break

    # 4. 解析每个 Action 块
    trace = []
    # 按 "## Action" 分块
    action_blocks = re.split(r"(?=^## Action \d+)", md_text, flags=re.MULTILINE)
    for block in action_blocks:
        if not block.strip().startswith("## Action"):
            continue
        step = _parse_action_block(block)
        if step:
            trace.append(step)

    metadata = {
        "test_task": test_task,
        "result": result,
        "app_name": app_name,
        "source": "droidagent_markdown",
        "task_summary": task_summary,
    }
    return {
        "metadata": metadata,
        "test_task": test_task,
        "trace": trace,
        "bug_reports": [],
    }


def _parse_action_block(block: str) -> dict | None:
    """解析单个 Action 块, 返回 trace step dict."""
    # Action 描述行
    action_desc = ""
    action_json = None
    observation = ""
    prev_screenshot = ""
    next_screenshot = ""

    lines = block.splitlines()
    in_json_block = False
    json_lines = []
    for line in lines:
        stripped = line.strip()
        # Action 描述
        if stripped.startswith("* Action:"):
            action_desc = stripped[len("* Action:"):].strip()
        # json 代码块
        elif stripped.startswith("```json") or stripped.startswith("```"):
            if not in_json_block:
                in_json_block = True
                json_lines = []
            else:
                in_json_block = False
                raw = "\n".join(json_lines).strip()
                action_json = _parse_loose_json(raw)
        elif in_json_block:
            json_lines.append(line)
        # Observation
        elif "Observation:" in stripped:
            # 去掉 <span ...> 包裹
            obs = re.sub(r"<[^>]+>", "", stripped)
            obs = obs.split("Observation:", 1)[1].strip()
            observation = obs
        # 截图
        elif "<img" in stripped:
            for img_match in re.finditer(r'src="([^"]+)"', stripped):
                path = img_match.group(1).lstrip("/")
                if not prev_screenshot:
                    prev_screenshot = path
                else:
                    next_screenshot = path

    if not action_json and not action_desc:
        return None

    return {
        "types": "action",
        "observation": observation,
        "reflection": "",
        "expectation": action_desc,
        "action": action_json or action_desc,
        "prev_screenshot": prev_screenshot,
        "next_screenshot": next_screenshot,
    }


def _parse_loose_json(raw: str) -> dict | None:
    """解析 droidagent 的单引号 JSON (Python dict repr 风格).

    droidagent 的 action 用单引号 + None + True/False, 不是合法 JSON.
    用 ast.literal_eval 安全解析.
    """
    if not raw:
        return None
    try:
        import ast
        return ast.literal_eval(raw)
    except Exception:
        # 兜底: 单引号转双引号
        try:
            fixed = raw.replace("'", '"').replace("None", "null").replace("True", "true").replace("False", "false")
            return json.loads(fixed)
        except Exception:
            return None


# ───────────────────────── 文件 IO ─────────────────────────

def extract_from_file(
    trace_path: str | Path,
    model: Optional[str] = None,
    output: Optional[str | Path] = None,
) -> dict:
    """从 trace 文件提取增量经验, 可选写出经验文件

    output=None 时不写文件; 否则写到 output.
    输出格式为 delta experience:
      { "state_summary": {"page_pattern": ..., "description": ...}, "experiences": [...] }
    """
    trace_path = Path(trace_path)
    if not trace_path.exists():
        raise FileNotFoundError(f"trace 文件不存在: {trace_path}")

    with open(trace_path, encoding="utf-8") as f:
        trace_data = json.load(f)

    delta = extract_experiences(trace_data, model=model)

    out_path = Path(output) if output else trace_path.parent / f"{trace_path.stem.replace('trace_', 'experiences_')}.json"
    payload = {
        "source_trace": str(trace_path),
        "metadata": trace_data.get("metadata", {}),
        **delta,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"✅ 提取 {len(delta.get('experiences', []))} 条经验 -> {out_path}")
    return delta


def extract_from_markdown(
    md_path: str | Path,
    model: Optional[str] = None,
    output: Optional[str | Path] = None,
) -> dict:
    """从 droidagent markdown report 提取增量经验.

    流程: 解析 markdown → trace_storage 兼容 dict → 复用 extract_experiences.
    输出格式和 extract_from_file 完全一样.
    """
    md_path = Path(md_path)
    if not md_path.exists():
        raise FileNotFoundError(f"markdown 文件不存在: {md_path}")

    md_text = md_path.read_text(encoding="utf-8")
    trace_data = parse_markdown_report(md_text, md_path)

    delta = extract_experiences(trace_data, model=model)

    out_path = Path(output) if output else md_path.parent / f"{md_path.stem.replace('task_', 'experiences_')}.json"
    payload = {
        "source_markdown": str(md_path),
        "metadata": trace_data.get("metadata", {}),
        **delta,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"✅ 提取 {len(delta.get('experiences', []))} 条经验 -> {out_path}")
    return delta


def extract_from_markdown_dir(
    md_dir: str | Path,
    model: Optional[str] = None,
    output: Optional[str | Path] = None,
) -> list[dict]:
    """遍历目录下所有 task_*.md, 批量提取经验, 再合并成 states.

    Returns: 合并后的 aggregated states 列表
    """
    md_dir = Path(md_dir)
    if not md_dir.exists():
        raise FileNotFoundError(f"markdown 目录不存在: {md_dir}")

    md_files = sorted(md_dir.glob("task_*.md"))
    if not md_files:
        print(f"⚠️ {md_dir} 下没有 task_*.md")
        return []

    all_deltas = []
    for mf in md_files:
        print(f"\n▶ 提取 {mf.name}")
        try:
            md_text = mf.read_text(encoding="utf-8")
            trace_data = parse_markdown_report(md_text, mf)
            delta = extract_experiences(trace_data, model=model)
            for e in delta.get("experiences", []):
                e["_source_trace"] = str(mf)
            all_deltas.append(delta)
            print(f"  → {len(delta.get('experiences', []))} 条")
        except Exception as e:
            print(f"  ❌ 失败: {e}")

    if not all_deltas:
        print("⚠️ 没有提取到任何经验")
        return []

    print(f"\n▶ 合并 {len(all_deltas)} 个 delta (按 GUI 界面归并)...")
    states = merge_experiences(all_deltas, model=model)
    print(f"  → {len(states)} 个 state")

    out_path = Path(output) if output else md_dir / "experiences_all.json"
    payload = {
        "source_dir": str(md_dir),
        "report_count": len(md_files),
        "raw_delta_count": len(all_deltas),
        "merged_state_count": len(states),
        "states": states,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n✅ {len(all_deltas)} 个 delta → {len(states)} 个 state -> {out_path}")
    return states


def merge_experiences(
    deltas: list[dict],
    model: Optional[str] = None,
    api_keys: Optional[dict] = None,
    max_tokens: Optional[int] = None,
    temperature: float = 0,
) -> list[dict]:
    """把多个 delta experience 按 GUI 界面合并成 aggregated states (LLM 决策)

    输入: list of delta dict, 每个形如
          {"state_summary": {"page_pattern": ..., "description": ...}, "experiences": [...]}
    输出: list of state dict, 每个形如
          {"state_id": "...", "state_summary": {...}, "experiences": [...]}
    """
    if not deltas:
        return []
    # 单条 delta 无需调 LLM
    if len(deltas) == 1:
        return [_fallback_states(deltas)[0]]

    if api_keys is None:
        api_keys = load_api_keys()
    llm = model or config.get("experience_extractor_model", "qwen-vl-plus")
    # 合并输出含全部经验全文 + state 包装, token 需求比单条提取大, 放大兜底
    cfg_tok = int(config.get("experience_extractor_max_tokens", 2000) or 2000)
    toks = max_tokens if max_tokens is not None else max(4096, cfg_tok * 2)

    system = load_prompt("experience_extractor/merge.txt")
    user = render_prompt(
        "experience_extractor/merge_user.txt",
        experiences_json=json.dumps(deltas, ensure_ascii=False, indent=2),
    )
    llm_timeout = int(config.get("llm_timeout", 60) or 0) or None
    text, _usage = run_llm(
        messages=user, system=system, llm=llm,
        max_tokens=toks, temperature=temperature, api_keys=api_keys,
        response_format={"type": "json_object"},
        timeout=llm_timeout,
    )
    return _parse_merged(text, deltas)


def _parse_merged(text: str, original: list[dict]) -> list[dict]:
    """解析 LLM 合并输出 {states: [...]}.

    run_llm 已用 response_format=json_object, 返回必为合法 JSON, 直接 json.loads.
    失败 (空/异常) 回退到每 delta 一 state, 不丢经验.
    """
    if not text or not text.strip():
        return _fallback_states(original)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        print("⚠️ merge LLM 返回无法解析为 JSON, 回退到每 delta 一 state")
        return _fallback_states(original)

    states = obj.get("states") if isinstance(obj, dict) else obj
    if not isinstance(states, list) or not states:
        return _fallback_states(original)

    valid = []
    for i, s in enumerate(states, 1):
        if not isinstance(s, dict):
            continue
        s.setdefault("state_id", f"state_{i:03d}")
        s["state_summary"] = _extract_state_summary(s)
        exps = s.get("experiences")
        if not isinstance(exps, list):
            exps = []
        s["experiences"] = [_normalize_experience(e) for e in exps if isinstance(e, dict)]
        valid.append(s)
    return valid if valid else _fallback_states(original)


def _fallback_states(deltas: list[dict]) -> list[dict]:
    """LLM 不可用/失败时兜底: 每个 delta 独立成一个 state (不丢经验)"""
    states = []
    for i, d in enumerate(deltas, 1):
        if not isinstance(d, dict):
            continue
        states.append({
            "state_id": f"state_{i:03d}",
            "state_summary": _extract_state_summary(d),
            "experiences": [_normalize_experience(e) for e in d.get("experiences", []) if isinstance(e, dict)],
        })
    return states


def extract_from_dir(
    trace_dir: str | Path,
    model: Optional[str] = None,
    output: Optional[str | Path] = None,
) -> list[dict]:
    """遍历目录下所有 trace_*.json, 批量提取 delta, 再按 GUI 界面合并成 states

    遍历规则: trace_dir 下 (含子目录) 所有 trace_*.json
    流程: 逐 trace 提取 delta → LLM 合并同界面经验 → 输出按 state 组织的经验库

    Returns: 合并后的 aggregated states 列表
              [{state_id, state_summary, experiences}, ...]
    """
    trace_dir = Path(trace_dir)
    if not trace_dir.exists():
        raise FileNotFoundError(f"trace 目录不存在: {trace_dir}")

    trace_files = sorted(trace_dir.rglob("trace_*.json"))
    if not trace_files:
        print(f"⚠️ {trace_dir} 下没有 trace_*.json")
        return []

    # Step 1: 逐 trace 提取 delta experience
    all_deltas = []
    for tf in trace_files:
        print(f"\n▶ 提取 {tf.name}")
        try:
            with open(tf, encoding="utf-8") as f:
                trace_data = json.load(f)
            delta = extract_experiences(trace_data, model=model)
            for e in delta.get("experiences", []):
                e["_source_trace"] = str(tf)
            all_deltas.append(delta)
            print(f"  → {len(delta.get('experiences', []))} 条")
        except Exception as e:
            print(f"  ❌ 失败: {e}")

    if not all_deltas:
        print("⚠️ 没有提取到任何经验")
        return []

    # Step 2: LLM 合并同界面经验 (参考 experience_manager.md 思路)
    print(f"\n▶ 合并 {len(all_deltas)} 个 delta (按 GUI 界面归并)...")
    states = merge_experiences(all_deltas, model=model)
    print(f"  → {len(states)} 个 state")

    # Step 3: 输出按 state 组织的经验库
    out_path = Path(output) if output else trace_dir / "experiences_all.json"
    payload = {
        "source_dir": str(trace_dir),
        "trace_count": len(trace_files),
        "raw_delta_count": len(all_deltas),
        "merged_state_count": len(states),
        "states": states,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n✅ {len(all_deltas)} 个 delta → {len(states)} 个 state -> {out_path}")
    return states


# ───────────────────────── CLI ─────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(description="从 trace_storage / droidagent markdown 提取测试经验 (LLM)")
    parser.add_argument("input", nargs="?", help="单个 trace_*.json 或 task_*.md 文件路径")
    parser.add_argument("--app", default=None, help="app 名 (用于默认 trace_dir)")
    parser.add_argument("--trace_dir", default=None,
                        help="trace 目录 (批量模式, 遍历其下所有 trace_*.json)")
    parser.add_argument("--md_dir", default=None,
                        help="markdown report 目录 (批量模式, 遍历其下所有 task_*.md)")
    parser.add_argument("--output", "-o", default=None, help="输出经验文件路径")
    parser.add_argument("--model", default=None, help="LLM 模型名 (默认读 config.yaml)")
    args = parser.parse_args()

    # 批量: markdown 目录
    if args.md_dir:
        extract_from_markdown_dir(args.md_dir, model=args.model, output=args.output)
        return 0
    # 批量: trace 目录
    if args.trace_dir:
        extract_from_dir(args.trace_dir, model=args.model, output=args.output)
        return 0
    if args.app and not args.input:
        trace_dir = Path("experiments-explore-v1") / args.app
        extract_from_dir(trace_dir, model=args.model, output=args.output)
        return 0
    if not args.input:
        parser.error("需要提供文件路径, 或 --trace_dir / --md_dir / --app")
    # 单文件: 根据后缀分流
    input_path = Path(args.input)
    if input_path.suffix == ".md":
        extract_from_markdown(args.input, model=args.model, output=args.output)
    else:
        extract_from_file(args.input, model=args.model, output=args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
