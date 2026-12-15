import json
import sys
from types import SimpleNamespace

import pytest
import run_dataset as batch


@pytest.mark.parametrize("interrupted,exit_code", [(False, 0), (False, 1), (True, 0)])
def test_batch_finishes_each_attempt_before_continuing(tmp_path, monkeypatch, interrupted, exit_code):
    apk = tmp_path / "a.apk"
    apk.write_bytes(b"apk")
    output = tmp_path / "output"
    output.mkdir()
    run = tmp_path / "batch"
    run.mkdir()
    import GUITestBench.constant as constants
    monkeypatch.setattr(constants, "APK2PATH", {"one": str(apk), "two": str(apk)})
    monkeypatch.setattr(batch, "_default_conda_env", lambda: "")
    monkeypatch.setattr(batch, "_lock_run", lambda root: None)
    events = []
    monkeypatch.setattr(batch.Lifecycle, "prepare", lambda self: True)
    def finish(self, item):
        events.append("finish:" + item["app"])
        item["restart"] = {"state": "done"}
        self.save()
        return True
    monkeypatch.setattr(batch.Lifecycle, "finish", finish)
    monkeypatch.setattr(batch, "stop_test_process", lambda p: events.append("stop"))
    class Process:
        def __init__(self, command, **kwargs):
            app = command[command.index("--app") + 1]
            events.append("start:" + app)
            assert batch.ARTIFACT_ENV in kwargs["env"]
            (output / f"{app}_v1_result.json").write_text("{}")
            self.stdout = iter([])
        def wait(self):
            if interrupted:
                raise KeyboardInterrupt()
            return exit_code
    monkeypatch.setattr(batch.subprocess, "Popen", Process)
    monkeypatch.setattr(sys, "argv", ["run_dataset.py", "one", "two", "--run_dir", str(run),
                                      "--output", str(output)])
    assert batch.main() == (130 if interrupted else 1 if exit_code else 0)
    if interrupted:
        assert events == ["start:one", "stop", "finish:one"]
    elif exit_code:
        assert events == ["start:one", "finish:one"]
    else:
        assert events == ["start:one", "finish:one", "start:two", "finish:two"]
        status = json.loads((run / "status.json").read_text(encoding="utf-8"))
        assert len(status["completed"]) == 2
        events.clear()
        assert batch.main() == 0
        assert events == []
