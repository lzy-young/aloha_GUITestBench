"""replay.py - chain 重放 (测 method 前还原到目标 state)

每个测 method 的流程:
    1. 重启 app (回到初始 state), sleep 2s 等冷启动
    2. 走 chain, 每步执行 + sleep 1s 等 UI 反应
    3. 读新 state, 算 hash, 与目标 h 对比

支持两种 chain step 格式:
    1. {action_type: "click", x: 100, y: 200}                # LLM 格式
    2. {type: "click", text: "...", resource_id: "..."}        # 旧 human 格式
    3. {type: "back"} / {action_type: "navigate_back"}
    4. {type: "test_method" / "llm_action" / "free_op" ...}  # 跳过
"""
import time
from typing import Any, Dict

from android_world.env.json_action import JSONAction
from android_world.env import adb_utils

from .actions import execute_action
from .chain import Chain
from .filter import candidates
from .app_boundary import is_out_of_app


def _launch_app_after_restore(env: Any, app_name: str) -> bool:
    """snapshot 还原后显式启动 app.

    restore_snapshot 只做 "close_app + 覆盖 /data/data 目录",
    不会拉起 app 进程, 必须手动 am start,
    否则 chain 第一步 click 会落在 home screen 上, hash 永远对不上.

    Args:
        env:  emulator 环境 (AppEnvironmentManager / AndroidEnvInterface)
        app_name: app 逻辑名 (如 "broccoli"), 会查 ACTIVITY_MAP 拿 activity
    """
    try:
        from GUITestBench.constant import ACTIVITY_MAP
        activity = ACTIVITY_MAP.get(app_name) or adb_utils.get_adb_activity(app_name)
        if not activity:
            raise ValueError(f"No launch activity for {app_name}")
    except Exception as e:
        print(f"    ⚠️ 找不到 {app_name} 的 activity: {e}")
        return False
    controller = (
        getattr(env, "env", None)
        or getattr(env, "controller", None)
        or env
    )
    try:
        response = adb_utils.issue_generic_request(
            # NEW_TASK | CLEAR_TASK removes external activities (e.g. a file
            # picker) left on top of the app's previous task.
            ["shell", "am", "start", "-W", "-f", "0x10008000", "-n", activity], controller
        )
        from android_env.proto import adb_pb2
        output = response.generic.output.decode("utf-8", errors="replace")
        if response.status != adb_pb2.AdbResponse.Status.OK or "Error:" in output:
            raise RuntimeError(output or str(response.error_message))
        return True
    except Exception as e:
        print(f"    ⚠️ am start 失败 ({app_name}): {e}")
        return False


def _find_element_by_label(state: Any, label: str, prefer_class: str = None):
    """在 candidates 里找匹配 label 的元素
    匹配顺序: text 完全匹配 > resource_id 后缀匹配 > text 包含
    找到返回 (element, bbox_center) 或 None
    """
    for el in candidates(state.ui_elements):
        text = getattr(el, "text", "") or ""
        rid = getattr(el, "resource_id", "") or getattr(el, "resource_name", "") or ""
        cls = (getattr(el, "class_name", "") or "").split(".")[-1]
        if prefer_class and cls != prefer_class:
            continue
        if label == text or label == rid or (rid and rid.endswith(f":id/{label}")):
            bbox = getattr(el, "bbox_pixels", None) or getattr(el, "bbox", None)
            if bbox:
                cx = (bbox.x_min + bbox.x_max) // 2
                cy = (bbox.y_min + bbox.y_max) // 2
                return el, cx, cy
    # fallback: 包含匹配
    for el in candidates(state.ui_elements):
        text = getattr(el, "text", "") or ""
        rid = getattr(el, "resource_id", "") or ""
        if label in text or (rid and label in rid):
            bbox = getattr(el, "bbox_pixels", None) or getattr(el, "bbox", None)
            if bbox:
                cx = (bbox.x_min + bbox.x_max) // 2
                cy = (bbox.y_min + bbox.y_max) // 2
                return el, cx, cy
    return None


