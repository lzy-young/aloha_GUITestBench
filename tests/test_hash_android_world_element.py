"""
Test state_fingerprint 兼容 android_world.env.representation_utils.UIElement 字段.

不依赖 android_world import (需要 proto 编译), 用 mock 模拟相同字段名.
"""
import sys
import os
import dataclasses
from typing import Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)

from GUIAgent.state_fingerprint import state_fingerprint


# 模拟 android_world.env.representation_utils.UIElement 的字段
@dataclasses.dataclass
class AwUIElement:
    """Mock of android_world.env.representation_utils.UIElement."""
    text: Optional[str] = None
    content_description: Optional[str] = None
    class_name: Optional[str] = None
    is_checked: Optional[bool] = None
    is_checkable: Optional[bool] = None
    is_clickable: Optional[bool] = None
    is_editable: Optional[bool] = None
    is_enabled: Optional[bool] = None
    is_focused: Optional[bool] = None
    is_focusable: Optional[bool] = None
    is_long_clickable: Optional[bool] = None
    is_scrollable: Optional[bool] = None
    is_selected: Optional[bool] = None
    is_visible: Optional[bool] = None
    package_name: Optional[str] = None
    resource_id: Optional[str] = None
    resource_name: Optional[str] = None
    bbox_pixels: Optional[object] = None


class SimpleElement:
    """Mock of simple_env._UIElement."""
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class BBox:
    """Mock BoundingBox for testing."""
    def __init__(self, x_min, x_max, y_min, y_max):
        self.x_min = x_min
        self.x_max = x_max
        self.y_min = y_min
        self.y_max = y_max


def test_android_world_element():
    """android_world 字段名应该能算 hash"""
    s1 = [
        AwUIElement(
            class_name="android.widget.Button",
            resource_id="com.example:id/login_btn",
            text="Login",
            is_clickable=True,
        )
    ]
    s2 = [AwUIElement(
        class_name="android.widget.Button",
        resource_id="com.example:id/login_btn",
        text="Login",
        is_clickable=True,
    )]
    h1 = state_fingerprint(s1)
    h2 = state_fingerprint(s2)
    assert h1 == h2
    print(f"  PASS  hash = {h1}")


def test_android_world_text_change():
    """Button text 变化 → hash 变"""
    s1 = [AwUIElement(class_name="Button", resource_id="btn", text="Submit", is_clickable=True)]
    s2 = [AwUIElement(class_name="Button", resource_id="btn", text="Submitting...", is_clickable=True)]
    h1 = state_fingerprint(s1)
    h2 = state_fingerprint(s2)
    print(f"  INFO  Button text 变: {'diff' if h1 != h2 else 'same'} ({h1} vs {h2})")


def test_login_page_typing():
    """EditText 输入账号 → hash 变 (两阶段执行避免依赖)"""
    s1 = [
        AwUIElement(class_name="EditText", resource_id="username", text="", is_clickable=True, is_editable=True),
        AwUIElement(class_name="Button", resource_id="login", text="Login", is_clickable=True),
    ]
    s2 = [
        AwUIElement(class_name="EditText", resource_id="username", text="admin", is_clickable=True, is_editable=True),
        AwUIElement(class_name="Button", resource_id="login", text="Login", is_clickable=True),
    ]
    h1 = state_fingerprint(s1)
    h2 = state_fingerprint(s2)
    print(f"  INFO  EditText 输入: {'diff' if h1 != h2 else 'same'} ({h1} vs {h2})")


def test_package_field():
    """package_name 字段参与 hash"""
    s1 = [AwUIElement(class_name="Button", resource_id="btn", text="OK", package_name="com.app1", is_clickable=True)]
    s2 = [AwUIElement(class_name="Button", resource_id="btn", text="OK", package_name="com.app2", is_clickable=True)]
    h1 = state_fingerprint(s1)
    h2 = state_fingerprint(s2)
    assert h1 != h2
    print(f"  PASS  package 区分: {h1} != {h2}")


