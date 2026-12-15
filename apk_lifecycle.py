"""Shared, checkpointed APK artifact cleanup and Android AVD lifecycle."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ARTIFACT_ENV = "GUITESTBENCH_ARTIFACT_DIR"
MARKER = "[截图已清理]"


def register_trace(path):
    """Register textual outputs for image scrubbing after the child has exited."""
    root = os.environ.get(ARTIFACT_ENV)
    if root:
        with (Path(root) / "trace_files.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(str(Path(path).resolve())) + "\n")


def add_arguments(parser):
    parser.add_argument("--emulator_path", default=None)
    parser.add_argument("--avd", default=None)
    parser.add_argument("--boot_timeout_seconds", type=int, default=300)
    parser.add_argument("--keep_screenshots", action="store_true")
    parser.add_argument("--no_restart_emulator", action="store_true")


def stop_test_process(process):
    """Terminate only this test's process tree before touching its artifacts."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, timeout=30)
    else:
        process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def memory_commit():
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    class Performance(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD)] + [(name, ctypes.c_size_t) for name in (
            "CommitTotal", "CommitLimit", "CommitPeak", "PhysicalTotal", "PhysicalAvailable",
            "SystemCache", "KernelTotal", "KernelPaged", "KernelNonpaged", "PageSize")] + [
            (name, wintypes.DWORD) for name in ("HandleCount", "ProcessCount", "ThreadCount")]
    info = Performance()
    info.cb = ctypes.sizeof(info)
    if ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(info), info.cb):
        return {"committed_bytes": info.CommitTotal * info.PageSize,
                "commit_limit_bytes": info.CommitLimit * info.PageSize}
    return None


