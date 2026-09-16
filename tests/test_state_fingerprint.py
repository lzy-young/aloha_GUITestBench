"""
Unit tests for state_fingerprint (structural hash v2.3).
"""
import sys
import os

# 让 test 能 import 项目根目录 (d:/aloha/aloha_GUITestBench)
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)
print(f"sys.path: {_PROJECT_ROOT}")

from GUIAgent.state_fingerprint import state_fingerprint, build_parent_map


class FakeElement:
    """Mock UI element for testing."""

    def __init__(self, **kw):
        # 默认值
        defaults = {
            "class_name": "",
            "resource_name": "",
            "text": "",
            "content_description": "",
            "is_clickable": False,
            "is_checkable": False,
        }
        defaults.update(kw)
        for k, v in defaults.items():
            setattr(self, k, v)


def make(**kw):
    """快速构造一个 fake element (默认 clickable)."""
    defaults = {"is_clickable": True}
    defaults.update(kw)  # 允许显式覆盖
    return FakeElement(**defaults)


# ─── v2.1 基础测试 ────────────────────────────────────


def test_same_state_same_hash():
    """相同结构 → 相同 hash"""
    s1 = [make(class_name="Button", resource_name="login_btn", text="Login")]
    s2 = [make(class_name="Button", resource_name="login_btn", text="Login")]
    assert state_fingerprint(s1) == state_fingerprint(s2), \
        "相同结构应产生相同 hash"


def test_different_rid_different_hash():
    """不同 rid → 不同 hash (LoginPage vs SearchPage)"""
    s1 = [make(class_name="Button", resource_name="login_btn", text="Login")]
    s2 = [make(class_name="Button", resource_name="search_btn", text="Search")]
    assert state_fingerprint(s1) != state_fingerprint(s2), \
        "不同 rid 应产生不同 hash"


def test_non_interactive_with_text_participates():
    """v2.1 修复: 有 text 的非交互节点 (TextView) 参与 hash"""
    s1 = [
        make(class_name="Button", resource_name="login_btn", text="Login"),
        make(class_name="TextView", text="Welcome", is_clickable=False),
    ]
    s2 = [make(class_name="Button", resource_name="login_btn", text="Login")]
    # v2.1: 有 text 的 TextView 参与 hash → s1 != s2
    assert state_fingerprint(s1) != state_fingerprint(s2), \
        "v2.1: 有 text 的 TextView 应参与 hash"
    # TextView 文本变化应影响 hash
    s3 = [
        make(class_name="Button", resource_name="login_btn", text="Login"),
        make(class_name="TextView", text="Goodbye!", is_clickable=False),
    ]
    assert state_fingerprint(s1) != state_fingerprint(s3), \
        "TextView 文本变化应影响 hash"


def test_pure_decorative_ignored():
    """纯装饰节点 (无 text/desc/clickable) 不参与 hash"""
    s1 = [
        make(class_name="Button", resource_name="login_btn", text="Login"),
    ]
    s2 = [
        make(class_name="Button", resource_name="login_btn", text="Login"),
        make(class_name="View", is_clickable=False, is_checkable=False),
        make(class_name="ViewGroup", is_clickable=False, is_checkable=False),
    ]
    assert state_fingerprint(s1) == state_fingerprint(s2), \
        "纯装饰 View/ViewGroup 不应参与 hash"


def test_checkable_included():
    """checkable 节点参与 hash (如复选框)"""
    s1 = [make(class_name="CheckBox", resource_name="cb1", is_clickable=False, is_checkable=True)]
    s2 = [make(class_name="CheckBox", resource_name="cb1", is_clickable=True, is_checkable=False)]
    assert state_fingerprint(s1) != state_fingerprint(s2), \
        "clickable/checkable 标签应参与 hash"


def test_text_truncation():
    """text 截断到 30 字符"""
    s1 = [make(class_name="TextView", resource_name="tv1", text="a" * 30)]
    s2 = [make(class_name="TextView", resource_name="tv1", text="a" * 30)]
    s3 = [make(class_name="TextView", resource_name="tv1", text="a" * 50)]
    assert state_fingerprint(s1) == state_fingerprint(s2)
    assert state_fingerprint(s1) == state_fingerprint(s3), \
        "text 超过 30 字符应被截断"