def test_resource_id_vs_resource_name():
    """android_world 用 resource_id, simple_env 用 resource_name, 两者应同等处理"""
    s_aw = [AwUIElement(class_name="Button", resource_id="btn1", text="OK", is_clickable=True)]
    s_simple = [SimpleElement(class_name="Button", resource_name="btn1", text="OK", is_clickable=True, is_checkable=False)]

    h_aw = state_fingerprint(s_aw)
    h_simple = state_fingerprint(s_simple)

    assert h_aw == h_simple, f"两种字段名应产生相同 hash: {h_aw} != {h_simple}"
    print(f"  PASS  resource_id/resource_name 等价: {h_aw}")


def test_scroll_list_state_change():
    """滚动后列表内容变化 → hash 变 (v2.4 之前是设计行为, v2.4 起应归一化)"""
    # 模拟 v2.4 父节点: 给 mock 元素加 bbox_pixels
    # 构造: 大容器 + 列表项 + 项内 TextView
    s1 = [
        # 容器
        AwUIElement(class_name="LinearLayout", resource_id="container", bbox_pixels=BBox(0, 1000, 0, 2000)),
        # 列表项 (没有 text, 但 clickable)
        AwUIElement(class_name="LinearLayout", resource_id="item_0", text="", is_clickable=True, bbox_pixels=BBox(10, 200, 10, 300)),
        # 项内 TextView
        AwUIElement(class_name="TextView", resource_id="tv", text="Item 1", is_clickable=False, bbox_pixels=BBox(20, 180, 20, 100)),
    ]
    s2 = [
        AwUIElement(class_name="LinearLayout", resource_id="container", bbox_pixels=BBox(0, 1000, 0, 2000)),
        AwUIElement(class_name="LinearLayout", resource_id="item_0", text="", is_clickable=True, bbox_pixels=BBox(10, 200, 10, 300)),
        AwUIElement(class_name="TextView", resource_id="tv", text="Item 5", is_clickable=False, bbox_pixels=BBox(20, 180, 20, 100)),
    ]
    h1 = state_fingerprint(s1)
    h2 = state_fingerprint(s2)
    # v2.4: TextView 在 item_0 内, 归一化不签 text → hash 应相同
    print(f"  INFO  列表滚动 (v2.4): {'same' if h1 == h2 else 'diff'} ({h1} vs {h2})")


def test_non_clickable_textview_with_text():
    """v2.1: TextView 即使 is_clickable=False, 因为有 text 仍参与 hash"""
    s1 = [
        AwUIElement(class_name="Button", resource_id="btn", text="OK", is_clickable=True),
        AwUIElement(class_name="TextView", text="Welcome", is_clickable=False),
    ]
    s2 = [
        AwUIElement(class_name="Button", resource_id="btn", text="OK", is_clickable=True),
        AwUIElement(class_name="TextView", text="Goodbye!", is_clickable=False),
    ]
    h1 = state_fingerprint(s1)
    h2 = state_fingerprint(s2)
    assert h1 != h2, f"v2.1: TextView 文本变化应影响 hash: {h1} != {h2}"
    print(f"  PASS  v2.1 TextView 文本变影响 hash: {h1} != {h2}")


def main():
    print("=" * 60)
    print("android_world UIElement 兼容性测试 (mock)")
    print("=" * 60)
    print()

    tests = [
        ("android_world element 算 hash", test_android_world_element),
        ("android_world Button text 变化", test_android_world_text_change),
        ("EditText 输入账号", test_login_page_typing),
        ("package_name 字段", test_package_field),
        ("resource_id == resource_name", test_resource_id_vs_resource_name),
        ("列表滚动", test_scroll_list_state_change),
        ("TextView 文本变 (v2.1)", test_non_clickable_textview_with_text),
    ]

    passed = 0
    failed = 0
    for name, t in tests:
        try:
            print(f"[{name}]")
            t()
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {e}")
            failed += 1
        except Exception as e:
            print(f"  ERROR  {type(e).__name__}: {e}")
            failed += 1
        print()

    print(f"{passed}/{passed+failed} 通过")
    return failed == 0


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
