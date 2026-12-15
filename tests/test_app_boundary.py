"""Regression coverage for abandoning tasks that leave the tested APK."""
from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock
import subprocess

import pytest

from auto_explore_v1 import app_boundary, core, planner, replay


@pytest.fixture
def explorer(tmp_path, monkeypatch):
    obj = core.AutoExplorerV1.__new__(core.AutoExplorerV1)
    obj._app_name = "broccoli"
    obj._adb_path = "adb"
    obj._console_port = 5556
    obj._output_dir = tmp_path
    obj._env = Mock()
    obj._planner = Mock()
    obj._llm_sub_step_cap = 10
    obj._llm_global_action_cap = 0
    obj._llm_action_count = 0
    obj._llm_retry = 0
    obj._llm_bug_log = []
    obj._current_hash = "initial"
    obj._current_chain = []
    obj._test_methods = {"initial": []}
    obj._tested_methods = {"initial": []}
    obj._replay_failures = {}
    obj._replay_failure_log = []
    obj._step_log = []
    obj._state_queue = deque()
    obj._in_queue = set()
    obj._tested_states = set()
    obj._revert_chains = {}
    obj._last_hashes = deque()
    obj._exp_manager = None
    obj._max_runtime_seconds = 0
    obj._save_trace_storage = Mock()
    obj._collect_llm_bugs = Mock()
    monkeypatch.setattr(core.time, "sleep", lambda _: None)
    monkeypatch.setattr(planner, "save_state_pixels", Mock(return_value="screen.png"))
    monkeypatch.setattr(planner, "clear_screenshot_cache", Mock())
    return obj


@pytest.mark.parametrize("package,outside", [
    ("com.flauschcode.broccoli", False),
    ("com.google.android.documentsui", True),
    ("com.flauschcode.broccoli.other", True),
    ("com.android.settings", True),
])
def test_focused_package_and_selected_device(monkeypatch, package, outside):
    query = Mock(return_value=SimpleNamespace(
        stdout=f"mCurrentFocus=Window{{123 u0 {package}/.MainActivity}}"))
    monkeypatch.setattr(app_boundary.subprocess, "run", query)
    assert app_boundary.is_out_of_app("broccoli", "custom-adb", 5558) is outside
    assert query.call_args.args[0][:3] == ["custom-adb", "-s", "emulator-5558"]


def test_null_focus_falls_back_to_top_resumed_activity(monkeypatch):
    query = Mock(side_effect=[
        SimpleNamespace(stdout="mCurrentFocus=null"),
        SimpleNamespace(stdout=(
            "mResumedActivity: ActivityRecord{1 u0 com.flauschcode.broccoli/.MainActivity}\n"
            "topResumedActivity=ActivityRecord{2 u0 com.google.android.documentsui/.Picker}")),
    ])
    monkeypatch.setattr(app_boundary.subprocess, "run", query)
    assert app_boundary.is_out_of_app("broccoli", "adb", 5556)


def test_unknown_foreground_does_not_allow_actions(monkeypatch):
    monkeypatch.setattr(app_boundary.subprocess, "run", Mock(return_value=SimpleNamespace(stdout="")))
    with pytest.raises(RuntimeError, match="无法确定"):
        app_boundary.is_out_of_app("broccoli", "adb", 5556)


def test_adb_failure_is_not_treated_as_inside(monkeypatch):
    monkeypatch.setattr(app_boundary.subprocess, "run", Mock(
        side_effect=subprocess.CalledProcessError(1, "adb")))
    with pytest.raises(subprocess.CalledProcessError):
        app_boundary.is_out_of_app("broccoli", "adb", 5556)


@pytest.mark.parametrize("checks,decisions,executions", [
    ([True], 0, 0),                         # Outside before the task starts.
    ([False, True], 1, 0),                 # Left while waiting for the LLM.
    ([False, False, True], 1, 1),          # This action opened another app.
])
def test_task_stops_without_trace_or_more_actions(explorer, monkeypatch, checks, decisions, executions):
    explorer._is_out_of_app = Mock(side_effect=checks)
    explorer._planner.step.return_value = {"action_type": "click", "x": 10, "y": 20}
    execute = Mock()
    monkeypatch.setattr(core, "execute_action", execute)
    _, _, result = explorer._test_method({"method": "open_picker"})
    assert result == "out_of_app"
    assert explorer._planner.step.call_count == decisions
    assert execute.call_count == executions
    explorer._save_trace_storage.assert_not_called()
    assert explorer._llm_bug_log == []


