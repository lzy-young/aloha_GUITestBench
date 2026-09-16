"""enqueue.py - 入队决策 + 卡死判定

封装入队/出队/卡死的逻辑, 避免 explorer.py 里散落细节.
"""
from collections import deque
from typing import Set, Dict

from .chain import Chain


class EnqueueMixin:
    """提供 _enqueue_if_new / _mark_state_tested / _is_fully_tested / _is_stuck 方法的 mixin

    要求使用此 mixin 的类有这些属性:
    - _state_queue: deque
    - _in_queue: set                  # 在队列里的 hash (出队时 discard)
    - _tested_states: set             # 已"测/探"完的 hash (永久, 永不重入队)
    - _revert_chains: dict
    - _test_methods: dict             # hash -> 待测 method 队列
    - _tested_methods: dict           # hash -> 已测 method 历史
    - _replay_failures: dict          # hash -> replay 失败跳过的 method
    - _last_hashes: deque

    去重语义 (BFS 两态):
        hash 要么"在队列里" (待测), 要么"测完了" (永不再入队)
        入队前:  in _tested_states → 'in_tested' 拒绝
                 in _in_queue      → 'in_queue' 拒绝
        入队后:  _in_queue.add(h)
        出队时:  _in_queue.discard(h)  (释放, _tested_states 保留)
        测/探完: _tested_states.add(h)  (任何 mode 下都应该调)
    """

    # 占位属性, 实际由 explorer 实例化
    _state_queue: deque
    _in_queue: Set[str]
    _tested_states: Set[str]
    _revert_chains: Dict[str, Chain]
    _test_methods: Dict[str, list]
    _tested_methods: Dict[str, list]
    _replay_failures: Dict[str, list]
    _last_hashes: deque

    def _enqueue_if_new(self, h: str, state=None, chain: Chain = None) -> str:
        """入队决策, 返回原因:
            'enqueued'    - 新状态, 已入队
            'in_queue'    - 已在队列中 (BFS 唯一中间态, 出队后会被移除)
            'in_tested'   - 已测/探完 (永久, 永不重入队)
        """
        if h in self._tested_states:
            return "in_tested"
        if h in self._in_queue:
            return "in_queue"
        chain = chain or []
        # 队列里只存 (hash, chain), state 不存 (出队时 replay 现取)
        self._state_queue.append((h, chain))
        self._in_queue.add(h)
        self._last_hashes.append(h)
        # 同时存到 _revert_chains, 便于按 hash 快速查找
        self._revert_chains[h] = chain
        return "enqueued"

    def _mark_state_tested(self, h: str) -> None:
        """标记某 state 已测/探完, 永不重入队.
        human/mock 模式: 在 _test_state_completely 末尾调
        llm 模式: 在 _llm_transition 末尾调
        """
        self._tested_states.add(h)
        # 出队时可能已 discard, 这里再清一次兜底
        self._in_queue.discard(h)

    def _is_fully_tested(self, h: str) -> bool:
        """已测/探完 = 永久不重入队 (入队前只看 _tested_states)
        兼容旧调用, 现在只剩 _tested_states 一种判定
        """
        return h in self._tested_states

    def _is_stuck(self, max_revisit: int) -> bool:
        if len(self._last_hashes) < max_revisit:
            return False
        return len(set(self._last_hashes)) <= 1

    @staticmethod
    def print_enqueue_result(explorer, action: str, h: str, reason: str) -> None:
        """打印入队结果, 方便真人看清楚状态进没进队列"""
        queue_len = len(explorer._state_queue)
        in_queue_len = len(getattr(explorer, "_in_queue", set()))
        tested_len = len(getattr(explorer, "_tested_states", set()))
        suffix = f"(queue={queue_len}, in_queue={in_queue_len}, tested={tested_len})"
        if reason == "enqueued":
            print(f"  → {action}: 新状态 hash={h[:8]}... ✓ 入队 {suffix}")
        elif reason == "in_queue":
            print(f"  → {action}: hash={h[:8]}... 已在队列中 {suffix}")
        elif reason == "in_tested":
            print(f"  → {action}: hash={h[:8]}... 🚫 已测/探完 (永久) {suffix}")
        else:
            print(f"  → {action}: hash={h[:8]}... {reason} {suffix}")
