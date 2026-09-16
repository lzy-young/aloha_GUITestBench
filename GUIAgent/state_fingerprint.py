"""
State fingerprint: structural hash v2.4

计算界面的结构指纹, 用于 explore 阶段的 state 去重.

版本历史:
- v2.0: 依赖 is_clickable 过滤, 因 ViewGroup 父节点问题退化为空 hash
- v2.1: 修复为"非装饰节点"过滤 (text/desc/clickable/checkable 任一)
- v2.3: 新增列表项归一化 + 输入框内容忽略
- v2.4: 利用 bbox_pixels 构建父节点树, 识别"列表项内的节点"也归一化

v2.4 关键改进:
- 构建父节点 map (基于 bounds 空间包含关系)
- 列表项内的子节点 (如 TextView) 也归一化, 不签 text
- 真正解决"Card 网格滑动 hash 变"的问题

v2.3 改动 (历史):
1. 列表项 (item_0/item_1/...) 归一化签: 数字后缀归零, text 不签, set 合并
2. 输入框 (EditText/SearchView) 内容忽略

设计原则:
- 忽略坐标 (屏幕旋转/分辨率变化)
- 忽略状态字段 (checked/enabled/selected/focused)
- 签非装饰节点 (text/desc 非空, 或 clickable/checkable)
- 列表项子树归一化 (容器 + 项内节点都不签 text)
- 输入框内容忽略
"""
import re
import hashlib
from typing import Iterable, Optional


# ─── 列表项识别常量 ─────────────────────────────

LIST_ITEM_CLASS_PATTERNS = [
    "Item", "Row", "Cell", "Holder", "list_",
    "Card",      # CardView / MaterialCardView
    "Tile",      # 瓦片
    "Entry",     # 条目
]
LIST_ITEM_RID_PATTERN = re.compile(r"(item|row|cell|card|tile|view)[_-]?\d+$", re.I)

# 列表容器 (这些是容器的 class, 不算列表项本身)
LIST_CONTAINER_CLASSES = {
    "RecyclerView", "ListView", "GridView", "ScrollView", "ViewPager",
    "ViewPager2", "NestedScrollView", "HorizontalScrollView",
}

# ─── 输入框识别常量 ─────────────────────────────

INPUT_CLASS_NAMES = {
    "EditText",
    "SearchView",
    "AutoCompleteTextView",
    "TextInputEditText",
    "SearchView$SearchAutoComplete",
}


# ─── 工具函数 ─────────────────────────────


def _short_class_name(cls: str) -> str:
    """取类名最后一段: 'android.widget.EditText' → 'EditText'"""
    if not cls:
        return ""
    return cls.split(".")[-1].split("$")[0]


def _has_content(el) -> bool:
    """判断节点是否非装饰 (有 text/content_description 或 clickable)."""
    return bool(
        getattr(el, "is_clickable", False)
        or getattr(el, "is_checkable", False)
        or (getattr(el, "text", "") or "").strip()
        or (getattr(el, "content_description", "") or "").strip()
    )


def _get_rid(el) -> str:
    """获取 resource_id (兼容 resource_name 字段)."""
    return (
        getattr(el, "resource_id", None)
        or getattr(el, "resource_name", None)
        or ""
    )


def _get_bbox(el):
    """获取节点的 bounds (兼容 bbox_pixels / bbox 字段)."""
    return (
        getattr(el, "bbox_pixels", None)
        or getattr(el, "bbox", None)
    )


def _normalize_rid(rid: str) -> str:
    """
    把数字后缀归一化: item_0/1/2 → item_N, row_5 → row_N
    """
    if not rid:
        return ""
    return re.sub(r"\d+$", "N", rid)


# ─── 列表项 / 输入框 识别 ─────────────────────────────


def is_list_item(el) -> bool:
    """
    启发式判定列表项 (不需要 parent 信息).

    判定条件 (任一满足):
    1. class_name 包含 Item/Row/Cell/Holder/Card/Tile/list_/Entry 等模式
    2. resource_id 匹配 item_N/row_N 等数字后缀模式
    """
    cls = getattr(el, "class_name", "") or ""
    rid = _get_rid(el)

    if any(p in cls for p in LIST_ITEM_CLASS_PATTERNS):
        return True
    if rid and LIST_ITEM_RID_PATTERN.search(rid):
        return True
    return False


def is_input_element(el) -> bool:
    """判定是否是输入框 (EditText/SearchView 等), 用于忽略输入内容."""
    cls = _short_class_name(getattr(el, "class_name", "") or "")
    return cls in INPUT_CLASS_NAMES


# ─── v2.4 新增: 父节点树构建 ─────────────────────────────


def _bbox_area(bbox) -> float:
    """计算 bounds 面积."""
    if bbox is None:
        return float('inf')
    return max(0, bbox.x_max - bbox.x_min) * max(0, bbox.y_max - bbox.y_min)


def _bbox_contains(outer, inner) -> bool:
    """outer 是否严格包含 inner (允许边界相等)."""
    if outer is None or inner is None:
        return False
    return (outer.x_min <= inner.x_min
            and outer.x_max >= inner.x_max
            and outer.y_min <= inner.y_min
            and outer.y_max >= inner.y_max)