def test_element_order_independent():
    """节点顺序无关"""
    s1 = [
        make(class_name="Button", resource_name="a"),
        make(class_name="Button", resource_name="b"),
    ]
    s2 = [
        make(class_name="Button", resource_name="b"),
        make(class_name="Button", resource_name="a"),
    ]
    assert state_fingerprint(s1) == state_fingerprint(s2), \
        "节点顺序变化应不影响 hash"


def test_empty_state():
    """空 state 也能算 hash"""
    s1 = []
    s2 = []
    h = state_fingerprint(s1)
    assert len(h) == 16
    assert state_fingerprint(s1) == state_fingerprint(s2)


def test_hash_length():
    """hash 长度 16"""
    s = [make(class_name="Button")]
    h = state_fingerprint(s)
    assert len(h) == 16
    assert all(c in "0123456789abcdef" for c in h)


# ─── v2.3 新增测试 ────────────────────────────────────


def test_list_item_normalized_text_ignored():
    """v2.3: 列表项 text 不参与 hash (滚动/内容变化不影响)"""
    # 滚动前: 8 个菜
    s_before = [
        make(class_name="LinearLayout", resource_name="item_0", text="红烧肉"),
        make(class_name="LinearLayout", resource_name="item_1", text="宫保鸡丁"),
    ]
    # 滚动后: 多了 2 个菜 (新 text)
    s_after = s_before + [
        make(class_name="LinearLayout", resource_name="item_2", text="麻婆豆腐"),
        make(class_name="LinearLayout", resource_name="item_3", text="水煮鱼"),
    ]
    # v2.3: 列表项归一化后 set 相同 → hash 应该相同
    assert state_fingerprint(s_before) == state_fingerprint(s_after), \
        "v2.3: 列表项 text/数量变化应不影响 hash"


def test_list_item_count_does_not_matter():
    """v2.3: 列表项数量变化不影响 hash (滚动加载)"""
    s1 = [make(class_name="LinearLayout", resource_name=f"item_{i}", text=f"item{i}") for i in range(5)]
    s2 = [make(class_name="LinearLayout", resource_name=f"item_{i}", text=f"item{i}") for i in range(20)]
    # set 合并后都是同一个 unique 签
    assert state_fingerprint(s1) == state_fingerprint(s2), \
        "v2.3: 列表项数量变化应不影响 hash"


def test_list_item_different_class_different_hash():
    """v2.3: 不同 app 列表 (item class 不同) hash 区分"""
    app_a = [make(class_name="LinearLayout", resource_name="item_0", text="菜1")]
    app_b = [make(class_name="RelativeLayout", resource_name="row_0", text="菜1")]
    # class 不同 → 归一化后 unique 不同 → hash 不同
    assert state_fingerprint(app_a) != state_fingerprint(app_b), \
        "v2.3: 不同 class 的列表项应产生不同 hash"


def test_input_text_ignored():
    """v2.3: 输入框 text 变化不影响 hash"""
    s_empty = [make(class_name="EditText", resource_name="et_search", text="")]
    s_filled_1 = [make(class_name="EditText", resource_name="et_search", text="鸡")]
    s_filled_2 = [make(class_name="EditText", resource_name="et_search", text="牛肉")]
    # EditText 内容变化不影响 hash
    assert state_fingerprint(s_empty) == state_fingerprint(s_filled_1)
    assert state_fingerprint(s_empty) == state_fingerprint(s_filled_2)
    assert state_fingerprint(s_filled_1) == state_fingerprint(s_filled_2), \
        "v2.3: EditText 内容变化应不影响 hash"


def test_input_text_with_full_class_name():
    """v2.3: 完整类名 (android.widget.EditText) 也算输入框"""
    s1 = [make(class_name="android.widget.EditText", resource_name="et1", text="")]
    s2 = [make(class_name="android.widget.EditText", resource_name="et1", text="hello")]
    # text 变化不影响 hash
    assert state_fingerprint(s1) == state_fingerprint(s2)


def test_input_vs_normal_text_view():
    """v2.3: EditText 忽略 text, 但 TextView 仍签 text"""
    # EditText text 变 → 不影响
    s1 = [make(class_name="EditText", resource_name="et1", text="a")]
    s2 = [make(class_name="EditText", resource_name="et1", text="b")]
    assert state_fingerprint(s1) == state_fingerprint(s2)

    # TextView text 变 → 影响
    s3 = [make(class_name="TextView", resource_name="tv1", text="a", is_clickable=False)]
    s4 = [make(class_name="TextView", resource_name="tv1", text="b", is_clickable=False)]
    assert state_fingerprint(s3) != state_fingerprint(s4), \
        "TextView text 变化应影响 hash (只有 EditText 忽略)"


