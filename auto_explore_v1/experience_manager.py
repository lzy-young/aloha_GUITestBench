"""experience_manager.py - 在线增量经验插入工作流

参考 experience_manager.md:
    New Experience
        ↓
    Embedding Generation
        ↓
    Vector Retrieval Top-K
        ↓
    Similarity Threshold Filter
        ↓
    Single LLM Merge Decision
        ↓
    Merge Existing State  or  Create New State
        ↓
    Update Experience Database

触发: 一个 state 测完所有 method 后 (core.py `_test_state_completely` 末尾调
      `manager.ingest_state(h, trace_dir)`).
插入粒度: 一个 state 的经验集合 (1 个 state_summary + N 条 experiences).

存储分工:
    - chromadb (cosine): 向量索引, 存 embedding + state_id + state_summary 文本.
    - JSON 文件 (一个 state 一个文件): experience_db/state_XXX.json,
      存 state_id + state_summary + experiences.

extract 复用 experience_extractor 的纯函数 (extract_experiences / merge_experiences),
不重复造轮子; extractor 模块保留供离线 CLI / 全量重建用.

⚠️ 在 import chromadb 之前禁用 multiprocessing，避免与本地部署的模型服务冲突.
"""
import os
os.environ.setdefault("CHROMADB_DISABLE_MP", "1")
import json
import re
from pathlib import Path
from typing import Optional

from GUIAgent.Aloha_Act.ui_aloha.act.gui_agent.llm.run_llm import run_llm

# config 单例 + api_keys 加载 + prompt 加载, 统一复用 aloha_act (见 prompts.py)
from .prompts import load_prompt, render_prompt, config, load_api_keys
from .experience_extractor import extract_experiences, merge_experiences

# ───────────────────────── 阈值 ─────────────────────────
# similarity = 1 - cosine_distance (chromadb cosine space)
HIGH_SIM_THRESHOLD = 0.95   # ≥ 此值直接 MERGE, 不调 LLM
LOW_SIM_THRESHOLD = 0.75    # < 此值丢弃; 全丢弃则 CREATE_NEW_STATE
DEFAULT_TOP_K = 3

# ───────────────────────── Prompt ─────────────────────────
_DECISION_SYSTEM = load_prompt("experience_manager/decision.txt")


