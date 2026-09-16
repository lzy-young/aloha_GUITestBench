"""kb.py - class 短名提取

(原 KB 加载逻辑已删, LLM 模式不依赖 KB; short_class_name 保留供 candidates_text 用)
"""


def short_class_name(cls: str) -> str:
    """'android.widget.Button' -> 'Button'"""
    if not cls:
        return ""
    return cls.split(".")[-1].split("$")[0]
