"""chain.py - 还原链格式

chain 是从初始状态到达当前状态的操作序列 (list of dict),
B 模式目标: 程序能直接 replay.

当前 (C 模式真人) chain 字段:
- {"type": "click", "idx": N, "class": "...", "text": "...", "cx": N, "cy": N}
- {"type": "back"}
- {"type": "test_method", "method": "..."}
- {"type": "free_op"}

B 模式 (待实现) 期望:
- {"type": "click", "x": N, "y": N}
- {"type": "long_click", "x": N, "y": N, "duration": 1.5}
- {"type": "back"}
- {"type": "type_text", "text": "..."}
- {"type": "swipe", "x1": N, "y1": N, "x2": N, "y2": N, "duration": 0.3}
"""
from typing import List, Dict, Any, Optional


Chain = List[Dict[str, Any]]


def extend_chain(prev: Optional[Chain], step: Dict[str, Any]) -> Chain:
    """拼接新步骤到已有链 (不变更原 chain)"""
    prev = prev or []
    return prev + [step]


def format_step(step: Dict[str, Any]) -> str:
    """把单步操作 dict 格式化成可读字符串"""
    t = step.get("type", "?")
    if t == "click":
        return f"click [{step.get('idx', '?')}] {step.get('class', '?')} '{step.get('text', '')}' @({step.get('cx', '?')},{step.get('cy', '?')})"
    if t == "back":
        return "back"
    if t == "test_method":
        return f"test_method '{step.get('method', '?')}'"
    if t == "free_op":
        return "free_op (真人自由操作)"
    return f"{t} {step}"