class ExperienceManager:
    """在线增量经验插入.

    用法:
        mgr = ExperienceManager(db_dir="experience_db", chroma_dir=".chroma")
        mgr.ingest_state(h, trace_dir)   # state 测完后调
    """

    def __init__(
        self,
        db_dir: str | Path,
        chroma_dir: str | Path,
        model: Optional[str] = None,
        api_keys: Optional[dict] = None,
        max_tokens: Optional[int] = None,
        top_k: int = DEFAULT_TOP_K,
        collection_name: str = "experience_states",
    ):
        self._db_dir = Path(db_dir)
        self._db_dir.mkdir(parents=True, exist_ok=True)
        self._chroma_dir = Path(chroma_dir)
        self._model = model
        self._api_keys = api_keys
        self._max_tokens = max_tokens
        self._top_k = top_k

        # 惰性 import chromadb (没装时实例化才报错, 不影响模块加载)
        import chromadb
        self._client = chromadb.PersistentClient(path=str(self._chroma_dir))
        self._collection = self._client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    # ─── 主入口 ─────────────────────────────

    def ingest_state(self, h: str, trace_dir: str | Path) -> dict:
        """state 测完入口: extract → embed → retrieve → decide → update.

        Args:
            h: state hash (仅用于日志)
            trace_dir: 该 state 的 trace_storage 目录 (含 trace_*.json)
        Returns:
            决策摘要 dict: {action, state_id, similarity, experience_count}
        """
        trace_dir = Path(trace_dir)
        trace_files = sorted(trace_dir.glob("trace_*.json")) if trace_dir.exists() else []
        if not trace_files:
            print(f"  ⏭️ 经验插入跳过: {trace_dir} 下无 trace_*.json")
            return {"action": "skip", "reason": "no_trace", "experience_count": 0}

        # 1. extract: 该 state 的多个 trace → 一个 state 的经验集合
        state_exp = self._extract_state_experiences(trace_files)
        exps = state_exp.get("experiences", []) if state_exp else []
        if not exps:
            print(f"  ⏭️ 经验插入跳过: extract 无经验 (h={h[:8]})")
            return {"action": "skip", "reason": "no_experience", "experience_count": 0}
        print(f"  📥 state {h[:8]} 提取 {len(exps)} 条经验")

        ss = state_exp.get("state_summary", {"page_pattern": "", "description": ""})

        # 2+3. retrieve Top-K (公开 retrieve, TaskGenerator 也复用)
        candidates = self.retrieve(ss)
        if candidates:
            print(f"     🔍 检索到 {len(candidates)} 个候选 state: "
                  f"top sim={candidates[0]['similarity']:.3f}")
        else:
            print(f"     🔍 检索到 0 个候选 (空库)")
        # 4. decide
        action, target_id, merged_state, sim = self._decide(state_exp, candidates)

        # 5. update
        if action == "merge_llm":
            self._apply_merged_state(target_id, merged_state)
            n = len(merged_state.get("experiences", [])) if merged_state else 0
            print(f"  🔀 MERGE(LLM合并) → {target_id} (sim={sim:.3f}), 合并后 {n} 条经验")
        else:
            target_id = self._create_new_state(state_exp)
            print(f"  ✨ CREATE_NEW_STATE → {target_id}, 写入 {len(exps)} 条经验")

        return {
            "action": action,
            "state_id": target_id,
            "similarity": sim,
            "experience_count": len(exps),
        }

    # ─── 1. extract (复用 extractor) ─────────────────────────────

    def _extract_state_experiences(self, trace_files: list[Path]) -> Optional[dict]:
        """把一个 state 的多个 trace 总结成该 state 的经验集合.

        复用 experience_extractor:
          - 逐 trace → delta (extract_experiences)
          - 多 delta → 同界面合并 (merge_experiences), 取第一个 state
        单 trace 时直接返回 delta.
        """
        deltas = []
        for idx, tf in enumerate(trace_files, 1):
            try:
                with open(tf, encoding="utf-8") as f:
                    trace_data = json.load(f)
                print(f"     📄 [{idx}/{len(trace_files)}] 提取 {tf.name} ...")
                delta = extract_experiences(
                    trace_data, model=self._model, api_keys=self._api_keys,
                    max_tokens=self._max_tokens,
                )
                for e in delta.get("experiences", []):
                    e["_source_trace"] = str(tf)
                deltas.append(delta)
                print(f"     📄 [{idx}/{len(trace_files)}] {tf.name} → "
                      f"{len(delta.get('experiences', []))} 条经验")
            except Exception as e:
                print(f"  ⚠️ 提取 {tf.name} 失败: {e}")

        if not deltas:
            return None
        if len(deltas) == 1:
            return deltas[0]
        # 多 delta: 同一 state 的多 trace, 用 merge 合并成该 state 的经验集合
        states = merge_experiences(
            deltas, model=self._model, api_keys=self._api_keys,
            max_tokens=self._max_tokens,
        )
        # merge 返回 [{state_id, state_summary, experiences}], 同一 state 应只产 1 个
        return states[0] if states else deltas[0]

    # ─── 2. embed + 3. retrieve ─────────────────────────────

    @staticmethod
    def _state_summary_text(ss: dict) -> str:
        """state_summary → 喂 embedding/检索的文本"""
        pp = (ss.get("page_pattern", "") or "").strip()
        desc = (ss.get("description", "") or "").strip()
        if pp and desc:
            return f"{pp}. {desc}"
        return pp or desc

    def retrieve(self, state_summary: dict, top_k: int = None) -> list[dict]:
        """公开读接口: 检索相似 state 的经验 (供 TaskGenerator 用).

        输入 state_summary {page_pattern, description} → chromadb Top-K.
        返回 [{state_id, similarity, page_pattern, description, experiences}, ...]
        similarity = 1 - cosine_distance, 降序.
        """
        query_text = self._state_summary_text(state_summary)
        if self._collection.count() == 0 or not query_text:
            return []
        try:
            res = self._collection.query(
                query_texts=[query_text], n_results=top_k or self._top_k,
                include=["metadatas", "documents", "distances"],
            )
        except Exception as e:
            print(f"  ⚠️ chromadb 检索失败: {e}")
            return []

        ids = (res.get("ids") or [[]])[0]
        dists = (res.get("distances") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        out = []
        for sid, dist, meta in zip(ids, dists, metas):
            sim = 1.0 - float(dist)   # cosine distance → similarity
            state_id = meta.get("state_id", sid)
            # 完整 experiences 从 state JSON 读 (LLM 合并需要全文)
            full_state = self._load_state_file(state_id) or {}
            out.append({
                "state_id": state_id,
                "similarity": sim,
                "page_pattern": meta.get("page_pattern", ""),
                "description": meta.get("description", ""),
                "experiences": full_state.get("experiences", []),
            })
        # 降序
        out.sort(key=lambda x: x["similarity"], reverse=True)
        return out

    # ─── 4. decide ─────────────────────────────

    def _decide(self, state_exp: dict, candidates: list[dict]) -> tuple:
        """所有 ≥0.75 候选走 LLM 决策; <0.75 丢弃.
        Returns: (action, state_id_or_None, merged_state_or_None, similarity)
            action: "merge_llm" (LLM 合并) / "create"
        """
        if not candidates:
            return ("create", None, None, 0.0)

        # 所有 ≥ 0.75 的候选都走 LLM 决策 (不再有直接追加)
        top = candidates[0]
        medium = [c for c in candidates if c["similarity"] >= LOW_SIM_THRESHOLD]
        if not medium:
            # 全部 < 0.75, 丢弃 → create
            return ("create", None, None, top["similarity"])

        print(f"     🤖 LLM 决策合并 (中段 {len(medium)} 个候选, "
              f"top sim={top['similarity']:.3f}) ...")
        return self._llm_decide(state_exp, medium)

    def _llm_decide(self, state_exp: dict, candidates: list[dict]) -> tuple:
        """单次 LLM 调用: 判断 MERGE/CREATE + 输出合并后的完整 state.
        Returns: (action, state_id_or_None, merged_state_or_None, similarity)
        """
        ss = state_exp.get("state_summary", {})
        new_exps = state_exp.get("experiences", [])

        cand_for_prompt = [
            {
                "state_id": c["state_id"],
                "page_pattern": c["page_pattern"],
                "description": c["description"],
                "experiences_json": json.dumps(c.get("experiences", []), ensure_ascii=False, indent=2),
            }
            for c in candidates
        ]

        user = render_prompt(
            "experience_manager/decision_user.txt",
            new_page_pattern=ss.get("page_pattern", ""),
            new_description=ss.get("description", ""),
            new_experiences_json=json.dumps(new_exps, ensure_ascii=False, indent=2),
            candidates=cand_for_prompt,
        )

        api_keys = self._api_keys or load_api_keys()
        llm = self._model or config.get("experience_extractor_model", "qwen-vl-plus")
        # 输出含完整合并 state (state_summary + experiences), token 需求大, 放大兜底
        cfg_tok = int(config.get("experience_extractor_max_tokens", 2000) or 2000)
        toks = self._max_tokens if self._max_tokens is not None else max(4096, cfg_tok * 2)

        llm_timeout = int(config.get("llm_timeout", 60) or 0) or None
        try:
            text, _usage = run_llm(
                messages=user, system=_DECISION_SYSTEM, llm=llm,
                max_tokens=toks, temperature=0, api_keys=api_keys,
                response_format={"type": "json_object"},
                timeout=llm_timeout,
            )
        except Exception as e:
            print(f"  ⚠️ 决策 LLM 调用失败: {e}, 回退 CREATE_NEW_STATE")
            return ("create", None, None, candidates[0]["similarity"])

        action, target_id, merged_state = self._parse_decision(text, candidates)
        sim = candidates[0]["similarity"]
        if action == "merge_llm" and target_id:
            for c in candidates:
                if c["state_id"] == target_id:
                    sim = c["similarity"]
                    break
        return (action, target_id, merged_state, sim)

    @staticmethod
    def _parse_decision(text: str, candidates: list[dict]) -> tuple:
        """解析 LLM 输出 {decide, state_id, output}.
        Returns: (action, state_id_or_None, merged_state_or_None)
            action: "merge_llm" / "create"
        失败回退 create.
        """
        if not text or not text.strip():
            return ("create", None, None)
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            start, end = text.find("{"), text.rfind("}")
            if start == -1 or end == -1 or end <= start:
                return ("create", None, None)
            try:
                obj = json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                return ("create", None, None)

        decision = (obj.get("decide") or obj.get("decision") or "").upper()
        valid_ids = {c["state_id"] for c in candidates}
        if decision == "MERGE":
            sid = obj.get("state_id", "")
            output = obj.get("output")
            if sid in valid_ids and isinstance(output, dict):
                return ("merge_llm", sid, output)
            print(f"  ⚠️ LLM MERGE 但 state_id={sid} 无效或 output 缺失, 回退 CREATE")
            return ("create", None, None)
        return ("create", None, None)

    # ─── 5. update ─────────────────────────────

    def _merge_into_state(self, state_id: str, state_exp: dict) -> None:
        """读取 state_id.json, 追加 experiences, 写回. chromadb 不动 (state_summary 不变)."""
        state = self._load_state_file(state_id)
        if state is None:
            # chromadb 有记录但 JSON 丢了, 兜底当 create
            print(f"  ⚠️ {state_id} JSON 不存在, 转为 create")
            self._create_new_state(state_exp, force_id=state_id)
            return
        state.setdefault("experiences", []).extend(state_exp.get("experiences", []))
        self._save_state_file(state)

    def _apply_merged_state(self, state_id: str, merged_state: dict) -> None:
        """用 LLM 合并后的完整 state 覆盖写回 + 更新 chromadb 向量 (state_summary 可能变).

        LLM 可能合并/省略相似经验 (按语义理解), 不做条数校验, 直接采用 LLM 结果.
        """
        merged_state["state_id"] = state_id
        self._save_state_file(merged_state)

        # state_summary 可能被 LLM 统一更新, 同步 chromadb 向量
        ss = merged_state.get("state_summary", {})
        text = self._state_summary_text(ss)
        try:
            self._collection.update(
                ids=[state_id],
                documents=[text],
                metadatas=[{
                    "state_id": state_id,
                    "page_pattern": ss.get("page_pattern", ""),
                    "description": ss.get("description", ""),
                }],
            )
        except Exception as e:
            print(f"  ⚠️ chromadb 更新失败: {e}")

    def _create_new_state(self, state_exp: dict, force_id: Optional[str] = None) -> str:
        """分配新 state_id, 写 state JSON, 插入 chromadb."""
        state_id = force_id or self._next_state_id()
        state = {
            "state_id": state_id,
            "state_summary": state_exp.get("state_summary", {"page_pattern": "", "description": ""}),
            "experiences": state_exp.get("experiences", []),
        }
        self._save_state_file(state)

        ss = state["state_summary"]
        text = self._state_summary_text(ss)
        try:
            self._collection.add(
                ids=[state_id],
                documents=[text],
                metadatas=[{
                    "state_id": state_id,
                    "page_pattern": ss.get("page_pattern", ""),
                    "description": ss.get("description", ""),
                }],
            )
        except Exception as e:
            print(f"  ⚠️ chromadb 插入失败: {e}")
        return state_id

    # ─── state 文件 IO ─────────────────────────────

    def _state_file_path(self, state_id: str) -> Path:
        return self._db_dir / f"{state_id}.json"

    def _load_state_file(self, state_id: str) -> Optional[dict]:
        p = self._state_file_path(state_id)
        if not p.exists():
            return None
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"  ⚠️ 读 {p.name} 失败: {e}")
            return None

    def _save_state_file(self, state: dict) -> None:
        p = self._state_file_path(state["state_id"])
        with open(p, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)

    def _next_state_id(self) -> str:
        """扫 db_dir 取最大 state 编号 +1, 格式 state_NNN"""
        max_n = 0
        for p in self._db_dir.glob("state_*.json"):
            m = re.match(r"state_(\d+)\.json", p.name)
            if m:
                max_n = max(max_n, int(m.group(1)))
        return f"state_{max_n + 1:03d}"