def strip_images(value):
    if isinstance(value, dict):
        return {k: (MARKER if k in {"screenshot_b64", "screenshot_base64", "image_base64"}
                    and isinstance(v, str) else strip_images(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [strip_images(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=]+", MARKER, value)
    return value


def cleanup(root):
    """Only isolated, registered per-attempt artifacts; never follow symlinks."""
    root = Path(root).resolve()
    result = {"state": "done", "deleted": 0, "bytes_freed": 0, "errors": []}
    paths = list(root.rglob("*"))
    registry = root / "trace_files.jsonl"
    if registry.exists():
        try:
            paths += [Path(json.loads(line)) for line in registry.read_text(encoding="utf-8").splitlines()]
        except (OSError, ValueError) as exc:
            result["errors"].append({"path": str(registry), "error": str(exc)})
    registered = {p.resolve() for p in paths if p.suffix.lower() in {".json", ".log", ".txt"}}
    for path in paths:
        if path.is_symlink() or (not path.resolve().is_relative_to(root) and path.resolve() not in registered):
            continue
        if not path.is_file():
            continue
        try:
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                size = path.stat().st_size
                path.unlink()
                result["deleted"] += 1
                result["bytes_freed"] += size
            elif path.suffix.lower() in {".json", ".log", ".txt"}:
                old = path.read_text(encoding="utf-8")
                new = (json.dumps(strip_images(json.loads(old)), ensure_ascii=False, indent=2)
                       if path.suffix.lower() == ".json" else strip_images(old))
                if (json.loads(old) != json.loads(new) if path.suffix.lower() == ".json" else old != new):
                    temporary = path.with_suffix(path.suffix + ".cleaning")
                    temporary.write_text(new, encoding="utf-8")
                    temporary.replace(path)
                    result["bytes_freed"] += max(0, len(old.encode("utf-8")) - len(new.encode("utf-8")))
        except (OSError, ValueError) as exc:
            result["errors"].append({"path": str(path), "error": str(exc)})
    if result["errors"]:
        result["state"] = "failed"
    return result


class Emulator:
    def __init__(self, args, log_dir):
        self.args = args
        self.serial = f"emulator-{args.console_port}"
        self.log_dir = Path(log_dir)
        self.avd = args.avd
        self.executable = args.emulator_path

    def adb(self, *arguments, timeout=10):
        return subprocess.run([self.args.adb_path, "-s", self.serial, *arguments],
                              capture_output=True, text=True, timeout=timeout)

    def prepare(self, saved=None):
        if self.args.boot_timeout_seconds <= 0:
            raise RuntimeError("boot_timeout_seconds 必须为正数")
        if self.args.no_restart_emulator:
            return
        if not 5554 <= self.args.console_port <= 5682 or self.args.console_port % 2:
            raise RuntimeError("console_port 必须是 5554–5682 范围内的偶数")
        if not self.avd:
            self.avd = (saved or {}).get("avd")
        if not self.avd:
            response = self.adb("emu", "avd", "name")
            lines = [s.strip() for s in response.stdout.splitlines() if s.strip() and s.strip() != "OK"]
            if response.returncode or len(lines) != 1:
                raise RuntimeError("无法查询目标 AVD；请指定 --avd")
            self.avd = lines[0]
        candidates = [self.executable] if self.executable else []
        for variable in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
            if os.environ.get(variable):
                candidates.append(str(Path(os.environ[variable]) / "emulator" / "emulator.exe"))
        candidates += [shutil.which("emulator"), "D:/ProgramData/Sdk/emulator/emulator.exe"]
        self.executable = next((str(Path(p).resolve()) for p in candidates if p and Path(p).is_file()), None)
        if not self.executable:
            raise RuntimeError("找不到 emulator；请指定 --emulator_path")
        available = subprocess.run([self.executable, "-list-avds"], capture_output=True,
                                   text=True, timeout=15)
        if available.returncode or self.avd not in available.stdout.splitlines():
            raise RuntimeError(f"AVD 不存在: {self.avd}")
        state = self.adb("get-state")
        if state.returncode == 0:
            actual = self.adb("emu", "avd", "name").stdout.splitlines()
            if self.avd not in actual:
                raise RuntimeError("目标端口上的 AVD 与配置不一致，拒绝关闭")

    def ports_free(self):
        for port in (self.args.console_port, self.args.console_port + 1, self.args.grpc_port):
            with socket.socket() as probe:
                try:
                    probe.bind(("127.0.0.1", port))
                except OSError:
                    return False
        return True

    def wait_ready(self):
        deadline = time.monotonic() + self.args.boot_timeout_seconds
        last_error = "设备未完成启动"
        while time.monotonic() < deadline:
            try:
                if (self.adb("get-state").stdout.strip() == "device"
                        and self.adb("shell", "getprop", "sys.boot_completed").stdout.strip() == "1"
                        and "package:" in self.adb("shell", "pm", "path", "android").stdout):
                    # Probe the same environment adapter in a bounded subprocess.
                    command = [sys.executable, "-c",
                               "from auto_explore_v1.env import connect_emulator, close_env; "
                               f"e=connect_emulator({self.args.console_port}, {self.args.grpc_port}, {self.args.adb_path!r}); "
                               "assert e is not None; e.get_state(); close_env(e)"]
                    from run_dataset import _build_cmd, _default_conda_env
                    conda = self.args.conda or _default_conda_env()
                    if conda:
                        command[0] = "python"
                    command = _build_cmd(conda, command)
                    probe_env = os.environ.copy()
                    probe_env["PYTHONUTF8"] = "1"
                    probe = subprocess.run(command, capture_output=True, text=True,
                                           encoding="utf-8", errors="replace", env=probe_env,
                                           timeout=max(1, min(120, deadline - time.monotonic())))
                    if probe.returncode == 0:
                        return
                    last_error = (probe.stdout + probe.stderr)[-1500:]
                    if "No module named" in last_error:
                        raise RuntimeError(f"测试环境缺少依赖: {last_error}")
            except (OSError, subprocess.TimeoutExpired):
                pass
            time.sleep(1)
        raise RuntimeError(f"模拟器启动/环境连接超时: {last_error}")

    def restart(self):
        if self.args.no_restart_emulator:
            return {"state": "skipped"}
        before = memory_commit()
        state = self.adb("get-state")
        if state.returncode == 0:
            actual = self.adb("emu", "avd", "name")
            if self.avd not in actual.stdout.splitlines():
                raise RuntimeError("目标 AVD 不一致，拒绝关闭")
            self.adb("emu", "kill")
        deadline = time.monotonic() + 60
        while not self.ports_free():
            if time.monotonic() >= deadline:
                raise RuntimeError("模拟器退出或端口释放超时")
            time.sleep(1)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with (self.log_dir / "emulator.log").open("a", encoding="utf-8") as log:
            subprocess.Popen([self.executable, "-avd", self.avd,
                              "-port", str(self.args.console_port), "-grpc", str(self.args.grpc_port),
                              "-no-snapshot-load", "-no-snapshot-save"], stdout=log, stderr=log,
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.wait_ready()
        return {"state": "done", "avd": self.avd,
                "memory_before": before, "memory_after": memory_commit()}


class Lifecycle:
    def __init__(self, args, run_dir, status, save):
        self.args, self.run_dir, self.status, self.save = args, Path(run_dir), status, save
        self.emulator = Emulator(args, run_dir)

    def prepare(self):
        self.emulator.prepare(self.status.get("emulator"))
        self.status["emulator"] = {"avd": self.emulator.avd}
        self.save()
        for item in self.status.setdefault("maintenance", []):
            if item.get("restart", {}).get("state") not in {"done", "skipped"}:
                if not self.finish(item):
                    return False
            elif item.get("cleanup", {}).get("state") == "failed":
                item["cleanup"] = cleanup(item["artifacts"])
                self.save()
        if not self.args.no_restart_emulator:
            try:
                self.emulator.wait_ready()
            except RuntimeError as exc:
                if "缺少依赖" in str(exc):
                    raise
                self.emulator.restart()
        return True

    def begin(self, app):
        import uuid
        root = self.run_dir / "artifacts" / uuid.uuid4().hex
        root.mkdir(parents=True)
        item = {"app": app, "artifacts": str(root.resolve()),
                "cleanup": {"state": "pending"}, "restart": {"state": "pending"}}
        self.status.setdefault("maintenance", []).append(item)
        self.save()
        return item

    def register(self, item, path):
        with (Path(item["artifacts"]) / "trace_files.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(str(Path(path).resolve())) + "\n")

    def finish(self, item):
        try:
            item["cleanup"] = ({"state": "skipped"} if self.args.keep_screenshots
                               else cleanup(item["artifacts"]))
        except OSError as exc:
            item["cleanup"] = {"state": "failed", "errors": [str(exc)]}
        print(f"APK 收尾 {item['app']}: 截图清理 {item['cleanup']['state']}")
        self.save()
        try:
            item["restart"] = self.emulator.restart()
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            item["restart"] = {"state": "failed", "error": str(exc)}
            self.status["state"] = "maintenance_failed"
            print(f"模拟器重启失败，批次暂停: {exc}")
            self.save()
            return False
        self.save()
        return True
