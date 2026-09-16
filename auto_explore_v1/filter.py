"""filter.py - 候选元素过滤

走 PermissionHandlerMixin._filter_ui_elements (mobile_env.py:288)
要求元素有 class_name 且 (text or content_description or hint_text
or resource_name) 之一非空。

这是 mobile_env 喂给 LLM 的"可识别元素"清单, 真人模式也用这个.
"""
from typing import List, Any

try:
    from GUITestBench.mobile_env import PermissionHandlerMixin
except ImportError:
    PermissionHandlerMixin = None


def candidates(ui_elements: List[Any]) -> List[Any]:
    """统一候选元素入口: 走 mobile_env._filter_ui_elements

    返回有 text/desc/hint/rid 的元素子集.
    """
    if PermissionHandlerMixin is None:
        # mobile_env 拿不到, 兜底: 全量
        return list(ui_elements)
    try:
        return PermissionHandlerMixin._filter_ui_elements(ui_elements)
    except Exception as e:
        print(f"  ⚠️ _filter_ui_elements 异常, 兜底用全量: {e}")
        return list(ui_elements)
