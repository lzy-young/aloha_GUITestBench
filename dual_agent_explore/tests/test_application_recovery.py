"""Leaving the tested APK reopens it and schedules remaining work in the same run."""
import json
import contextlib
import io
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dual_agent_explore.evaluation import DualAgentAdapter
from dual_agent_explore.models import RuntimeExhausted
from dual_agent_explore.observation import AndroidAdapter
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import target, decision, detection
from dual_agent_explore.tests.test_task_recovery import recovery_plan


class ApplicationRecoveryTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def seed(self, session, value=None, status="incomplete", attempts=1):
        observation = self.adapter.capture()
        session._observe(observation)
        tid = session.graph.add_targets([value or target()], observation)[0]
        source = session.graph.targets[tid]
        source.update(status=status, attempts=attempts, end_reason="Interrupted test",
                      scenario_detection={"reason": "Missing comparison", "suggestion": "Use a distinct ratio"})
        return source

    def outside(self):
        self.adapter.page = 1
        observation = self.adapter.capture()
        observation.activity = "android/com.android.internal.app.ChooserActivity"
        self.adapter.in_app = lambda current: current.page_id == "0"
        return observation

    def evaluation(self, session):
        adapter = DualAgentAdapter.__new__(DualAgentAdapter)
        adapter.session = session
        adapter.snapshot = lambda _: self.adapter.capture()
        adapter.stale_decisions = 0
        return adapter

    def test_unstarted_memory_and_pending_work_are_resumed_before_generation(self):
        s = self.session([decision(), decision(kind="complete")], [detection(1), detection(1, "pass")])
        source = self.seed(s, status="incomplete", attempts=0)
        s.pending_work.append({"stage": "summary", "target": source["id"],
                               "reason": "Business result remains unverified"})
        returned = s.recover_outside_app(self.outside())
        self.assertIsNotNone(returned)
        self.assertIsNotNone(s.next_action(returned))
        self.assertIs(s.target, source)
        self.assertEqual([r.purpose for r in s.explorer.client.calls], ["decision"])
        self.assertFalse(json.loads(s.explorer.client.calls[0].text)["allow_new_targets"])
        self.adapter.execute(s.pending["action"], returned)
        s.after_action(self.adapter.capture())
        s.next_action(self.adapter.capture())
        self.assertEqual(s.pending_work[0]["status"], "resolved")
        self.assertEqual(s.pending_work[0]["resolved_by"], source["id"])
        self.assertEqual(self.adapter.restores, 0)

    def test_pending_work_retry_planning_precedes_new_goal_generation_even_with_stall_recovery_disabled(self):
        s = self.session([recovery_plan(), decision()], [])
        source = self.seed(s)
        s.pending_work.append({"stage": "application_boundary", "target": source["id"], "status": "pending"})
        self.assertFalse(self.config.task_memory.recovery_enabled)
        returned = s.recover_outside_app(self.outside())
        self.assertIsNone(s.next_action(returned))
        self.assertEqual([r.purpose for r in s.explorer.client.calls], ["task_recovery"])
        recovered = s.graph.targets[s.task_recoveries[0]["target_id"]]
        self.assertEqual(recovered["retry_of"], source["id"])
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertIs(s.target, recovered)

    def test_pending_work_references_are_prioritized_when_retry_candidates_are_equally_eligible(self):
        s = self.session([recovery_plan()], [])
        self.seed(s, target("first"))
        referenced = self.seed(s, target("pending work"))
        s.pending_work.append({"stage": "summary", "target": referenced["id"],
                               "reason": "Business result remains unverified"})
        returned = s.recover_outside_app(self.outside())
        s.next_action(returned)
        self.assertEqual(s.task_recoveries[0]["source_task_id"], referenced["id"])

    def test_structured_unadmitted_pending_work_is_queued_without_reusing_old_element_ids(self):
        s = self.session([decision()], [])
        candidate = target("settings", entry=999)
        work = {"stage": "task_review", "candidates": [candidate], "reason": "Earlier review interrupted"}
        s.pending_work.append(work)
        returned = s.recover_outside_app(self.outside())
        self.assertIsNone(s.next_action(returned))
        self.assertEqual(s.explorer.client.calls, [])
        restored = next(iter(s.graph.targets.values()))
        self.assertIsNone(restored["entry"])
        self.assertEqual(restored["status"], "pending")
        self.assertEqual(work["status"], "scheduled")
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertIs(s.target, restored)

    def test_summary_failure_for_verified_work_does_not_repeat_the_gui_test(self):
        s = self.session([decision(targets=[target("new business")])], [])
        old = self.seed(s, status="completed")
        old["verdict"] = "pass"
        s.pending_work.append({"stage": "summary", "target": old["id"], "reason": "Summary service failed"})
        returned = s.recover_outside_app(self.outside())
        self.assertIsNotNone(s.next_action(returned))
        self.assertEqual(s.target["goal"], "new business")
        self.assertEqual(old["attempts"], 1)
        self.assertEqual(s.task_recoveries, [])

    def test_unverified_interrupted_task_is_kept_for_later_and_does_not_block_untested_queue(self):
        s = self.session([decision(targets=[target("backup"), target("settings")]), decision()],
                         [detection(1), detection(1)])
        original = self.adapter.capture()
        action = s.next_action(original)
        self.adapter.execute(action, original)
        outside = self.outside()
        s.after_action(outside)
        interrupted = s.target
        returned = s.recover_outside_app(outside)
        self.assertEqual((interrupted["status"], interrupted["verdict"]), ("incomplete", "inconclusive"))
        self.assertTrue(any(w.get("target") == interrupted["id"] for w in s.pending_work))
        self.assertIsNone(s.stop_reason)
        self.assertIsNotNone(s.next_action(returned))
        self.assertEqual(s.target["goal"], "settings")

    def test_external_boundary_preserves_app_checks_without_retrying_the_flow(self):
        backup = target("backup recipes")
        backup["test_design"]["evidence_contract"]["boundary"] = "external"
        s = self.session([decision(targets=[backup])], [detection(1), detection(1, "pass")])
        original = self.adapter.capture()
        action = s.next_action(original)
        self.adapter.execute(action, original)
        outside = self.outside()
        s.after_action(outside)
        interrupted = s.target
        s.recover_outside_app(outside)
        self.assertEqual((interrupted["status"], interrupted["verdict"]), ("incomplete", "inconclusive"))
        self.assertEqual(interrupted["boundary_result"]["in_app_checks"], ["saved item appears"])
        self.assertTrue(any(w.get("stage") == "external_boundary" for w in s.pending_work))
        self.assertNotIn(interrupted, s._recovery_candidates(self.adapter.capture()))

    def test_evaluation_reopens_after_action_and_executes_only_the_new_task(self):
        s = self.session([decision(targets=[target("backup"), target("settings")]), decision()],
                         [detection(1), detection(1, "pass")])
        adapter = self.evaluation(s)
        adapter.snapshot = lambda observation: observation if observation is not None else self.adapter.capture()
        first = adapter.call(None)
        self.adapter.execute(json.loads(first[0]), self.adapter.capture())
        outside = self.outside()
        adapter.after_action(outside)
        backup = s.target
        self.assertEqual(adapter.call(None), ["REOBSERVE"])
        self.assertEqual((backup["status"], backup["verdict"]), ("completed", "pass"))
        self.assertEqual(s.detector.client.calls[-1].images[-1], outside.image)
        self.assertIsNone(s.stop_reason)
        next_action = adapter.call(None)
        self.assertEqual(json.loads(next_action[0])["action_type"], "click")
        self.assertEqual(s.target["goal"], "settings")
        self.assertEqual(len(self.adapter.executions), 1)  # Host has not executed the second action yet.
        self.assertEqual(self.adapter.reopens, 1)

    def test_standalone_exit_during_preexecution_check_reopens_instead_of_exhausting_stale_decisions(self):
        s = self.session([decision(targets=[target("old"), target("settings")]), decision(),
                          decision(kind="complete")] + [decision(kind="scope_exhausted")] * 3,
                         [detection(1), detection(1, "pass")])
        original_capture = self.adapter.capture
        captures = []
        def capture():
            captures.append(1)
            if len(captures) == 2:
                self.adapter.page = 1
            return original_capture()
        self.adapter.capture = capture
        self.adapter.in_app = lambda observation: observation.page_id == "0" or self.adapter.reopens > 0
        result = s.run()
        tasks = list(s.graph.targets.values())
        self.assertEqual(tasks[0]["steps"], [])
        self.assertEqual((tasks[1]["goal"], tasks[1]["verdict"]), ("settings", "pass"))
        self.assertEqual(len(self.adapter.executions), 1)
        self.assertEqual(self.adapter.reopens, 1)
        self.assertEqual(result["errors"], [])
        self.assertNotEqual(result["stop_reason"], "error")

    def test_before_action_exit_cancels_stale_action_and_reopens_without_stale_decision_failure(self):
        s = self.session([decision(targets=[target("old"), target("settings")]), decision()], [])
        adapter = self.evaluation(s)
        adapter.call(None)
        old = s.target
        self.outside()
        adapter.stale_decisions = 2
        self.assertFalse(adapter.before_action(None))
        self.assertIsNone(s.pending)
        self.assertEqual(self.adapter.executions, [])
        self.assertEqual(adapter.stale_decisions, 0)
        self.assertIsNone(s.stop_reason)
        adapter.call(None)
        self.assertEqual(s.target["goal"], "settings")
        self.assertEqual(old["status"], "incomplete")

    def test_reopen_failure_is_bounded_and_reported_as_error_instead_of_boundary_block(self):
        s = self.session([], [])
        outside = self.outside()
        self.adapter.reopen = Mock(side_effect=RuntimeError("Device unavailable"))
        self.assertIsNone(s.recover_outside_app(outside))
        self.assertEqual(self.adapter.reopen.call_count, 3)
        self.assertEqual(s.stop_reason, "error")
        self.assertEqual(s.errors[0]["stage"], "application_reopen")
        self.assertEqual(s.application_recoveries[0]["status"], "error")

    def test_time_budget_expiration_after_reopen_prevents_task_selection(self):
        s = self.session([], [])
        outside = self.outside()
        original_reopen = self.adapter.reopen
        def expire():
            original_reopen()
            s.budget.deadline = time.monotonic() - 1
        self.adapter.reopen = expire
        with self.assertRaises(RuntimeExhausted):
            s.recover_outside_app(outside)
        self.assertEqual(self.adapter.reopens, 1)
        self.assertEqual(s.application_recoveries[0]["status"], "budget_exhausted")
        self.assertEqual(s.explorer.client.calls, [])

    def test_fixed_task_retains_its_goal_after_reopening(self):
        s = self.session([decision(), decision()], [], task="specified outcome")
        s.next_action(self.adapter.capture())
        original = s.target
        returned = s.recover_outside_app(self.outside())
        self.assertIs(s.target, original)
        self.assertIsNone(s.pending)
        self.assertIsNotNone(s.next_action(returned))
        self.assertEqual(len(s.graph.targets), 1)
        self.assertEqual(original["attempts"], 1)

    def test_real_adapter_reopen_closes_all_windows_then_stops_and_launches_without_resetting_data(self):
        manager = Mock()
        adapter = AndroidAdapter(manager, "broccoli", self.root)
        with patch("android_world.env.adb_utils.issue_generic_request") as issue, \
             patch("android_world.env.adb_utils.check_ok") as checked, \
             patch("dual_agent_explore.application_tasks.close_application_windows",
                   return_value={"closed_root_tasks": [10, 11], "all_application_windows_closed": True}) as cleanup:
            operations = Mock()
            operations.attach_mock(cleanup, "close_windows")
            operations.attach_mock(issue, "stop_process")
            operations.attach_mock(manager.open_app, "open_app")
            result = adapter.reopen()
        self.assertEqual([c[0] for c in operations.mock_calls], ["close_windows", "stop_process", "open_app"])
        self.assertEqual(result["closed_root_tasks"], [10, 11])
        cleanup.assert_called_once_with(manager._get_controller.return_value)
        issue.assert_called_once_with(["shell", "am", "force-stop", "com.flauschcode.broccoli"],
                                      manager._get_controller.return_value)
        checked.assert_called_once()
        manager.open_app.assert_called_once_with("broccoli", clear_task=True)
        manager.prepare_environment.assert_not_called()
        manager.restore_snapshot.assert_not_called()
        manager.install_app.assert_not_called()
        manager.setup_precondition.assert_not_called()

    def test_reopen_launch_rebuilds_activity_stack_but_normal_launch_keeps_existing_behavior(self):
        from GUITestBench.mobile_env import MobileBaseEnv
        manager = SimpleNamespace(adb_path="fixture-adb", console_port=5556)
        for clear_task in (False, True):
            with self.subTest(clear_task=clear_task), contextlib.redirect_stdout(io.StringIO()), \
                 patch("GUITestBench.mobile_env.subprocess.run", return_value=SimpleNamespace(stdout=b"", stderr=b"")) as run, \
                 patch("GUITestBench.mobile_env.time.sleep"):
                MobileBaseEnv.open_app(manager, "broccoli", clear_task=clear_task)
            command = run.call_args_list[-1].args[0]
            self.assertEqual(command[:6], ["fixture-adb", "-s", "emulator-5556", "shell", "am", "start"])
            self.assertEqual("-f" in command, clear_task)
            if clear_task:
                self.assertEqual(command[command.index("-f") + 1], "0x10008000")
            self.assertEqual(command[-2], "-n")
            self.assertNotIn("clear", command)  # Never issue pm clear.


if __name__ == "__main__":
    unittest.main()
