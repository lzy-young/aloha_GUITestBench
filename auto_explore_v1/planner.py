"""planner.py - LLM 决策层 (B 模式)

包装 aloha 项目的 AlohaActAdapter, 接入 BFS 探索.

调用方式 (单步 + stop sentinel):
    obs = planner.build_observation(state, screenshot_path)  # state -> Observation
    actions = planner.agent.call(observation=obs)             # 单步预测
    action_dict = json.loads(actions[0])                      # 解析 action
    # action_dict: {"action_type": "click", "x": 100, "y": 200}
    # 如果 actions[0] == "NOOP" 表示子任务完成, 探索可结束
    # 如果 actions[0] 是 stop sentinel, 表示 method 测完

测 method 时调用方式:
    action = planner.step(state, screenshot, method_hint="click")
    # LLM 会接到 task: "Test the method: 'click' on the current screen. ... return stop when finished."
    # LLM 选 action 试这个 method, 完事报 {"action_type": "stop"}
"""
import os
import json
import tempfile
from typing import Any, Optional

try:
    from GUIAgent.aloha_adapter import AlohaActAdapter
except ImportError:
    AlohaActAdapter = None

try:
    from android_world.agents.seeact_utils import format_and_filter_elements
except ImportError:
    format_and_filter_elements = None

try:
    from core.data_model import Observation
except ImportError:
    Observation = None


# BFS 探索专用的 task 描述 (不是 navigation task)
EXPLORATION_TASK = (
    "Systematically explore the current screen by interacting with "
    "different UI elements (buttons, text fields, lists, menus, etc.). "
    "Test one element at a time to discover bugs, crashes, and broken "
    "behaviors. Avoid repeating actions on the same element."
)


# LLM "测完 method" 的 sentinel 字符串
__all__ = [
    "AlohaExplorerPlanner",
    "save_state_pixels",
    "clear_screenshot_cache",
    "_is_stop_string",
    "_is_stop_action",
    "EXPLORATION_TASK",
    "STOP_STRINGS",
]

STOP_STRINGS = (
    "stop", "STOP", "Stop",
    "answer", "task complete", "task_complete",
    '{"action_type": "stop"}',
    '{"action_type": "answer"}',
    '{"action_type": "status"}',
)


def _is_stop_string(s: str) -> bool:
    """检查 LLM 返回的字符串是否是 stop sentinel"""
    return s in STOP_STRINGS or s.strip() in STOP_STRINGS


def _is_stop_action(action) -> bool:
    """检查 action dict 是否是 stop sentinel"""
    if action is None:
        return True
    t = action.get("action_type", "")
    if t in ("stop", "answer", "status", "complete", "task_complete"):
        return True
    s = action.get("status", "")
    if s in ("complete", "done", "finished"):
        return True
    return False