def build_parent_map(ui_elements: list) -> dict:
    """
    根据 bounds 包含关系构建父节点 map.
    每个节点的父节点 = bounds 包含它且面积最小的祖先.

    Args:
        ui_elements: 界面元素列表 (每个元素有 bbox_pixels 或 bbox 字段)

    Returns:
        {id(node): parent_node or None}
    """
    elements = list(ui_elements)
    n = len(elements)
    parent_map = {}

    for i, el in enumerate(elements):
        bbox_i = _get_bbox(el)
        if bbox_i is None:
            parent_map[id(el)] = None
            continue

        best_parent = None
        best_area = float('inf')

        for j, p in enumerate(elements):
            if i == j:
                continue
            bbox_j = _get_bbox(p)
            if bbox_j is None:
                continue
            # j 必须包含 i
            if not _bbox_contains(bbox_j, bbox_i):
                continue
            # j 面积最小 (最贴近的父节点)
            area = _bbox_area(bbox_j)
            if area < best_area:
                best_area = area
                best_parent = p

        parent_map[id(el)] = best_parent

    return parent_map


def is_inside_list_item(el, parent_map: dict) -> bool:
    """
    判断节点 el 是否在某个列表项容器内 (广义).

    父链上**任一节点**满足以下条件, 即认为是"项内":
    1. 是列表项本身 (is_list_item 命中)
    2. 是列表容器 (RecyclerView/ListView/GridView 等)

    含义: 只要父链上能找到列表项或列表容器, 节点就算"项内",
    不管中间隔了几层无规律的容器 (LinearLayout/FrameLayout).
    """
    visited = set()
    current = parent_map.get(id(el))
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        # 条件 1: 父链上是列表项本身
        if is_list_item(current):
            return True
        # 条件 2: 父链上是列表容器 (RecyclerView/ListView/GridView)
        cls = _short_class_name(getattr(current, "class_name", "") or "")
        if cls in LIST_CONTAINER_CLASSES:
            return True
        current = parent_map.get(id(current))
    return False


# ─── 签名函数 ─────────────────────────────


def _list_item_signature(el) -> str:
    """
    列表项归一化签: class + 归一 rid + clickable (不签 text)
    """
    cls = getattr(el, "class_name", "") or ""
    rid = _normalize_rid(_get_rid(el))
    clickable = bool(getattr(el, "is_clickable", False))
    return f"{cls}|{rid}|{clickable}"


def _list_item_child_signature(el) -> str:
    """
    列表项内的子节点 (如 TextView) 归一化签: 只签 class (不签 text/rid)
    多个同类 child 用 set 合并.
    """
    cls = getattr(el, "class_name", "") or ""
    clickable = bool(getattr(el, "is_clickable", False))
    return f"CHILD|{cls}|{clickable}"


def _input_signature(el) -> str:
    """输入框签: class + rid (不签 text)."""
    cls = getattr(el, "class_name", "") or ""
    rid = _get_rid(el)
    return f"INPUT|{cls}|{rid}"


def _full_signature(el) -> str:
    """普通节点完整签 (v2.1 行为)."""
    resource_id = _get_rid(el)
    content_desc = (
        getattr(el, "content_description", None)
        or getattr(el, "content_desc", None)
        or ""
    )
    package = (
        getattr(el, "package_name", None)
        or getattr(el, "package", None)
        or ""
    )
    sig = (
        getattr(el, "class_name", "") or "",
        package,
        resource_id,
        (getattr(el, "text", "") or "")[:30],
        content_desc,
        str(bool(getattr(el, "is_clickable", False))),
        str(bool(getattr(el, "is_checkable", False))),
    )
    return "|".join(sig)


# ─── 主函数 ─────────────────────────────


def state_fingerprint(ui_elements: Iterable) -> str:
    """
    计算 state 指纹 (结构哈希 v2.4).

    v2.4 关键改动:
    - 利用 bbox_pixels 构建父节点树
    - 列表项内的子节点 (TextView 等) 也归一化不签 text
    - 彻底解决"Card 网格滑动 hash 变"问题

    兼容两种 UIElement:
    - android_world.env.representation_utils.UIElement
      (字段: resource_id, bbox_pixels, package_name, content_description)
    - GUIAgent.simple_env._UIElement
      (字段: resource_name, content_description, 可能无 bbox)

    Args:
        ui_elements: 界面元素列表

    Returns:
        16 字符的 hex 字符串 (md5 前 16 位)
    """
    elements = list(ui_elements)

    # 1. 构建父节点 map (基于 bounds)
    parent_map = build_parent_map(elements)

    # 2. 分类签
    list_sigs = set()    # 列表项本身 (CardView 等)
    list_child_sigs = set()  # 列表项内的子节点 (TextView 等)
    input_sigs = []
    other_sigs = []

    for el in elements:
        if not _has_content(el):
            continue

        if is_list_item(el):
            # 列表项本身: 归一化签
            list_sigs.add(_list_item_signature(el))
        elif is_input_element(el):
            # 输入框: 不签 text
            input_sigs.append(_input_signature(el))
        elif is_inside_list_item(el, parent_map):
            # 列表项内的子节点: 也不签 text
            list_child_sigs.add(_list_item_child_signature(el))
        else:
            # 其他节点: 完整签 (v2.1 行为)
            other_sigs.append(_full_signature(el))

    sigs = []
    # 列表项容器
    if list_sigs:
        sigs.append("LIST|" + "|".join(sorted(list_sigs)))
    # 列表项内子节点
    if list_child_sigs:
        sigs.append("LIST_CHILD|" + "|".join(sorted(list_child_sigs)))
    # 输入框
    if input_sigs:
        sigs.extend(sorted(set(input_sigs)))
    # 其他节点
    sigs.extend(sorted(other_sigs))

    payload = "\n".join(sigs)
    return hashlib.md5(payload.encode()).hexdigest()[:16]


# 向后兼容的别名
normalize_rid = _normalize_rid
