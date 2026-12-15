"""Build a reproducible, resumable experience bank from GUITestBench/test_apps.

Preview: python pretrain_experience.py --dry-run
Run:     python pretrain_experience.py --run --seed 42 --count 10 --hours 2 \
             --grpc_port 8558

The first real run freezes its APK selection in manifest.json. Repeating the
same command resumes at the first unfinished APK. Each APK receives a fresh
copy of the last successful experience bank, so failed attempts cannot pollute
the next attempt or the final bank.
"""

import argparse
from apk_lifecycle import ARTIFACT_ENV, Lifecycle, add_arguments, stop_test_process
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from run_dataset import _build_cmd, _default_conda_env, _lock_run, _save_status

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "GUITestBench" / "test_apps"
MANIFEST_ENV = "GUITESTBENCH_EXTRA_APPS_MANIFEST"


def find_aapt(explicit: str | None) -> Path:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    for variable in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(variable):
            candidates.extend(sorted((Path(os.environ[variable]) / "build-tools").glob("*/aapt.exe"), reverse=True))
    candidates.extend(sorted(Path("D:/ProgramData/Sdk/build-tools").glob("*/aapt.exe"), reverse=True))
    found = shutil.which("aapt")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError("找不到 aapt.exe；请用 --aapt 指定 Android SDK build-tools 中的 aapt.exe")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_apk(aapt: Path, path: Path) -> dict:
    result = subprocess.run([str(aapt), "dump", "badging", str(path)],
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=45)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip()[:300])

    def field(pattern: str) -> str | None:
        match = re.search(pattern, result.stdout, re.MULTILINE)
        return match.group(1) if match else None

    package = field(r"^package: name='([^']+)'")
    activity = field(r"^launchable-activity: name='([^']+)'")
    sdk = field(r"^sdkVersion:'(\d+)'")
    native = field(r"^native-code: (.+)$")
    if not package or not activity:
        raise ValueError("缺少 package 或 launchable-activity")
    return {"apk_path": str(path.resolve()), "package": package,
            "activity": f"{package}/{activity}",
            "min_sdk": int(sdk) if sdk else 1,
            "native_abis": re.findall(r"'([^']+)'", native or "")}


def discover(aapt: Path, device_api: int, device_abi: str | None) -> tuple[list[dict], list[tuple[str, str]]]:
    from GUITestBench.constant import APP2PACKAGE
    target_packages = set(APP2PACKAGE.values())
    eligible, excluded = [], []
    seen = set()
    files = sorted(SOURCE.glob("*.apk"), key=lambda path: (int(path.stem) if path.stem.isdigit() else 10**9, path.name))
    if not files:
        raise ValueError(f"没有找到 APK: {SOURCE}")
    for path in files:
        try:
            item = inspect_apk(aapt, path)
            package = item["package"]
            if package in target_packages:
                raise ValueError("包名与目标测试集重复")
            if package in seen:
                raise ValueError("与 test_apps 中另一 APK 包名重复")
            if item["min_sdk"] > device_api:
                raise ValueError(f"需要 API {item['min_sdk']}，当前筛选设置为 API {device_api}")
            if device_abi and item["native_abis"] and device_abi not in item["native_abis"]:
                raise ValueError(f"不支持设备 ABI {device_abi}")
            seen.add(package)
            item["name"] = f"pretrain-{path.stem}"
            item["file"] = path.name
            eligible.append(item)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            excluded.append((path.name, str(exc)))
    return eligible, excluded


def load_or_create_manifest(run_dir: Path, selected: list[dict], config: dict) -> dict:
    path = run_dir / "manifest.json"
    if path.exists():
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("config") != config:
            raise ValueError("已有预训练批次的参数不同；请指定新的 --run_dir")
        for item in manifest["apps"]:
            apk = Path(item["apk_path"])
            if not apk.is_file() or sha256(apk) != item["sha256"]:
                raise ValueError(f"已选 APK 消失或内容改变: {apk}")
        return manifest
    manifest = {"config": config, "apps": [{**item, "sha256": sha256(Path(item["apk_path"]))}
                                             for item in selected]}
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def count_experiences(output: Path) -> int:
    total = 0
    for path in (output / "experience_db").glob("state_*.json"):
        try:
            total += len(json.loads(path.read_text(encoding="utf-8")).get("experiences", []))
        except (OSError, ValueError):
            continue
    return total


