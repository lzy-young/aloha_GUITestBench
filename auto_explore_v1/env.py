"""env.py - 环境层 (用 GUITestBench 的 AppEnvironmentManager)

封装 emulator 连接 + app 准备 (install / permission / db / snapshot) + app 启动.
让 AutoExplorerV1 只关心 BFS 逻辑.

提供:
- connect_emulator(console_port, grpc_port, adb_path) -> env
- launch_app(env, app_name, ...) -> bool    # 包装 prepare_environment
- restore_snapshot(env, app_name) -> bool   # 秒级还原 (替代冷启动)
- close_env(env) -> None

设计:
- 用 GUITestBench.app_environment.AppEnvironmentManager (继承 MobileBaseEnv)
- 启动走 prepare_environment (5 步: install / open / permission / db / snapshot)
- 二次启动走 restore_snapshot (秒级, 不用 reinstall)
"""
import json
import time
from pathlib import Path
from typing import Any, Optional


def connect_emulator(
    console_port: int = 5556,
    grpc_port: int = 8557,
    adb_path: str = "adb",
) -> Optional[Any]:
    """连接 emulator, 返回 AppEnvironmentManager 实例

    失败返回 None (含错误打印)
    """
    print(f"连接 emulator (console={console_port}, grpc={grpc_port})...")
    try:
        from GUITestBench.app_environment import AppEnvironmentManager
        env = AppEnvironmentManager(
            console_port=console_port,
            grpc_port=grpc_port,
            adb_path=adb_path,
        )
        print("连接成功!\n")
        return env
    except Exception as e:
        print(f"连接失败: {e}")
        return None


def launch_app(
    env: Any,
    app_name: str,
    console_port: int = 5556,
    adb_path: str = "adb",
    wait_seconds: float = 3.0,
    force_reinstall: bool = False,
) -> bool:
    """用 AppEnvironmentManager.prepare_environment 准备 app

    5 步: install / open / permission / db / snapshot
    后续启动: restore_snapshot 即可

    会自动从 GUITestBench/database/data.json 加载 app 对应的初始数据,
    传给 prepare_environment, 否则需要数据库的 app (如 broccoli) 不会写入数据.
    """
    try:
        db_data = _load_db_data(app_name)
        if not env.prepare_environment(
            app_name, db_data=db_data, force_reinstall=force_reinstall
        ):
            print(f"prepare_environment 失败: {app_name}")
            return False
        time.sleep(wait_seconds)
        return True
    except Exception as e:
        print(f"启动 app 失败: {e}")
        return False


def _load_db_data(app_name: str) -> Any:
    """从 GUITestBench/database/data.json 读取 app 对应的初始数据库数据.

    返回 None 时表示无数据 (或不要求 db 的 app), prepare_environment 会自动跳过 db 步.
    """
    db_path = Path(__file__).parent.parent / "GUITestBench" / "database" / "data.json"
    if not db_path.exists():
        return None
    try:
        with open(db_path, encoding="utf-8") as f:
            all_data = json.load(f)
        return all_data.get(app_name)
    except Exception as e:
        print(f"⚠️ 读取 db 数据失败 ({db_path}): {e}")
        return None


def restore_snapshot(env: Any, app_name: str) -> bool:
    """从 snapshot 还原 (替代冷启动, 更快)"""
    try:
        if hasattr(env, "restore_snapshot"):
            return env.restore_snapshot(app_name)
        from android_world.utils import app_snapshot
        controller = (
            getattr(env, "env", None)
            or getattr(env, "controller", None)
            or env
        )
        app_snapshot.restore_snapshot(app_name, controller)
        return True
    except Exception as e:
        print(f"restore_snapshot 失败: {e}")
        return False


def close_env(env: Any) -> None:
    """关闭 env (容错)"""
    try:
        env.close()
    except Exception:
        pass
