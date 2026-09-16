"""
Unit tests for auto_explore_v1 (mocked environment).

不需要 emulator, 用 mock 测 BFS 逻辑.
"""
import sys
import os

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)

from auto_explore_v1 import AutoExplorerV1, MANUAL_KB, _short_class_name


# ─── Mock 环境 ─────────────────────────────

class FakeBBox:
    def __init__(self, x_min, x_max, y_min, y_max):
        self.x_min = x_min
        self.x_max = x_max
        self.y_min = y_min
        self.y_max = y_max


class FakeElement:
    def __init__(self, class_name="Button", text="", resource_id="",
                 is_clickable=True, is_checkable=False, bbox=None):
        self.class_name = class_name
        self.text = text
        self.content_description = ""
        self.resource_id = resource_id
        self.resource_name = resource_id
        self.package_name = "com.test"
        self.is_clickable = is_clickable
        self.is_checkable = is_checkable
        self.is_visible = True
        self.bbox_pixels = bbox


class FakeState:
    def __init__(self, elements):
        self.ui_elements = elements
        self.pixels = b"fake"


class FakeEnv:
    """Mock AppEnvironmentManager"""
    def __init__(self):
        self._states = []
        self._current_idx = 0
        self.action_log = []

    def add_state(self, elements):
        self._states.append(FakeState(elements))

    def get_state(self, wait_to_stabilize=True):
        return self._states[self._current_idx % len(self._states)]

    def advance(self):
        """模拟点击后切换 state"""
        self._current_idx += 1

    def execute_adb_action(self, action, observation):
        self.action_log.append(action)
        if action.action_type == "click":
            self.advance()  # 模拟跳转
        elif action.action_type == "navigate_back":
            self.advance()  # 模拟回退

    def get_observation(self):
        return type('Obs', (), {'text_desc': []})()

    def close(self):
        pass


# ─── 单元测试 ─────────────────────────────


def test_short_class_name():
    assert _short_class_name("android.widget.Button") == "Button"
    assert _short_class_name("androidx.appcompat.widget.SearchView") == "SearchView"
    assert _short_class_name("LinearLayout") == "LinearLayout"
    assert _short_class_name("") == ""
    assert _short_class_name(None) == ""


def test_manual_kb_coverage():
    """KB 覆盖主流 widget"""
    assert "Button" in MANUAL_KB
    assert "EditText" in MANUAL_KB
    assert "SearchView" in MANUAL_KB
    assert "MaterialButton" in MANUAL_KB  # v1.0 KB 扩展
    assert "FloatingActionButton" in MANUAL_KB  # v1.0 KB 扩展
    assert len(MANUAL_KB) >= 10  # v1.0 有 23 条


def test_kb_loaded_from_json():
    """KB 从 kb_v1.json 加载"""
    # MANUAL_KB 应该从文件加载, 含 v1.0 扩展的 widget
    assert "MaterialButton" in MANUAL_KB
    assert "FloatingActionButton" in MANUAL_KB
    assert "TabLayout" in MANUAL_KB
    # 检查 Button 至少有 3 个 method
    assert len(MANUAL_KB["Button"]) >= 3
    # 检查 EditText 包含特殊字符测试
    assert "type_special_chars" in MANUAL_KB["EditText"]


def test_explore_method_exists():
    """explore 方法存在 (新设计 human/llm 共用)"""
    env = FakeEnv()
    env.add_state([FakeElement(class_name="Button", text="OK")])
    explorer = AutoExplorerV1(env, "test")
    assert hasattr(explorer, "explore")
    assert hasattr(explorer, "_test_method")
    assert hasattr(explorer, "_test_method_human")
    assert hasattr(explorer, "_test_method_llm")


def test_enqueue_dedup():
    """相同 hash 不重复入队"""
    env = FakeEnv()
    elements = [FakeElement(class_name="Button", text="OK")]
    env.add_state(elements)
    env.add_state(elements)  # 同样的 state

    explorer = AutoExplorerV1(env, "test")
    state = env.get_state()
    h = explorer._compute_hash(state)

    explorer._enqueue_if_new(h, state)
    assert len(explorer._state_queue) == 1

    # 再次入队: 应该被跳过
    explorer._enqueue_if_new(h, state)
    assert len(explorer._state_queue) == 1


def test_is_fully_tested():
    """测完判定 (新版: _tested_states 集合)"""
    env = FakeEnv()
    explorer = AutoExplorerV1(env, "test")
    h = "abc123"

    # 还没测过
    assert not explorer._is_fully_tested(h)

    # mark tested
    explorer._mark_state_tested(h)
    assert explorer._is_fully_tested(h)