def test_search_view_ignored():
    """v2.3: SearchView 也算输入框 (text 变化不影响)"""
    s1 = [make(class_name="SearchView", resource_name="sv1", text="鸡")]
    s2 = [make(class_name="SearchView", resource_name="sv1", text="")]
    assert state_fingerprint(s1) == state_fingerprint(s2)


def test_list_item_with_non_list_mixed():
    """v2.3: 列表项和其他节点混合, 列表项归一化, 其他正常签"""
    s1 = [
        make(class_name="Button", resource_name="btn_add", text="Add"),  # 普通
        make(class_name="LinearLayout", resource_name="item_0", text="菜1"),  # 列表项
        make(class_name="LinearLayout", resource_name="item_1", text="菜2"),  # 列表项
    ]
    s2 = [
        make(class_name="Button", resource_name="btn_add", text="Add"),
        make(class_name="LinearLayout", resource_name="item_0", text="菜100"),  # text 变
        make(class_name="LinearLayout", resource_name="item_1", text="菜200"),  # text 变
    ]
    # 普通 Button 不变, 列表项归一化不变 → 整体 hash 不变
    assert state_fingerprint(s1) == state_fingerprint(s2)


# ─── v2.4 新增测试 (bounds 父节点) ─────────────────────────────


class FakeBBox:
    """Mock BoundingBox."""
    def __init__(self, x_min, x_max, y_min, y_max):
        self.x_min = x_min
        self.x_max = x_max
        self.y_min = y_min
        self.y_max = y_max


def make_with_bbox(**kw):
    """构造带 bbox_pixels 的 element."""
    bbox = kw.pop("bbox_pixels", None)
    el = make(**kw)
    if bbox:
        el.bbox_pixels = bbox
    return el


