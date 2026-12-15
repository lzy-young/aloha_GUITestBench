"""run_dataset.py - 批量跑 APK 数据集，每个 app 2 小时

本质上就是循环替换 auto_explore_v1.py 的 --app 参数。

用法:
    python run_dataset.py                               # 自动运行可用 APK，空经验库基线
    python run_dataset.py broccoli newpipe catima
    python run_dataset.py --group defects                # 用分组
    python run_dataset.py --hours 3 broccoli             # 每个跑 3 小时
    python run_dataset.py --conda gui_test broccoli      # 指定 conda 环境
    python run_dataset.py --list                          # 看可用 app
    python run_dataset.py --dry-run                       # 预览默认队列，不启动测试
    python run_dataset.py broccoli newpipe catima         # 中断后重跑同一命令，自动续传
    python run_dataset.py --new_run broccoli newpipe      # 明确开启全新一轮
"""
import os
import subprocess
import sys
import time
import argparse
from apk_lifecycle import ARTIFACT_ENV, Lifecycle, add_arguments, stop_test_process
import json
import hashlib
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_BASELINE_OUTPUT = _HERE / "experiments-baseline-v1"


def _default_conda_env() -> str:
    """从当前环境推断 conda env 名（CONDA_DEFAULT_ENV / CONDA_PREFIX）"""
    return os.environ.get("CONDA_DEFAULT_ENV", "") or ""


