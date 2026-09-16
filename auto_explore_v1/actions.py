"""actions.py - 执行 adb action (多 controller 兜底 + 批量执行)

优先用 GUITestBench MobileBaseEnv.execute_ui_actions (批量 + 自动 filter),
否则兜底用 android_world.env.actuation.execute_adb_action (单次).
"""
from typing import Any, List, Union

try:
    from android_world.env.actuation import execute_adb_action
except ImportError:
    execute_adb_action = None


def _pick_controller(env: Any) -> Any:
    """controller 三层兜底: env.env > env.controller > env"""
    return (
        getattr(env, "env", None)
        or getattr(env, "controller", None)
        or env
    )


def _pick_screen_size(env: Any):
    """screen_size 两层兜底"""
    try:
        return env.get_params().logical_screen_size
    except Exception:
        return getattr(env, "logical_screen_size", None)


def execute_action(env: Any, action) -> None:
    """执行单个 action, 兼容 AppEnvironmentManager / 直接 controller"""
    if execute_adb_action is None:
        print("  ⚠️ execute_adb_action 不可用, 跳过 action")
        return
    controller = _pick_controller(env)
    screen_size = _pick_screen_size(env)
    execute_adb_action(
        action=action,
        screen_elements=[],
        screen_size=screen_size,
        env=controller,
    )


def execute_actions_batch(env: Any, actions: List) -> bool:
    """批量执行 actions (走 GUITestBench.execute_ui_actions)

    比逐个 execute_action 快: 一次 get_state, 复用 filtered_elements.
    内部每次 action 后 sleep 1s 等 UI 稳定.

    返回: True 全成功, False 任一失败
    """
    if not actions:
        return True

    # 优先走 GUITestBench.execute_ui_actions (它会自动 filter ui_elements)
    if hasattr(env, "execute_ui_actions"):
        # 转 dict 列表
        action_dicts = []
        for a in actions:
            if hasattr(a, "__dict__") and not isinstance(a, dict):
                # JSONAction 对象
                action_dicts.append({
                    "action_type": a.action_type,
                    "x": getattr(a, "x", None),
                    "y": getattr(a, "y", None),
                    "text": getattr(a, "text", None),
                    "direction": getattr(a, "direction", None),
                })
            elif isinstance(a, dict):
                action_dicts.append(a)
            else:
                action_dicts.append(dict(a) if hasattr(a, "__dict__") else {"action_type": str(a)})
        try:
            return env.execute_ui_actions(action_dicts)
        except Exception as e:
            print(f"  ⚠️ execute_ui_actions 失败, 退回逐个: {e}")

    # 兜底: 逐个 execute_action
    for a in actions:
        try:
            execute_action(env, a)
        except Exception as e:
            print(f"  ⚠️ execute_action 失败: {e}")
            return False
    return True