def run_app(app: dict, output: Path, log_path: Path, manifest_path: Path,
            args: argparse.Namespace, conda_env: str) -> tuple[int, str]:
    inner = ["python" if conda_env else sys.executable, "-u", "auto_explore_v1.py",
             "--engine", args.engine, "--app", app["name"],
             "--max_steps" if args.engine == "legacy" or args.max_steps is not None else "--max_actions",
             str(args.max_steps if args.max_steps is not None else args.max_actions),
             "--max_runtime_minutes", str(round(args.hours * 60)),
             "--console_port", str(args.console_port), "--grpc_port", str(args.grpc_port),
             "--adb_path", args.adb_path, "--output", str(output)]
    if args.model_config and args.engine == "dual":
        inner += ["--config", args.model_config]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env[MANIFEST_ENV] = str(manifest_path)
    env[ARTIFACT_ENV] = args.current_artifacts
    cmd = _build_cmd(conda_env, inner)
    try:
        with log_path.open("w", encoding="utf-8", buffering=1) as log:
            process = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                       errors="replace", bufsize=1)
            try:
                for line in process.stdout:
                    print(line, end="", flush=True)
                    log.write(line)
                code = process.wait()
            except KeyboardInterrupt:
                stop_test_process(process)
                raise
    except OSError as exc:
        return 1, f"无法启动探索进程: {exc}"
    if code:
        return code, f"探索进程退出码 {code}"
    result_path = output / f"{app['name']}_v1_result.json"
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return 1, f"结果文件不存在或无效: {exc}"
    methods = int(result.get("total_methods_tested", 0))
    if methods < args.min_methods:
        return 1, f"有效测试任务只有 {methods} 个，少于 --min_methods {args.min_methods}"
    return 0, "ok"