def _find_conda() -> str:
    """定位 conda 可执行文件（conda run 用）

    优先级: CONDA_EXE 环境变量 > 已安装的 conda 目录 > PATH
    注意: 装了多个 conda 时要跟目标环境为同一个安装, 否则找不到环境名.
    """
    # 1. 当前 shell 已激活 conda 时, 直接用它的 conda
    if os.environ.get("CONDA_EXE") and Path(os.environ["CONDA_EXE"]).exists():
        return os.environ["CONDA_EXE"]

    # 2. 当前激活环境的所在根目录 (CONDA_PREFIX = D:\anaconda3\envs\aloha)
    prefix = os.environ.get("CONDA_PREFIX", "")
    if prefix:
        root = Path(prefix).parent.parent if "envs" in Path(prefix).parts else Path(prefix)
        exe = root / "Scripts" / "conda.exe"
        if exe.exists():
            return str(exe)

    # 3. 常见安装路径 (anaconda3 优先)
    candidates = [
        Path("D:/anaconda3/Scripts/conda.exe"),
        Path.home() / "anaconda3" / "Scripts" / "conda.exe",
        Path("C:/ProgramData/anaconda3/Scripts/conda.exe"),
        Path.home() / "miniconda3" / "Scripts" / "conda.exe",
        Path("C:/ProgramData/miniconda3/Scripts/conda.exe"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)

    # 4. 走 PATH
    return "conda"


def _build_cmd(conda_env: str, inner_cmd: list) -> list:
    """把内层命令包进 conda 环境

    用 conda run 而非 conda activate:
    conda activate 是 shell 命令, subprocess 里无法直接调用;
    conda run 能直接以目标环境的 python 执行命令, 且不需要 shell.
    """
    if not conda_env:
        return inner_cmd
    conda = _find_conda()
    return [conda, "run", "--no-capture-output", "-n", conda_env] + inner_cmd


def _save_status(path: Path, status: dict) -> None:
    """写入可供监管程序读取的状态，避免读到半写入的 JSON。"""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _load_status(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def _latest_matching_run(config: dict) -> Path | None:
    """重新执行相同命令时，查找最近一轮相同配置的检查点。"""
    root = _HERE / "batch_runs"
    if not root.is_dir():
        return None
    for path in sorted(root.glob("*/status.json"), reverse=True):
        try:
            status = _load_status(path)
        except (OSError, ValueError):
            continue
        if status.get("config") == config:
            return path.parent
    return None


def _lock_run(run_dir: Path):
    """防止两个批量进程同时恢复同一检查点并重复跑 app。"""
    lock = (run_dir / ".lock").open("a+b")
    try:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise RuntimeError(f"该批次已在运行: {run_dir}") from None
    return lock

# 数据集分组 (可选，用 --group 调用)
GROUPS = {
    "defects":     ["broccoli", "tasks", "amaze-3_4_3", "amaze-3_5_3",
                    "ankidroid-2_14", "ankidroid-2_15",
                    "opentracks-3_7_3", "opentracks-4_12-4"],
    "exploration": ["newpipe", "catima", "androbd", "owntracks", "vibeyou",
                    "faketraveler", "opentracks-03",
                    "ankidroid-2_8_2", "ankidroid-2_13_5"],
}


def _default_apps(apk_paths: dict[str, str]) -> list[str]:
    """按固定顺序运行 apks_source 中存在且已映射的 APK。"""
    source = (_HERE / "GUITestBench" / "apks_source").resolve()
    preferred = GROUPS["defects"] + GROUPS["exploration"]
    ordered = dict.fromkeys(preferred + sorted(apk_paths))
    return [name for name in ordered
            if name in apk_paths
            and (_HERE / apk_paths[name]).resolve().is_relative_to(source)
            and (_HERE / apk_paths[name]).is_file()]


def main():
    p = argparse.ArgumentParser(description="批量跑 APK 数据集")
    p.add_argument("apps", nargs="*", help="要跑的 app 列表；省略则自动运行 apks_source 中可用的已映射 app")
    p.add_argument("--group", choices=GROUPS.keys(), help="用预定义分组代替 apps")
    p.add_argument("--hours", type=float, default=2, help="每个 app 跑几小时 (默认 2)")
    p.add_argument("--list", action="store_true", help="列出可用 app")
    p.add_argument("--dry-run", action="store_true", help="只显示待测队列，不启动测试")
    p.add_argument("--output", default=str(_BASELINE_OUTPUT),
                   help="输出目录；默认使用独立的空经验库基线目录")
    p.add_argument("--console_port", type=int, default=5556)
    p.add_argument("--grpc_port", type=int, default=8558)
    p.add_argument("--adb_path", default="adb")
    p.add_argument("--max_actions", type=int, default=200)
    p.add_argument("--max_steps", type=int, default=None, help="Deprecated action budget alias for dual engine")
    p.add_argument("--engine", choices=("dual", "legacy"), default="dual")
    p.add_argument("--model_config", default=None)
    p.add_argument("--conda", default=None,
                   help="conda 环境名 (不指定则用当前激活的环境)")
    p.add_argument("--run_dir", default=None, help="指定已有检查点目录以续传")
    p.add_argument("--new_run", action="store_true", help="忽略旧检查点，重新测试全部 app")
    p.add_argument("--continue_on_error", action="store_true",
                   help="单个 app 失败后仍测试下一个；默认失败时停止")
    add_arguments(p)
    args, extra = p.parse_known_args()

    # conda 环境: 显式指定 > 当前激活的环境
    conda_env = args.conda or _default_conda_env()

    from GUITestBench.constant import APK2PATH

    # --list: 看当前 APK 映射与文件状态
    if args.list:
        print("已映射 app:")
        for name in sorted(APK2PATH):
            exists = (_HERE / APK2PATH[name]).is_file()
            print(f"  {name}: {'可用' if exists else '缺少 APK'}")
        return 0

    apps = GROUPS[args.group] if args.group else (args.apps or _default_apps(APK2PATH))
    if not apps:
        p.error("apks_source 中没有可用的已映射 APK")

    if args.hours <= 0:
        p.error("--hours 必须大于 0")

    invalid = [app for app in apps if app not in APK2PATH]
    missing = [app for app in apps if app in APK2PATH and not (_HERE / APK2PATH[app]).is_file()]
    if invalid or missing:
        if invalid:
            print(f"未知 app: {', '.join(invalid)}", file=sys.stderr)
        if missing:
            print(f"APK 文件不存在: {', '.join(missing)}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(f"待测队列 ({len(apps)} 个，每个最多 {args.hours} 小时):")
        for i, app in enumerate(apps, 1):
            print(f"  {i:02d}. {app} -> {APK2PATH[app]}")
        return 0

    config = {"apps": apps, "hours_per_app": args.hours,
              "output": str(Path(args.output).resolve()) if args.output else None,
              "console_port": args.console_port, "grpc_port": args.grpc_port,
              "adb_path": args.adb_path, "max_steps": args.max_steps,
              "conda_env": conda_env, "extra": extra, "engine": args.engine,
              "max_actions": args.max_actions, "model_config": args.model_config}
    if args.new_run and args.run_dir:
        p.error("--new_run 与 --run_dir 不能同时使用")
    run_dir = (Path(args.run_dir).resolve() if args.run_dir else
               None if args.new_run else _latest_matching_run(config))
    if run_dir is None:
        if Path(args.output).resolve() == _BASELINE_OUTPUT:
            existing_bank = _BASELINE_OUTPUT / "experience_db"
            existing_index = _BASELINE_OUTPUT / ".chroma"
            if (any(existing_bank.glob("state_*.json")) or existing_index.exists()):
                p.error("基线输出目录已有经验，但没有匹配的检查点；请先检查或指定新的 --output")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:8]
        run_dir = _HERE / "batch_runs" / f"{stamp}-{digest}"
        run_dir.mkdir(parents=True, exist_ok=False)
    elif not run_dir.is_dir():
        p.error(f"检查点目录不存在: {run_dir}")
    try:
        run_lock = _lock_run(run_dir)
    except RuntimeError as exc:
        p.error(str(exc))
    status_path = run_dir / "status.json"
    if status_path.exists():
        status = _load_status(status_path)
        if status.get("config") != config:
            p.error("检查点参数与本次命令不同；请使用原参数或 --new_run")
        print(f"从检查点继续: {status_path}")
    else:
        status = {"config": config, "apps": apps, "hours_per_app": args.hours,
                  "state": "running", "current_app": None, "completed": [],
                  "failed": [], "started_at": datetime.now().astimezone().isoformat(),
                  "run_dir": str(run_dir)}
    completed = {item["app"] for item in status["completed"]
                 if item.get("exit_code") == 0}
    status.update(state="running", current_app=None, current_log=None,
                  current_started_at=None, ended_at=None)
    _save_status(status_path, status)

    lifecycle = Lifecycle(args, run_dir, status, lambda: _save_status(status_path, status))
    try:
        if not lifecycle.prepare():
            return 1
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"模拟器准备失败: {exc}")
        status["state"] = "maintenance_failed"
        _save_status(status_path, status)
        return 1

    minutes = int(args.hours * 60)
    print(f"共 {len(apps)} 个 app，每个 {args.hours}h，预计 {args.hours * len(apps):.1f}h")
    print(f"状态: {status_path}")
    if conda_env:
        print(f"conda 环境: {conda_env}  ({_find_conda()})")
    else:
        print("conda 环境: 未指定 (用当前 python: %s)" % sys.executable)
    print()

    # 循环替换 --app，其他参数照传
    for i, app in enumerate(apps, 1):
        if app in completed:
            print(f"[{i}/{len(apps)}] 跳过已完成的 {app}")
            continue
        print(f"\n{'='*60}\n[{i}/{len(apps)}] 开始跑 {app}\n{'='*60}\n")

        inner = [
            "python" if conda_env else sys.executable, "auto_explore_v1.py",
            "--app", app,
            "--engine", args.engine,
            "--max_steps" if args.engine == "legacy" or args.max_steps is not None else "--max_actions",
            str(args.max_steps if args.max_steps is not None else args.max_actions),
            "--max_runtime_minutes", str(minutes),
            "--console_port", str(args.console_port),
            "--grpc_port", str(args.grpc_port),
            "--adb_path", args.adb_path,
        ]
        if args.output:
            inner += ["--output", args.output]
        if args.model_config and args.engine == "dual":
            inner += ["--config", args.model_config]
        inner += extra   # 其他 auto_explore_v1 参数原样透传

        cmd = _build_cmd(conda_env, inner)

        maintenance = lifecycle.begin(app)
        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env[ARTIFACT_ENV] = maintenance["artifacts"]
        t0 = time.time()
        log_path = run_dir / f"{i:02d}_{app}.log"
        lifecycle.register(maintenance, log_path)
        status.update(current_app=app, current_index=i,
                      current_started_at=datetime.now().astimezone().isoformat(),
                      current_log=str(log_path))
        _save_status(status_path, status)
        try:
            with log_path.open("w", encoding="utf-8", buffering=1) as log:
                proc = subprocess.Popen(cmd, cwd=str(_HERE), env=child_env, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True,
                                        encoding="utf-8", errors="replace", bufsize=1)
                try:
                    for line in proc.stdout:
                        print(line, end="", flush=True)
                        log.write(line)
                    exit_code = proc.wait()
                except KeyboardInterrupt:
                    stop_test_process(proc)
                    raise
        except KeyboardInterrupt:
            status.update(state="interrupted", current_app=app,
                          ended_at=datetime.now().astimezone().isoformat())
            _save_status(status_path, status)
            lifecycle.finish(maintenance)
            print(f"\n[{app}] 已中断，状态: {status_path}")
            return 130
        except OSError as exc:
            exit_code = -1
            with log_path.open("a", encoding="utf-8") as log:
                log.write(f"启动失败: {exc}\n")

        # 子进程可能在未完成探索时也返回 0；只有本轮产出的结果才算完成。
        output_root = Path(args.output) if args.output else _HERE / ("experiments-dual-agent" if args.engine == "dual" else "experiments-explore-v1")
        if not output_root.is_absolute():
            output_root = _HERE / output_root
        result_path = output_root / f"{app}_v1_result.json"
        if exit_code == 0 and (not result_path.is_file() or result_path.stat().st_mtime < t0):
            exit_code = -2
            with log_path.open("a", encoding="utf-8") as log:
                log.write(f"未发现本轮生成的结果文件: {result_path}\n")

        elapsed = round((time.time() - t0) / 3600, 3)
        result = {"app": app, "exit_code": exit_code, "hours": elapsed,
                  "log": str(log_path), "ended_at": datetime.now().astimezone().isoformat()}
        if exit_code == 0:
            status["completed"].append(result)
            status["failed"] = [item for item in status["failed"] if item["app"] != app]
            completed.add(app)
            print(f"\n[{app}] 完成，耗时 {elapsed:.2f}h")
        else:
            status["failed"].append(result)
            print(f"\n[{app}] 失败 (退出码 {exit_code})，日志: {log_path}")
        status.update(current_app=None, current_log=None, current_started_at=None)
        _save_status(status_path, status)
        if not lifecycle.finish(maintenance):
            return 1
        if exit_code != 0 and not args.continue_on_error:
            status.update(state="failed", ended_at=datetime.now().astimezone().isoformat())
            _save_status(status_path, status)
            return 1

    status.update(state="completed" if not status["failed"] else "completed_with_errors",
                  ended_at=datetime.now().astimezone().isoformat())
    _save_status(status_path, status)
    return 0 if not status["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
