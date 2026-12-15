"""Checks for frozen APK selection and registration in explorer subprocesses."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import pretrain_experience as pretrain
from pretrain_experience import load_or_create_manifest


def test_manifest_freezes_selection_and_detects_changed_apk(tmp_path):
    first = tmp_path / "first.apk"
    second = tmp_path / "second.apk"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    config = {"seed": 42, "count": 1}
    selected = [{"name": "pretrain-1", "apk_path": str(first),
                 "package": "org.example.first", "activity": "org.example.first/.Main"}]

    manifest = load_or_create_manifest(tmp_path, selected, config)
    assert manifest["apps"][0]["apk_path"] == str(first)

    changed_selection = [{**selected[0], "apk_path": str(second)}]
    resumed = load_or_create_manifest(tmp_path, changed_selection, config)
    assert resumed["apps"][0]["apk_path"] == str(first)

    first.write_bytes(b"changed")
    with pytest.raises(ValueError, match="内容改变"):
        load_or_create_manifest(tmp_path, selected, config)


def test_explorer_subprocess_sees_selected_app(tmp_path):
    apk = tmp_path / "sample.apk"
    apk.write_bytes(b"sample")
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps({"apps": [{
        "name": "pretrain-1", "apk_path": str(apk),
        "package": "org.example.first", "activity": "org.example.first/.Main",
    }]}), encoding="utf-8")
    env = os.environ.copy()
    env["GUITESTBENCH_EXTRA_APPS_MANIFEST"] = str(manifest_path)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-B", "-c",
         "from GUITestBench.app_registry import registry; "
         "from GUITestBench.constant import ACTIVITY_MAP; "
         "app = registry.get_app('pretrain-1'); "
         "assert app and app.package_name == 'org.example.first'; "
         "assert ACTIVITY_MAP['pretrain-1'] == 'org.example.first/.Main'"],
        cwd=root, env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_failed_app_retries_from_last_successful_bank(tmp_path, monkeypatch):
    apps = []
    for number in (1, 2):
        apk = tmp_path / f"{number}.apk"
        apk.write_bytes(f"apk-{number}".encode())
        apps.append({"name": f"pretrain-{number}", "file": apk.name,
                     "apk_path": str(apk), "package": f"org.example.{number}",
                     "activity": f"org.example.{number}/.Main",
                     "min_sdk": 1, "native_abis": []})
    monkeypatch.setattr(pretrain, "find_aapt", lambda explicit: tmp_path / "aapt.exe")
    monkeypatch.setattr(pretrain, "discover", lambda *args: (apps, []))
    run_dir = tmp_path / "pretraining"
    monkeypatch.setattr(pretrain.Lifecycle, "prepare", lambda self: True)
    monkeypatch.setattr(pretrain.Lifecycle, "finish", lambda self, item: True)
    calls = []

    def fake_run(app, output, log_path, manifest_path, args, conda_env):
        calls.append(app["name"])
        bank = output / "experience_db"
        bank.mkdir(exist_ok=True)
        if app["name"] == "pretrain-2" and calls.count("pretrain-2") == 1:
            (bank / "failed.json").write_text("partial", encoding="utf-8")
            return 1, "simulated failure"
        if app["name"] == "pretrain-2":
            assert (bank / "state_001.json").is_file()
            assert not (bank / "failed.json").exists()
        index = 1 if app["name"] == "pretrain-1" else 2
        (bank / f"state_{index:03d}.json").write_text(
            json.dumps({"experiences": [{"from": index}]}), encoding="utf-8")
        (output / f"{app['name']}_v1_result.json").write_text(
            json.dumps({"total_methods_tested": 1}), encoding="utf-8")
        return 0, "ok"

    monkeypatch.setattr(pretrain, "run_app", fake_run)
    monkeypatch.setattr(sys, "argv", ["pretrain_experience.py", "--run", "--count", "2",
                                      "--run_dir", str(run_dir)])
    assert pretrain.main() == 1
    assert pretrain.main() == 0
    status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "completed"
    assert calls == ["pretrain-1", "pretrain-2", "pretrain-2"]
    assert len(status["completed"]) == 2
    final_bank = Path(status["final_experience_dir"]) / "experience_db"
    assert (final_bank / "state_001.json").is_file()
    assert (final_bank / "state_002.json").is_file()