def test_v24_card_grid_scroll_no_hash_change():
    """v2.4: Card 网格滚动 hash 不变 (项内 TextView 也归一)"""
    # 模拟 8 个 CardView, 每个里面有 2 个 TextView (标题+描述)
    s_before = []
    for i in range(8):
        # 卡片 bounds: 200x300, 间隔排开
        x0, y0 = (i % 2) * 250, (i // 2) * 350
        x1, y1 = x0 + 200, y0 + 300
        s_before.append(make_with_bbox(
            class_name="androidx.cardview.widget.CardView",
            resource_name=f"item_{i}",
            text="",  # CardView 本身没 text
            bbox_pixels=FakeBBox(x0, x1, y0, y1),
        ))
        # 标题 TextView (在 CardView 内)
        s_before.append(make_with_bbox(
            class_name="TextView",
            resource_name="",
            text=f"Title {i}",
            is_clickable=False,
            bbox_pixels=FakeBBox(x0 + 10, x0 + 190, y0 + 10, y0 + 50),
        ))
        # 描述 TextView
        s_before.append(make_with_bbox(
            class_name="TextView",
            resource_name="",
            text=f"Description {i}",
            is_clickable=False,
            bbox_pixels=FakeBBox(x0 + 10, x0 + 190, y0 + 60, y0 + 290),
        ))

    # 滚动后: 12 个 CardView
    s_after = []
    for i in range(12):
        x0, y0 = (i % 2) * 250, (i // 2) * 350
        x1, y1 = x0 + 200, y0 + 300
        s_after.append(make_with_bbox(
            class_name="androidx.cardview.widget.CardView",
            resource_name=f"item_{i}",
            text="",
            bbox_pixels=FakeBBox(x0, x1, y0, y1),
        ))
        # text 完全不同 (新内容)
        s_after.append(make_with_bbox(
            class_name="TextView",
            resource_name="",
            text=f"NEW Title {i}",
            is_clickable=False,
            bbox_pixels=FakeBBox(x0 + 10, x0 + 190, y0 + 10, y0 + 50),
        ))
        s_after.append(make_with_bbox(
            class_name="TextView",
            resource_name="",
            text=f"NEW Description {i}",
            is_clickable=False,
            bbox_pixels=FakeBBox(x0 + 10, x0 + 190, y0 + 60, y0 + 290),
        ))

    # v2.4: CardView + 项内 TextView 都归一化, hash 不变
    assert state_fingerprint(s_before) == state_fingerprint(s_after), \
        "v2.4: Card 网格滚动 hash 应不变 (项内 TextView 也归一)"


def test_v24_text_outside_card_still_changes_hash():
    """v2.4: 卡片外的 TextView 文本变化仍影响 hash (普通节点不变)"""
    s1 = [
        # 标题栏 TextView (页面顶部, 不在任何 CardView 内)
        make_with_bbox(
            class_name="TextView",
            text="Welcome",
            is_clickable=False,
            bbox_pixels=FakeBBox(0, 1000, 0, 100),  # 顶部
        ),
        # CardView
        make_with_bbox(
            class_name="androidx.cardview.widget.CardView",
            resource_name="item_0",
            bbox_pixels=FakeBBox(0, 200, 100, 400),
        ),
    ]
    s2 = [
        # 同一个标题栏, text 变
        make_with_bbox(
            class_name="TextView",
            text="Goodbye!",
            is_clickable=False,
            bbox_pixels=FakeBBox(0, 1000, 0, 100),
        ),
        make_with_bbox(
            class_name="androidx.cardview.widget.CardView",
            resource_name="item_0",
            bbox_pixels=FakeBBox(0, 200, 100, 400),
        ),
    ]
    # 标题栏 TextView 在 CardView 外, text 变 → hash 变
    assert state_fingerprint(s1) != state_fingerprint(s2), \
        "v2.4: 卡片外的 TextView 文本变化应影响 hash"


def test_v24_build_parent_map_correct():
    """v2.4: build_parent_map 正确构建父子关系"""
    # 大容器 (RecyclerView)
    container = make_with_bbox(
        class_name="RecyclerView",
        bbox_pixels=FakeBBox(0, 1000, 0, 2000),
    )
    # CardView (在容器内)
    card = make_with_bbox(
        class_name="androidx.cardview.widget.CardView",
        resource_name="item_0",
        bbox_pixels=FakeBBox(10, 200, 10, 300),
    )
    # TextView (在 CardView 内)
    tv = make_with_bbox(
        class_name="TextView",
        text="Hello",
        is_clickable=False,
        bbox_pixels=FakeBBox(20, 180, 20, 100),
    )
    # TextView (在容器内, 不在任何 CardView 内) - 模拟标题栏
    tv_outside = make_with_bbox(
        class_name="TextView",
        text="Title",
        is_clickable=False,
        bbox_pixels=FakeBBox(10, 990, 10, 50),
    )

    elements = [container, card, tv, tv_outside]
    parent_map = build_parent_map(elements)

    # TextView 的父节点应该是 CardView
    assert parent_map.get(id(tv)) is card
    # 标题栏 TextView 的父节点应该是 RecyclerView
    assert parent_map.get(id(tv_outside)) is container
    # CardView 的父节点应该是 RecyclerView
    assert parent_map.get(id(card)) is container


def test_v24_generic_list_item_in_recyclerview():
    """v2.4: 父链上有 RecyclerView, 任意 LinearLayout 项内子节点都归一化 (无规律 rid)"""
    # RecyclerView
    rv = make_with_bbox(
        class_name="androidx.recyclerview.widget.RecyclerView",
        bbox_pixels=FakeBBox(0, 1000, 0, 2000),
    )
    # 列表项: 名字无规律的 LinearLayout
    item_layout = make_with_bbox(
        class_name="LinearLayout",
        resource_name="reward_card_layout",  # 没数字后缀, 无 Item/Card 模式
        is_clickable=True,
        bbox_pixels=FakeBBox(10, 500, 10, 300),
    )
    # 项内 TextView (标题)
    tv_title = make_with_bbox(
        class_name="TextView",
        text="Reward 1",
        is_clickable=False,
        bbox_pixels=FakeBBox(20, 480, 20, 100),
    )
    # 项内 TextView (描述)
    tv_desc = make_with_bbox(
        class_name="TextView",
        text="10% off",
        is_clickable=False,
        bbox_pixels=FakeBBox(20, 480, 110, 200),
    )

    # 滚动后 (item 多了, text 变了)
    rv2 = make_with_bbox(
        class_name="androidx.recyclerview.widget.RecyclerView",
        bbox_pixels=FakeBBox(0, 1000, 0, 2000),
    )
    item_layout2 = make_with_bbox(
        class_name="LinearLayout",
        resource_name="reward_card_layout",
        is_clickable=True,
        bbox_pixels=FakeBBox(10, 500, 10, 300),
    )
    tv_title2 = make_with_bbox(
        class_name="TextView",
        text="Reward 5",  # text 变
        is_clickable=False,
        bbox_pixels=FakeBBox(20, 480, 20, 100),
    )
    tv_desc2 = make_with_bbox(
        class_name="TextView",
        text="50% off",  # text 变
        is_clickable=False,
        bbox_pixels=FakeBBox(20, 480, 110, 200),
    )

    s1 = [rv, item_layout, tv_title, tv_desc]
    s2 = [rv2, item_layout2, tv_title2, tv_desc2]

    # v2.4 增强: 父链上有 RecyclerView, 即使 LinearLayout 名字无规律,
    # 项内 TextView 也归一化不签 text → hash 不变
    assert state_fingerprint(s1) == state_fingerprint(s2), \
        "v2.4: 父链上有 RecyclerView 的无规律列表项, hash 应不变"


def test_v24_nested_layers_inside_list_item():
    """v2.4: 列表项内多层嵌套, 内层节点也归一化"""
    # RecyclerView
    rv = make_with_bbox(
        class_name="androidx.recyclerview.widget.RecyclerView",
        bbox_pixels=FakeBBox(0, 1000, 0, 2000),
    )
    # CardView (列表项)
    card = make_with_bbox(
        class_name="androidx.cardview.widget.CardView",
        resource_name="item_0",
        is_clickable=True,
        bbox_pixels=FakeBBox(10, 500, 10, 300),
    )
    # LinearLayout (CardView 内, 多套一层)
    inner_layout = make_with_bbox(
        class_name="LinearLayout",
        bbox_pixels=FakeBBox(20, 480, 20, 280),
    )
    # FrameLayout (再多套一层)
    frame = make_with_bbox(
        class_name="FrameLayout",
        bbox_pixels=FakeBBox(30, 470, 30, 270),
    )
    # TextView (在最内层)
    tv = make_with_bbox(
        class_name="TextView",
        text="Deep nested text",
        is_clickable=False,
        bbox_pixels=FakeBBox(40, 460, 40, 200),
    )

    s1 = [rv, card, inner_layout, frame, tv]

    # 改 text, 滚动后
    tv2 = make_with_bbox(
        class_name="TextView",
        text="Changed text",  # text 变
        is_clickable=False,
        bbox_pixels=FakeBBox(40, 460, 40, 200),
    )
    s2 = [rv, card, inner_layout, frame, tv2]

    # 父链上能找到 CardView (列表项), 深层 TextView 也归一化 → hash 不变
    assert state_fingerprint(s1) == state_fingerprint(s2), \
        "v2.4: 深层嵌套的列表项内 TextView 也应归一化"


# ─── 跑测试 ─────────────────────────────────────


def run_all():
    tests = [
        # v2.1 基础
        test_same_state_same_hash,
        test_different_rid_different_hash,
        test_non_interactive_with_text_participates,
        test_pure_decorative_ignored,
        test_checkable_included,
        test_text_truncation,
        test_element_order_independent,
        test_empty_state,
        test_hash_length,
        # v2.3 新增
        test_list_item_normalized_text_ignored,
        test_list_item_count_does_not_matter,
        test_list_item_different_class_different_hash,
        test_input_text_ignored,
        test_input_text_with_full_class_name,
        test_input_vs_normal_text_view,
        test_search_view_ignored,
        test_list_item_with_non_list_mixed,
        # v2.4 新增
        test_v24_card_grid_scroll_no_hash_change,
        test_v24_text_outside_card_still_changes_hash,
        test_v24_build_parent_map_correct,
        test_v24_generic_list_item_in_recyclerview,
        test_v24_nested_layers_inside_list_item,
    ]
    passed = 0
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {t.__name__}: {e}")
            failed += 1
        except Exception as e:
            print(f"  ERROR {t.__name__}: {type(e).__name__}: {e}")
            failed += 1

    print(f"\n{passed}/{passed+failed} passed")
    return failed == 0


if __name__ == "__main__":
    success = run_all()
    sys.exit(0 if success else 1)
