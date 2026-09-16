"""task_generator.py - BFS per-state test task generator.

B 方案两步: observe 生成 state_summary → retrieve 检索经验库 → generate test_tasks.
generate 利用 state_summary + 检索到的参考经验 (reference_path) + 截图生成测试任务,
不依赖 KB (kb_v1.json), method 名由 LLM 根据策略自己定.

调用时机: BFS 出队 state 时调一次, 不在 method 子循环里调.

输出:
    {"test_tasks": [{
        "method": "empty_input",
        "target_widget": "EditText 'username'",
        "description": "Click the username field, leave it empty...",
        "procedure": ["Click input to focus", "Press submit", "Observe error"]
    }, ...]}
"""

import json

try:
    from GUIAgent.Aloha_Act.config import config
    from GUIAgent.Aloha_Act.ui_aloha.act.utils.app_utils import load_api_keys
    from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.llm.run_llm import run_llm
    from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.llm.llm_utils import extract_data
    _HAS_LLM = True
except ImportError:
    _HAS_LLM = False
    config = None
    load_api_keys = None
    run_llm = None
    extract_data = None

from .prompts import load_prompt, render_prompt


class BfsTaskGenerator:
    """Per-state 测试任务生成器 (不依赖 KB, 靠 candidates + 截图 + 参考经验)."""

    def __init__(self, app_name: str):
        self.app_name = app_name
        self._model = None
        self._api_keys = None
        self._max_tokens = 2000
        self._timeout = None
        if _HAS_LLM and config:
            self._model = config.get("task_generator_model", "ui-tars")
            self._max_tokens = int(
                config.get("task_generator_max_tokens", 2000)
            )
            self._timeout = int(config.get("llm_timeout", 60) or 0) or None
            self._api_keys = load_api_keys("GUIAgent/Aloha_Act/config/api_keys.json")

    def observe(self, candidates_text: str, screenshot_path: str = None) -> dict:
        """观察当前 state, 生成 state_summary (page_pattern + description).

        和 experience 的 state_summary 同结构同风格, 用于检索经验库相似 state.
        (B 方案第一步: observe → retrieve → generate)
        截图帮助识别纯图标 widget / 页面布局, 提升 state_summary 准确性.

        Returns: {"page_pattern": str, "description": str}
        """
        if not _HAS_LLM or not self._model:
            return {"page_pattern": "unknown", "description": ""}

        system = load_prompt("task_generator/observe_system.txt")
        user = render_prompt("task_generator/observe_user.txt", candidates_text=candidates_text)
        content = [{"type": "text", "text": user}]
        if screenshot_path:
            content.append({"type": "image_url", "image_url": {"url": screenshot_path}})
        messages = [{"role": "user", "content": content}]

        try:
            text, _ = run_llm(
                messages=messages, system=system, llm=self._model,
                max_tokens=512, temperature=0, api_keys=self._api_keys,
                response_format={"type": "json_object"},
                timeout=self._timeout,
            )
            parsed = json.loads(text)
            return {
                "page_pattern": parsed.get("page_pattern", "unknown"),
                "description": parsed.get("description", ""),
            }
        except Exception as e:
            print(f"  ⚠️ observe 调用失败: {e}")
            return {"page_pattern": "unknown", "description": ""}

    def generate(
        self,
        candidates_text: str,
        state_summary: dict = None,
        references: list = None,
        screenshot_path: str = None,
    ) -> dict:
        """生成 test_tasks (利用 state_summary + 检索到的参考经验, 不依赖 KB).

        Args:
            candidates_text: 每行一个 candidate 的文本表示
            state_summary: observe 生成的 {page_pattern, description}
            references: retrieve 返回的相似 state 经验列表 (含 reference_path)
            screenshot_path: 截图 (看图标 widget, 生成新测试方法用)

        Returns:
            {"test_tasks": [{method, target_widget, description, procedure}, ...]}
        """
        if not _HAS_LLM or not self._model:
            return self._fallback()

        prompt = self._build_prompt(candidates_text, state_summary, references)
        system = load_prompt("task_generator/system.txt")

        content = [{"type": "text", "text": prompt}]
        if screenshot_path:
            content.append({"type": "image_url", "image_url": {"url": screenshot_path}})
        messages = [{"role": "user", "content": content}]

        try:
            llm_response, _ = run_llm(
                messages=messages,
                system=system,
                llm=self._model,
                max_tokens=self._max_tokens,
                temperature=0.1,
                api_keys=self._api_keys,
                response_format={"type": "json_object"},
                timeout=self._timeout,
            )
            parsed = self._parse_response(llm_response)
            if parsed and parsed.get("test_tasks"):
                return parsed
        except Exception as e:
            print(f"  ⚠️ TaskGenerator 调用失败: {e}")

        return self._fallback()

    def _build_prompt(self, candidates_text: str,
                      state_summary: dict = None, references: list = None) -> str:
        return render_prompt(
            "task_generator/user.txt",
            candidates_text=candidates_text,
            state_summary=state_summary or {},
            references=references or [],
        )

    def _parse_response(self, raw: str) -> dict:
        try:
            json_str = extract_data(raw, data_type="json")
            parsed = json.loads(json_str)
            if not isinstance(parsed, dict):
                print(f"  ⚠️ _parse_response: parsed 不是 dict, type={type(parsed).__name__}")
                return {}
            tasks = parsed.get("test_tasks", [])
            if isinstance(tasks, list):
                for t in tasks:
                    t.setdefault("method", "")
                    t.setdefault("target_widget", "")
                    t.setdefault("description", t.get("method", ""))
                    # procedure 强制转 list (LLM 可能误返回 str)
                    p = t.get("procedure", [])
                    if isinstance(p, str):
                        t["procedure"] = [p]
                    elif isinstance(p, list):
                        t["procedure"] = p
                    else:
                        t["procedure"] = []
            return {"test_tasks": tasks}
        except Exception as e:
            print(f"  ⚠️ _parse_response 解析失败: {e}")
            print(f"     raw前200字符: {str(raw)[:200]!r}")
            return {}

    def _fallback(self) -> dict:
        """LLM 不可用时的兜底: 返回空 test_tasks (LLM 模式不依赖 KB)."""
        return {"test_tasks": []}