class AlohaExplorerPlanner:
    """包装 AlohaActAdapter, 单步调用, 适合 BFS 探索

    task = "explore untested elements systematically"
    每步:
        1. build_observation(state, screenshot_path) -> Observation
        2. agent.call(observation) -> list[str]  (单步)
        3. parse_action(actions[0]) -> dict  (含 action_type/x/y)
    """

    def __init__(
        self,
        app_name: str = "broccoli",
        task: str = None,
    ):
        if AlohaActAdapter is None:
            raise ImportError("aloha_adapter not importable, 走真人模式")
        if Observation is None:
            raise ImportError("core.data_model.Observation not importable")

        self._app_name = app_name
        self._task = task or EXPLORATION_TASK

        # 跟 aloha_test.py 一样, 直接让 adapter 内部读 config.yaml + 初始化 components
        # (避免在 planner 里再写一遍 config 加载逻辑)
        self.agent = AlohaActAdapter(task=self._task, app_name=app_name)

    def build_observation(
        self,
        state: Any,
        screenshot_path: str,
        prev_screenshot: str = None,
        prev_action: dict = None,
        method_hint: str = None,
        test_task: str = None,
        procedure: list = None,
    ) -> Any:
        """从 state + screenshot_path 构造 Observation 喂给 adapter
        state.ui_elements -> SeeActElement list (走 format_and_filter_elements)

        新增字段:
        - prev_screenshot: 上一步执行前的截图 (合 reflect 进 planner)
        - prev_action: 上一步动作 (合 reflect 进 planner)
        - method_hint: BFS 当前测的 method (替代 TaskDecomposer)
        - test_task: TaskGenerator 生成的具体测试任务描述
        - procedure: TaskGenerator 生成的 step-by-step NL 步骤

        ★ BFS 探索: ui_text 只喂 candidates (KB 过滤后的可识别元素),
          防止 planner 随便乱点 screen 上其他非 BFS 焦点元素.
          减 token + 提升精度.
        """
        if format_and_filter_elements is None:
            raise ImportError("seeact_utils not importable")

        # ★ 走 candidates 过滤: 只保留 text/desc/hint/rid 非空的元素
        try:
            from .filter import candidates
            ui_elements = candidates(state.ui_elements)
        except Exception as e:
            print(f"  ⚠️ candidates 过滤失败, 兜底用全量: {e}")
            ui_elements = state.ui_elements

        seeact_elements = format_and_filter_elements(ui_elements)
        return Observation(
            url="",
            text_desc=seeact_elements,
            image_dir=screenshot_path,
            prev_image_dir=prev_screenshot or "",
            prev_action=prev_action or {},
            method_hint=method_hint or "",
            test_task=test_task or "",
            procedure=procedure or [],
        )

    def step(
        self,
        state: Any,
        screenshot_path: str,
        method_hint: str = None,
        prev_screenshot: str = None,
        prev_action: dict = None,
        test_task: str = None,
        procedure: list = None,
    ) -> Optional[dict]:
        """单步调用, 返回 action dict (None 表示 NOOP/任务完成)

        method_hint: 测 method 模式时传 method 名, 写到 Observation.method_hint
                     (不再改 self.agent.task, 由 planner prompt 模板读 method_hint)
        prev_screenshot / prev_action: 上一步信息, 写到 Observation.prev_image_dir / prev_action
                                       (合 reflect 进 planner, 替代独立 reflect LLM call)
        LLM 测完报 {"action_type": "stop"} (sentinel), 被 _is_stop_string 拦截

        返回的 dict 形如:
            {"action_type": "click", "x": 100, "y": 200}
            {"action_type": "long_press", "x": 100, "y": 200}
            {"action_type": "input_text", "text": "..."}
            {"action_type": "navigate_back"}
            {"action_type": "stop"}     # LLM 报测完 (子循环退出)
        """
        obs = self.build_observation(
            state, screenshot_path,
            prev_screenshot=prev_screenshot,
            prev_action=prev_action,
            method_hint=method_hint,
            test_task=test_task,
            procedure=procedure,
        )
        actions = self.agent.call(observation=obs)

        if not actions:
            return None
        first = actions[0]
        if first == "NOOP":
            return None
        if _is_stop_string(first):
            return {"action_type": "stop", "raw": first}
        try:
            return json.loads(first)
        except Exception as e:
            print(f"  ⚠️ 解析 action 失败: {first!r} ({e})")
            return None


_SCREENSHOT_CACHE = {}  # state_id(id) -> path (LRU 不必要, 直接 clear)


def save_state_pixels(state: Any, dir: str = None) -> str:
    """把 state.pixels 保存成 png, 返回文件路径
    给 adapter 喂 image_dir 用

    加速: 同一 state object (id 相同) 不重复截图
    """
    if dir is None:
        dir = tempfile.gettempdir()
    if os.environ.get("GUITESTBENCH_ARTIFACT_DIR"):
        dir = os.path.join(os.environ["GUITESTBENCH_ARTIFACT_DIR"], "screenshots")
    os.makedirs(dir, exist_ok=True)

    pixels = getattr(state, "pixels", None)
    if pixels is None:
        raise ValueError("state.pixels 为空, 无法保存截图")

    # 缓存: state object id 相同 -> 复用截图
    cache_key = id(state)
    if cache_key in _SCREENSHOT_CACHE:
        cached_path = _SCREENSHOT_CACHE[cache_key]
        # 验证文件还在
        if os.path.exists(cached_path):
            return cached_path

    from PIL import Image
    import datetime
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = os.path.join(dir, f"explore_state_{ts}.png")
    if not isinstance(pixels, Image.Image):
        import numpy as np
        pixels = Image.fromarray(np.array(pixels))
    pixels.convert("RGB").save(path)

    _SCREENSHOT_CACHE[cache_key] = path
    return path


def clear_screenshot_cache():
    """清空截图缓存 (测完 method 后调)"""
    _SCREENSHOT_CACHE.clear()