@pytest.mark.parametrize("has_next", [True, False])
def test_only_current_task_is_abandoned_and_app_reopens(explorer, has_next):
    first, second = {"method": "open_picker"}, {"method": "search"}
    explorer._test_methods["initial"] = [first, second] if has_next else [first]
    events = []
    explorer._replay_to_target = Mock(side_effect=lambda *args: events.append("restore") or True)
    explorer._reopen_target_app = Mock(side_effect=lambda: events.append("reopen"))
    explorer._compute_hash = Mock(return_value="initial")

    def run_task(task):
        events.append(task["method"])
        return [], object(), "out_of_app" if task is first else "pass"

    explorer._test_method = run_task
    explorer._test_state_completely("initial")
    expected = ["restore", "open_picker", "reopen"]
    if has_next:
        expected += ["restore", "search"]
    assert events == expected
    assert explorer._test_methods["initial"] == []
    assert explorer._tested_methods["initial"] == ([second] if has_next else [])
    assert explorer._replay_failures["initial"] == [first]
    assert not explorer._state_queue  # Never enqueue the external screen.


def test_restore_precedes_observation_and_task_generation(explorer):
    explorer._test_methods.clear()
    explorer._task_generator = Mock()
    explorer._replay_to_target = Mock(return_value=False)
    explorer._test_state_completely("initial")
    explorer._env.get_state.assert_not_called()
    explorer._task_generator.observe.assert_not_called()
    explorer._task_generator.generate.assert_not_called()


def test_initial_external_screen_is_reopened_before_enqueue(explorer):
    events = []
    explorer._is_out_of_app = Mock(return_value=True)
    explorer._reopen_target_app = Mock(side_effect=lambda: events.append("reopen"))
    explorer._env.get_state.side_effect = lambda **kwargs: events.append("capture") or object()
    explorer._compute_hash = Mock(return_value="initial")
    explorer._summary = Mock(return_value={})
    explorer.explore(max_steps=0)
    assert events == ["reopen", "capture"]
    assert list(explorer._state_queue) == [("initial", [])]


def test_reopen_checks_actual_foreground(explorer, monkeypatch):
    launch = Mock(return_value=True)
    monkeypatch.setattr(replay, "_launch_app_after_restore", launch)
    explorer._is_out_of_app = Mock(return_value=False)
    explorer._reopen_target_app()
    launch.assert_called_once_with(explorer._env, "broccoli")
    explorer._is_out_of_app.assert_called_once()
    explorer._is_out_of_app.return_value = True
    with pytest.raises(RuntimeError, match="仍不在"):
        explorer._reopen_target_app()


def test_reopen_clears_previous_task_stack(monkeypatch):
    from android_env.proto import adb_pb2
    response = adb_pb2.AdbResponse(status=adb_pb2.AdbResponse.Status.OK)
    request = Mock(return_value=response)
    monkeypatch.setattr(replay.adb_utils, "issue_generic_request", request)
    assert replay._launch_app_after_restore(Mock(), "broccoli")
    command = request.call_args.args[0]
    assert command == ["shell", "am", "start", "-W", "-f", "0x10008000", "-n",
                       "com.flauschcode.broccoli/.MainActivity"]
    response.generic.output = b"Error: Activity not found"
    assert not replay._launch_app_after_restore(Mock(), "broccoli")


def test_replay_never_executes_chain_on_external_app(monkeypatch):
    from auto_explore_v1 import env
    monkeypatch.setattr(env, "restore_snapshot", Mock(return_value=True))
    monkeypatch.setattr(replay, "_launch_app_after_restore", Mock(return_value=True))
    monkeypatch.setattr(replay, "is_out_of_app", Mock(return_value=True))
    monkeypatch.setattr(replay.time, "sleep", lambda _: None)
    execute = Mock()
    monkeypatch.setattr(replay, "_replay_step", execute)
    assert not replay.replay_chain_to_state(
        Mock(), "broccoli", "adb", 5556, [{"action_type": "click"}], "initial", Mock())
    execute.assert_not_called()