def main() -> int:
    parser = argparse.ArgumentParser(description="从 test_apps 选 10 个 APK 积累预训练经验")
    parser.add_argument("--run", action="store_true", help="真正开始测试；默认只预览选择")
    parser.add_argument("--dry-run", action="store_true", help="只预览选择；这是默认行为")
    parser.add_argument("--seed", type=int, default=42, help="随机种子；相同种子选择相同 APK")
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--hours", type=float, default=2)
    parser.add_argument("--run_dir", default=None, help="预训练批次目录；用于续跑")
    parser.add_argument("--aapt", default=None)
    parser.add_argument("--device_api", type=int, default=33)
    parser.add_argument("--device_abi", default=None, help="如 x86_64 或 arm64-v8a")
    parser.add_argument("--console_port", type=int, default=5556)
    parser.add_argument("--grpc_port", type=int, default=8558)
    parser.add_argument("--adb_path", default="adb")
    parser.add_argument("--max_actions", type=int, default=200)
    parser.add_argument("--max_steps", type=int, default=None, help="Deprecated action budget alias")
    parser.add_argument("--engine", choices=("dual", "legacy"), default="dual")
    parser.add_argument("--model_config", default=None)
    parser.add_argument("--min_methods", type=int, default=1,
                        help="少于此数的 app 视为失败，以免空跑被算作预训练完成")
    parser.add_argument("--conda", default=None)
    add_arguments(parser)
    args = parser.parse_args()
    if args.run and args.dry_run:
        parser.error("--run 与 --dry-run 不能同时使用")
    if args.count < 1 or round(args.hours * 60) < 1 or (args.max_steps if args.max_steps is not None else args.max_actions) < 1 or args.min_methods < 0:
        parser.error("count、max_steps 必须为正数；hours 至少为 1 分钟，min_methods 不能为负")
    try:
        aapt = find_aapt(args.aapt)
        eligible, excluded = discover(aapt, args.device_api, args.device_abi)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if len(eligible) < args.count:
        parser.error(f"只有 {len(eligible)} 个合格 APK，少于要求的 {args.count} 个")
    selected = random.Random(args.seed).sample(eligible, args.count)
    selected.sort(key=lambda item: (0, int(Path(item["file"]).stem))
                  if Path(item["file"]).stem.isdigit() else (1, item["file"]))
    print(f"候选 {len(eligible)} 个，排除 {len(excluded)} 个；随机种子 {args.seed}，选中 {args.count} 个:")
    for i, app in enumerate(selected, 1):
        print(f"  {i:02d}. {app['file']}  {app['package']}  {app['activity']}")
    for name, reason in excluded:
        print(f"  排除 {name}: {reason}")
    if not args.run:
        print("仅预览。确认后加 --run 启动预训练。")
        return 0

    conda_env = args.conda or _default_conda_env()
    config = {"seed": args.seed, "count": args.count, "hours": args.hours,
              "device_api": args.device_api, "device_abi": args.device_abi,
              "console_port": args.console_port, "grpc_port": args.grpc_port,
              "adb_path": args.adb_path, "max_steps": args.max_steps, "max_actions": args.max_actions,
              "engine": args.engine, "model_config": args.model_config,
              "min_methods": args.min_methods, "conda": conda_env}
    run_dir = Path(args.run_dir).resolve() if args.run_dir else ROOT / "pretrain_runs" / f"seed-{args.seed}-n{args.count}"
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        run_lock = _lock_run(run_dir)
        manifest = load_or_create_manifest(run_dir, selected, config)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    manifest_path = run_dir / "manifest.json"
    status_path = run_dir / "status.json"
    if status_path.exists():
        status = json.loads(status_path.read_text(encoding="utf-8"))
    else:
        status = {"state": "running", "started_at": datetime.now().astimezone().isoformat(),
                  "completed": [], "attempts": [], "current_app": None}
    done = {item["app"] for item in status["completed"]}
    status["state"] = "running"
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

    for index, app in enumerate(manifest["apps"], 1):
        name = app["name"]
        if name in done:
            print(f"[{index}/{args.count}] 跳过已完成的 {name}")
            continue
        app_dir = run_dir / "stages" / f"{index:02d}_{name}"
        app_dir.mkdir(parents=True, exist_ok=True)
        attempt = len(list(app_dir.glob("attempt_*"))) + 1
        output = app_dir / f"attempt_{attempt:03d}"
        output.mkdir()
        previous = Path(status["completed"][-1]["output"]) if status["completed"] else None
        before = count_experiences(previous) if previous else 0
        if previous:
            for subdir in ("experience_db", ".chroma"):
                source = previous / subdir
                if source.is_dir():
                    shutil.copytree(source, output / subdir)
        log_path = output / "run.log"
        status.update(current_app=name, current_output=str(output), current_log=str(log_path),
                      current_started_at=datetime.now().astimezone().isoformat())
        _save_status(status_path, status)
        print(f"\n[{index}/{args.count}] 开始 {name}，经验基线 {before} 条，输出 {output}")
        maintenance = lifecycle.begin(name)
        lifecycle.register(maintenance, log_path)
        args.current_artifacts = maintenance["artifacts"]
        started = time.time()
        try:
            code, reason = run_app(app, output, log_path, manifest_path, args, conda_env)
        except KeyboardInterrupt:
            status["state"] = "interrupted"
            _save_status(status_path, status)
            lifecycle.finish(maintenance)
            print(f"已中断；重跑同一命令将从 {name} 重新开始。")
            return 130
        after = count_experiences(output)
        record = {"app": name, "apk": app["file"], "output": str(output),
                  "log": str(log_path), "exit_code": code, "reason": reason,
                  "hours": round((time.time() - started) / 3600, 3),
                  "experiences_before": before, "experiences_after": after,
                  "ended_at": datetime.now().astimezone().isoformat()}
        status["attempts"].append(record)
        status.update(current_app=None, current_output=None, current_log=None)
        if code:
            status["state"] = "failed"
            _save_status(status_path, status)
            lifecycle.finish(maintenance)
            print(f"{name} 失败：{reason}。检查 {log_path}，然后重跑同一命令。")
            return 1
        status["completed"].append(record)
        done.add(name)
        _save_status(status_path, status)
        if not lifecycle.finish(maintenance):
            return 1
        print(f"{name} 完成；经验 {before} → {after} 条")
        if after <= before:
            print(f"⚠️ {name} 未增加经验条数，请检查经验提取日志")

    status.update(state="completed", current_app=None,
                  final_experience_dir=status["completed"][-1]["output"],
                  ended_at=datetime.now().astimezone().isoformat())
    _save_status(status_path, status)
    final_output = Path(status["final_experience_dir"])
    print(f"全部完成。经验文件: {final_output / 'experience_db'}")
    print(f"向量索引: {final_output / '.chroma'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