def _find_input_target(state: Any):
    """找当前可输入的 EditText/文本框, 找不到返回 None"""
    for el in candidates(state.ui_elements):
        cls = (getattr(el, "class_name", "") or "").split(".")[-1]
        if cls in ("EditText", "SearchView"):
            bbox = getattr(el, "bbox_pixels", None) or getattr(el, "bbox", None)
            if bbox:
                cx = (bbox.x_min + bbox.x_max) // 2
                cy = (bbox.y_min + bbox.y_max) // 2
                return cx, cy
    return None


def _replay_step(env: Any, step: Dict[str, Any], state: Any) -> bool:
    """重放单步, 成功返回 True

    支持两种 chain step 格式:
    1. {type: "click", text: "...", resource_id: "..."}     # 旧 human 格式
    2. {action_type: "click", x: 100, y: 200}                # 新 LLM 格式
    """
    # 新格式: action_type 字段
    action_type = step.get("action_type")
    if action_type:
        try:
            # 直接用 x/y 重建 JSONAction
            json_action = JSONAction(**step)
            execute_action(env, json_action)
            return True
        except Exception as e:
            print(f"    ⚠️ replay action {action_type} 失败: {e}")
            return False

    # 旧格式: type 字段
    t = step.get("type")
    if t == "click":
        # 优先用 text 重定位, 再用 class+text 组合
        text = step.get("text", "") or ""
        rid = step.get("resource_id", "") or ""
        cls = step.get("class", "") or ""
        result = _find_element_by_label(state, text) if text else None
        if result is None and rid:
            result = _find_element_by_label(state, rid)
        if result is None:
            print(f"    ⚠️ replay 失败: 找不到 click 目标 '{text}' / '{rid}'")
            return False
        _el, cx, cy = result
        try:
            execute_action(env, JSONAction(action_type="click", x=cx, y=cy))
        except Exception as e:
            print(f"    ⚠️ replay click 失败: {e}")
            return False
        return True
    if t == "back":
        try:
            execute_action(env, JSONAction(action_type="navigate_back"))
            return True
        except Exception as e:
            print(f"    ⚠️ replay back 失败: {e}")
            return False
    if t in ("test_method", "llm_action", "free_op", "force_back", "noop"):
        # 探索/测 method 类的 step 不参与 replay
        return True
    print(f"    ⚠️ 未知 chain step type: {t}")
    return False


def replay_chain_to_state(env: Any, app_name: str, adb_path: str,
                          console_port: int, chain: Chain,
                          target_h: str, compute_hash) -> bool:
    """重启 app + 走 chain, 还原到 target_h
    成功 (hash 匹配) 返回 True
    失败 (走完 chain 仍不匹配) 返回 False, 调用方决定是否重试
    """
    # 1. 还原初始 state: 优先用 restore_snapshot (快), 兜底用 launch_app
    from .env import launch_app, restore_snapshot
    if not restore_snapshot(env, app_name):
        # 没 snapshot 时, 兜底冷启动 (会装 + 配, 慢, 内含 open_app)
        print(f"    ⚠️ restore_snapshot 失败, 走 launch_app 兜底")
        if not launch_app(env, app_name, console_port, adb_path):
            print(f"    ⚠️ 重启 app 失败")
            return False
    # Both restore and prepare_environment can leave an external activity on
    # top. Explicitly launch a clean task in either case.
    if not _launch_app_after_restore(env, app_name):
        return False
    time.sleep(2.0)  # snapshot 还原 + 冷启动等稳

    # 2. 走 chain
    for i, step in enumerate(chain, 1):
        state = env.get_state(wait_to_stabilize=False)
        if is_out_of_app(app_name, adb_path, console_port):
            print("    ⚠️ replay 跳出目标 app, 停止重放")
            return False
        if not _replay_step(env, step, state):
            print(f"    ⚠️ chain 第 {i} 步失败: {step}")
            return False
        time.sleep(1.0)  # 等点击后 UI 反应

    # 3. 验证 hash
    time.sleep(0.5)
    final_state = env.get_state(wait_to_stabilize=True)
    if is_out_of_app(app_name, adb_path, console_port):
        print("    ⚠️ replay 结束时不在目标 app 内")
        return False
    final_h = compute_hash(final_state)
    if final_h != target_h:
        print(f"    ⚠️ chain 走完 hash 不匹配: 目标 {target_h[:8]} vs 实际 {final_h[:8]}")
        return False
    return True
