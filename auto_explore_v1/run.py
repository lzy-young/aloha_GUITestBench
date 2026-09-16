"""run.py - main() CLI 入口

只处理参数解析 + 调用 env / explorer, 不写业务逻辑.

新设计 (BFS 推进唯一来源 = 测 method 跳出):
    human/llm 共用主循环, 区别在 _test_method 内部
    没有 transfer 步, 没有 navigate_back 兜底
"""
import sys
import time
import argparse

from .core import AutoExplorerV1
from .env import connect_emulator, launch_app, close_env


def _build_planner(app_name: str):
    """mode=llm 时构造 LLM planner + TaskGenerator"""
    from .planner import AlohaExplorerPlanner
    from .task_generator import BfsTaskGenerator
    planner = AlohaExplorerPlanner(app_name=app_name)
    planner.task_generator = BfsTaskGenerator(app_name=app_name)
    return planner


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 1 BFS 探索器 (test fixture 模式)")
    parser.add_argument("--app", default="broccoli", help="App 名称")
    parser.add_argument("--max_steps", type=int, default=50, help="最大出队次数")
    parser.add_argument("--mode", default="llm", help="LLM 模式 (真人模式已移除)")
    parser.add_argument("--console_port", type=int, default=5556)
    parser.add_argument("--grpc_port", type=int, default=8557)
    parser.add_argument("--adb_path", default="adb")
    parser.add_argument("--output", default=None)
    parser.add_argument("--llm_global_action_cap", type=int, default=0,
                        help="LLM 模式: 全局 step 次数上限, 0=不限 (默认 0)")
    parser.add_argument("--llm_sub_step_cap", type=int, default=10,
                        help="LLM 模式: 测一个 method 时 LLM 子循环最大步数 (默认 20)")
    parser.add_argument("--max_revisit", type=int, default=5,
                        help="卡死阈值: 最近 N 步 hash 全相同则跳过当前 state")
    parser.add_argument("--max_runtime_minutes", type=int, default=0,
                        help="运行时间上限 (分钟), 0=不限 (默认 0)")
    parser.add_argument("--force_reinstall", action="store_true",
                        help="强制重新安装 + 重走 full setup (写库 + 重建 snapshot). "
                             "当旧 snapshot 数据不对 (如 broccoli 数据库为空) 时用一次即可.")
    args = parser.parse_args()

    env = connect_emulator(args.console_port, args.grpc_port, args.adb_path)
    if env is None:
        return 1

    if not launch_app(env, args.app, args.console_port, args.adb_path,
                      force_reinstall=args.force_reinstall):
        return 1

    # launch_app 走完时焦点不一定在 app (snapshot 只恢复数据, 不启动 app)
    # 显式 open_app + 等冷启, 保证 explore() 第一行 get_state 拿到 app 内部
    try:
        env.open_app(args.app)
        print(f"🚀 显式 open_app({args.app}) 完成, 等冷启 5s")
    except Exception as e:
        print(f"⚠️ open_app 失败: {e}, 继续")
    time.sleep(5)

    # 构造 planner (LLM 模式)
    planner = None
    try:
        planner = _build_planner(args.app)
    except Exception as e:
        print(f"⚠️ planner 构造失败: {e}")
        return 1

    explorer = AutoExplorerV1(env, app_name=args.app, output_dir=args.output, mode=args.mode,
                              planner=planner,
                              llm_global_action_cap=args.llm_global_action_cap,
                              llm_sub_step_cap=args.llm_sub_step_cap,
                              adb_path=args.adb_path, console_port=args.console_port,
                              task_generator=getattr(planner, 'task_generator', None) if planner else None,
                              max_runtime_minutes=args.max_runtime_minutes)
    explorer.explore(max_steps=args.max_steps, max_revisit=args.max_revisit)

    close_env(env)
    return 0


if __name__ == "__main__":
    sys.exit(main())
