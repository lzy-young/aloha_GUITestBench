import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import apk_lifecycle as module


def args(**overrides):
    values = dict(console_port=5556, grpc_port=8558, adb_path="adb", avd="test",
                  emulator_path=None, boot_timeout_seconds=1, conda="",
                  no_restart_emulator=False, keep_screenshots=False)
    return argparse.Namespace(**(values | overrides))


def test_cleanup_preserves_bug_evidence_and_history(tmp_path, monkeypatch):
    root = tmp_path / "current"
    root.mkdir()
    historical = tmp_path / "old.png"
    historical.write_bytes(b"old")
    image = root / "screen.png"
    image.write_bytes(b"image")
    trace = tmp_path / "trace.json"
    payload = {"bug_reports": ["ONR button unresponsive"], "trace": [
        {"action": "tap", "observation": "data:image/png;base64,aGVsbG8=",
         "thought": "button did not respond"}], "timestamp": "now"}
    trace.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv(module.ARTIFACT_ENV, str(root))
    module.register_trace(trace)
    result = module.cleanup(root)
    assert result["state"] == "done" and result["deleted"] == 1
    assert historical.exists() and not image.exists()
    cleaned = json.loads(trace.read_text(encoding="utf-8"))
    assert cleaned["bug_reports"] == payload["bug_reports"]
    assert cleaned["trace"][0]["thought"] == "button did not respond"
    assert cleaned["trace"][0]["observation"] == module.MARKER
    assert module.cleanup(root)["deleted"] == 0


def test_cleanup_error_still_restarts_and_resume_retries(tmp_path, monkeypatch):
    status, saved, events = {}, [], []
    lifecycle = module.Lifecycle(args(), tmp_path, status, lambda: saved.append(True))
    item = lifecycle.begin("apk")
    monkeypatch.setattr(module, "cleanup", lambda root: {"state": "failed", "errors": ["locked"]})
    monkeypatch.setattr(lifecycle.emulator, "restart", lambda: events.append("restart") or {"state": "done"})
    assert lifecycle.finish(item)
    assert events == ["restart"] and item["cleanup"]["state"] == "failed"
    monkeypatch.setattr(lifecycle.emulator, "prepare", lambda saved: None)
    monkeypatch.setattr(lifecycle.emulator, "wait_ready", lambda: None)
    monkeypatch.setattr(module, "cleanup", lambda root: {"state": "done"})
    assert lifecycle.prepare()
    assert item["cleanup"]["state"] == "done"


def test_restart_failure_keeps_completed_checkpoint(tmp_path, monkeypatch):
    status = {"completed": [{"app": "apk", "exit_code": 0}]}
    lifecycle = module.Lifecycle(args(), tmp_path, status, lambda: None)
    item = lifecycle.begin("apk")
    def fail():
        raise RuntimeError("timeout")
    monkeypatch.setattr(lifecycle.emulator, "restart", fail)
    assert not lifecycle.finish(item)
    assert status["completed"][0]["app"] == "apk"
    assert status["state"] == "maintenance_failed"
    monkeypatch.setattr(lifecycle.emulator, "prepare", lambda saved: None)
    monkeypatch.setattr(lifecycle.emulator, "wait_ready", lambda: None)
    monkeypatch.setattr(lifecycle.emulator, "restart", lambda: {"state": "done"})
    assert lifecycle.prepare()
    assert item["restart"]["state"] == "done"


def test_restart_only_target_and_cold_boot(tmp_path, monkeypatch):
    emulator = module.Emulator(args(), tmp_path)
    emulator.executable = "emulator"
    calls, launches = [], []
    def adb(*command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="test\nOK\n" if command == ("emu", "avd", "name") else "device")
    monkeypatch.setattr(emulator, "adb", adb)
    monkeypatch.setattr(emulator, "ports_free", lambda: True)
    monkeypatch.setattr(emulator, "wait_ready", lambda: None)
    monkeypatch.setattr(module.subprocess, "Popen", lambda command, **kwargs: launches.append(command))
    assert emulator.restart()["state"] == "done"
    assert ("emu", "kill") in calls
    assert "-no-snapshot-load" in launches[0] and "-no-snapshot-save" in launches[0]
    assert "-wipe-data" not in launches[0]
    assert emulator.serial == "emulator-5556"


def test_wrong_avd_never_killed(tmp_path, monkeypatch):
    emulator = module.Emulator(args(), tmp_path)
    calls = []
    def adb(*command):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="other")
    monkeypatch.setattr(emulator, "adb", adb)
    with pytest.raises(RuntimeError, match="不一致"):
        emulator.restart()
    assert ("emu", "kill") not in calls


def test_exit_and_boot_timeout(tmp_path, monkeypatch):
    emulator = module.Emulator(args(), tmp_path)
    monkeypatch.setattr(emulator, "adb", lambda *a, **k: SimpleNamespace(returncode=1, stdout=""))
    monkeypatch.setattr(emulator, "ports_free", lambda: False)
    ticks = iter([0, 61])
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks))
    with pytest.raises(RuntimeError, match="退出"):
        emulator.restart()
    ticks = iter([0, 2])
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks))
    with pytest.raises(RuntimeError, match="启动"):
        emulator.wait_ready()


def test_missing_runtime_dependency_is_reported_without_restarting(tmp_path, monkeypatch):
    emulator = module.Emulator(args(conda="android"), tmp_path)
    emulator.args.boot_timeout_seconds = 300
    def adb(*command, **kwargs):
        output = {("get-state",): "device", ("shell", "getprop", "sys.boot_completed"): "1",
                  ("shell", "pm", "path", "android"): "package:/system/framework/framework-res.apk"}
        return SimpleNamespace(stdout=output[command], returncode=0)
    monkeypatch.setattr(emulator, "adb", adb)
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=1, stdout="连接失败: No module named 'absl'", stderr="AssertionError"))
    with pytest.raises(RuntimeError, match="缺少依赖"):
        emulator.wait_ready()


def test_keep_screenshots_and_disable_restart(tmp_path):
    lifecycle = module.Lifecycle(args(keep_screenshots=True, no_restart_emulator=True),
                                 tmp_path, {}, lambda: None)
    item = lifecycle.begin("apk")
    image = Path(item["artifacts"]) / "screen.png"
    image.write_bytes(b"image")
    assert lifecycle.finish(item)
    assert image.exists()
    assert item["cleanup"]["state"] == item["restart"]["state"] == "skipped"