def test_stuck_detection():
    """卡死检测: 最近 5 步重复"""
    env = FakeEnv()
    explorer = AutoExplorerV1(env, "test")

    # 不够 5 步
    explorer._last_hashes.extend(["a", "a", "a"])
    assert not explorer._is_stuck(5)

    # 5 步全一样
    explorer._last_hashes.extend(["a", "a"])
    assert explorer._is_stuck(5)

    # 5 步有差异
    explorer._last_hashes = __import__("collections").deque(
        ["a", "b", "a", "b", "a"], maxlen=5
    )
    assert not explorer._is_stuck(5)


def test_retrieve_test_methods():
    """按 widget type 拿 KB"""
    env = FakeEnv()
    state = FakeState([
        FakeElement(class_name="android.widget.Button", text="OK", is_clickable=True),
        FakeElement(class_name="android.widget.EditText", text="", is_clickable=True),
        FakeElement(class_name="android.widget.TextView", text="hello", is_clickable=False),
    ])

    explorer = AutoExplorerV1(env, "test")
    methods = explorer._retrieve_test_methods(state)

    # Button + EditText 的 method 都要有
    assert "tap" in methods  # Button
    # v1.0 KB 中 EditText 是 type_normal_text, 不是 type_text
    assert "type_normal_text" in methods  # EditText (v1.0)
    # TextView 不可点, 不参与
    assert len(methods) >= 3


def test_full_bfs_loop_with_mock():
    """完整 BFS 循环 (mock 决策)"""
    env = FakeEnv()
    # 3 个不同 state
    env.add_state([FakeElement(class_name="Button", text="A", is_clickable=True)])
    env.add_state([FakeElement(class_name="Button", text="B", is_clickable=True)])
    env.add_state([FakeElement(class_name="Button", text="C", is_clickable=True)])

    explorer = AutoExplorerV1(env, "test")
    # mock 掉 replay (避免真的 launch_app 找不到 app=test)
    explorer._replay_to_target = lambda h, chain: True
    # mock 掉 _test_method_human 让它能自动 pass (避免 input 阻塞)
    def fake_test_method(method):
        return ([], env.get_state(), "pass")
    explorer._test_method = fake_test_method

    result = explorer.explore(max_steps=5)

    # 验证: 探索完成, 至少测过一些 method
    assert "steps" in result
    assert "unique_states" in result
    assert result["total_methods_tested"] >= 1
    print(f"  → steps={result['steps']} unique={result['unique_states']} methods={result['total_methods_tested']}")


def test_v24_hash_integration():
    """v2.4 hash 集成: 滚动列表 hash 不变 → 不入队 (因为 visited)"""
    env = FakeEnv()

    # 构造 8 个列表项
    list_before = []
    for i in range(8):
        list_before.append(FakeElement(
            class_name="androidx.cardview.widget.CardView",
            resource_id=f"item_{i}",
            is_clickable=True,
            bbox=FakeBBox((i % 2) * 250, (i % 2) * 250 + 200,
                          (i // 2) * 300, (i // 2) * 300 + 280),
        ))

    # 滚动后 12 个列表项 (text 全变)
    list_after = []
    for i in range(12):
        list_after.append(FakeElement(
            class_name="androidx.cardview.widget.CardView",
            resource_id=f"item_{i}",
            is_clickable=True,
            bbox=FakeBBox((i % 2) * 250, (i % 2) * 250 + 200,
                          (i // 2) * 300, (i // 2) * 300 + 280),
        ))

    env.add_state(list_before)
    env.add_state(list_after)

    # 不通过 explore(), 直接调内部方法避免循环依赖
    from GUIAgent.state_fingerprint import state_fingerprint

    s0 = env._states[0]
    s1 = env._states[1]
    h1 = state_fingerprint(s0.ui_elements)
    h2 = state_fingerprint(s1.ui_elements)

    # v2.4: 滚动 hash 不变
    assert h1 == h2, f"v2.4 集成失败: 滚动后 hash 变了 {h1} != {h2}"
    print(f"  PASS  v2.4 集成 OK: 滚动 hash 相同 ({h1[:8]}...)")


# ─── 跑测试 ─────────────────────────────


def run_all():
    tests = [
        test_short_class_name,
        test_manual_kb_coverage,
        test_kb_loaded_from_json,
        test_human_mode_method_exists,
        test_enqueue_dedup,
        test_is_fully_tested,
        test_stuck_detection,
        test_retrieve_test_methods,
        test_full_bfs_loop_with_mock,
        test_v24_hash_integration,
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
