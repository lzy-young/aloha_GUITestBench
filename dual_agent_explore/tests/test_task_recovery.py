"""Recovery scheduling, evidence planning, and fresh-action execution contracts."""
import copy
import json
import time
import unittest
from unittest.mock import patch

from dual_agent_explore.config import InputSettings
from dual_agent_explore.evaluation import DualAgentAdapter
from dual_agent_explore.input_projection import project
from dual_agent_explore.models import BudgetExhausted, ModelError, RuntimeExhausted
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import decision, detection, target
from dual_agent_explore.tests.test_semantic_tasks import semantic_target, review


def recovery_plan(retry=True, kind="missing_evidence"):
    return {"decision": "retry" if retry else "skip", "failure_kind": kind,
            "strategy": "Return to recipe detail, apply factor 3, and compare both ingredient amounts",
            "retry_reason": "Use a distinct factor to distinguish PRO application from the prior SIMPLE result",
            "reason": "The prior comparison did not establish whether PRO was applied",
            "blocker_evidence": ""}


class TaskRecoveryTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def make(self, explorer=(), detector=(), semantic=False, **kwargs):
        self.config.task_memory.recovery_enabled = True
        self.config.task_memory.mode = "semantic" if semantic else "exact"
        session = self.session(explorer, detector, **kwargs)
        if session.task_index:
            session.task_index.initialized = True
            session.task_index.diagnostic["backend"] = "lexical"
        return session

    def seed(self, session, value=None, status="incomplete", attempts=1, page=None):
        observation = self.adapter.capture()
        if page is not None:
            observation.page_id = page
        session.graph.observe(observation)
        value = value or (semantic_target() if session.semantic_tasks else target())
        tid = session.graph.add_targets([value], observation)[0]
        source = session.graph.targets[tid]
        source.update(status=status, attempts=attempts, end_reason="Comparison is missing",
                      scenario_detection={"verification": "inconclusive", "checks": [],
                                          "reason": "Same quantities do not establish PRO application",
                                          "suggestion": "Choose a factor different from the prior ratio"})
        return source

    def perform(self, session):
        observation = self.adapter.capture()
        action = session.next_action(observation)
        self.assertIsNotNone(action)
        self.adapter.execute(action, observation)
        session.after_action(self.adapter.capture())

    def test_omitted_source_is_planned_then_executed_with_a_fresh_decision(self):
        for mode in ("original", "readable"):
            with self.subTest(mode=mode):
                self.adapter.page = 0
                self.adapter.executions.clear()
                self.config.input = InputSettings(mode=mode)
                self.config.task_memory.prompt_max_chars = 256
                s = self.make([recovery_plan(), decision(), decision(kind="complete")],
                              [detection(1), detection(1, "pass")])
                source = self.seed(s)
                original = copy.deepcopy(source)
                s.pending_work.append({"stage": "summary", "target": source["id"],
                                       "reason": "Business result remains unverified"})
                self.assertIsNone(s.next_action(self.adapter.capture()))
                calls = s.explorer.client.calls
                self.assertEqual([r.purpose for r in calls], ["task_recovery"])
                planned = json.loads(calls[0].text)["target"]
                self.assertEqual(planned["scenario_detection"], original["scenario_detection"])
                self.assertEqual(planned["verification_points"], original["verification_points"])
                self.assertEqual((s.budget.actions, len(self.adapter.executions)), (0, 0))
                recovered = s.graph.targets[s.task_recoveries[0]["target_id"]]
                self.assertEqual((recovered["status"], recovered["attempts"]), ("pending", 0))
                self.assertEqual(recovered["test_id"], source["test_id"])
                self.assertEqual(recovered["retry_of"], source["id"])
                self.assertIsNone(recovered["entry"])
                self.assertIsNone(s.target)
                self.perform(s)
                current = json.loads(s.explorer.client.calls[-1].text)["current_target"]
                self.assertEqual(current["strategy"], recovery_plan()["strategy"])
                self.assertEqual(current["verification_points"], original["verification_points"])
                self.assertIsNone(s.next_action(self.adapter.capture()))
                self.assertEqual((recovered["status"], recovered["verdict"]), ("completed", "pass"))
                self.assertEqual(source, original)
                self.assertEqual(s.pending_work[0]["resolved_by"], recovered["id"])
                result = s.finalize("interrupted")
                self.assertEqual(result["task_recovery_statistics"], {"evaluated": 1, "admitted": 1, "verified": 1})
                self.assertTrue((s.run_dir / "task_recoveries.json").is_file())
                self.assertIn("task_recoveries", result["artifacts"])

    def test_pending_work_and_accepted_new_tasks_keep_priority(self):
        s = self.make([decision()])
        self.seed(s)
        self.seed(s, target("queued business"), status="pending", attempts=0)
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.task_recoveries, [])
        self.assertEqual(len(s.explorer.client.calls), 1)

    def test_recoverable_failure_precedes_new_goal_generation(self):
        s = self.make([recovery_plan(), decision()])
        self.seed(s)
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.task_recoveries[0]["status"], "admitted")
        self.assertEqual([r.purpose for r in s.explorer.client.calls], ["task_recovery"])
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual([r.purpose for r in s.explorer.client.calls], ["task_recovery", "decision"])

    def test_candidate_filters_verified_active_and_attempt_exhausted_tests(self):
        s = self.make()
        for status, verdict, attempts in (("completed", "pass", 1), ("completed", "bug", 1),
                                          ("running", "inconclusive", 1), ("pending", "inconclusive", 0),
                                          ("incomplete", "inconclusive", 2)):
            t = self.seed(s, target(status + verdict), status=status, attempts=attempts)
            t["verdict"] = verdict
        eligible = self.seed(s, target("recoverable"))
        self.assertEqual([t["id"] for t in s._recovery_candidates(self.adapter.capture())], [eligible["id"]])

    def test_candidates_use_latest_record_and_aggregate_attempts(self):
        s = self.make()
        source = self.seed(s)
        retry = target() | {"retry_of": source["id"], "retry_reason": "obtain missing evidence"}
        tid = s.graph.add_targets([retry], self.adapter.capture())[0]
        second = s.graph.targets[tid]
        self.assertEqual(s._recovery_candidates(self.adapter.capture()), [])  # Already queued.
        second.update(status="incomplete", attempts=1)
        self.assertEqual(s._recovery_candidates(self.adapter.capture()), [])  # Total attempts is two.
        second["attempts"] = 0
        self.assertEqual([t["id"] for t in s._recovery_candidates(self.adapter.capture())], [source["id"]])

    def test_actionable_then_incomplete_then_navigation_cost_ordering(self):
        s = self.make()
        no_advice = self.seed(s, target("no advice"))
        no_advice["scenario_detection"]["suggestion"] = ""
        blocked = self.seed(s, target("blocked"), status="blocked")
        far = self.seed(s, target("far"), page="far")
        near = self.seed(s, target("near"))
        self.assertEqual([t["id"] for t in s._recovery_candidates(self.adapter.capture())],
                         [near["id"], far["id"], blocked["id"], no_advice["id"]])

    def test_all_candidates_are_considered_before_stall_guard(self):
        s = self.make([value for _ in range(6) for value in (recovery_plan(False), decision(kind="complete"))])
        sources = [self.seed(s, target("business " + str(i))) for i in range(3)]
        for _ in range(6):
            self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.stop_reason, "task_generation_stalled")
        self.assertEqual(s.recovery_evaluated, {t["id"] for t in sources})
        self.assertEqual(s.budget.actions, 0)

    def test_skip_is_not_reoffered_after_unrelated_ui_change(self):
        s = self.make([recovery_plan(False), decision(kind="complete"), decision(kind="complete")])
        self.seed(s, status="blocked")
        other = self.adapter.capture()
        other.page_id = "other-unhandled-page"
        s.graph.observe(other)
        s.next_action(self.adapter.capture())
        self.adapter.page += 1
        s.next_action(self.adapter.capture())
        self.assertEqual(len(s.task_recoveries), 1)
        self.assertEqual([r.purpose for r in s.explorer.client.calls], ["task_recovery", "decision", "decision"])

    def test_scope_exhaustion_waits_for_unassessed_candidates(self):
        s = self.make([recovery_plan(False), decision(kind="scope_exhausted"), recovery_plan(False)])
        self.seed(s, target("first"))
        self.seed(s, target("second"))
        for page in s.graph.pages.values():
            page["entries"].clear()
        s.next_action(self.adapter.capture())
        self.assertIsNone(s.stop_reason)
        self.assertEqual(len(s.recovery_evaluated), 2)
        self.assertEqual(len(s._recovery_candidates(self.adapter.capture())), 0)

    def test_original_navigation_target_is_preserved_and_no_old_action_is_used(self):
        s = self.make([decision(), recovery_plan(), decision()])
        source = self.seed(s, page="previous-page")
        s.next_action(self.adapter.capture())
        recovered = s.graph.targets[s.task_recoveries[0]["target_id"]]
        self.assertEqual(recovered["page"], source["page"])
        self.assertIsNone(s.pending)
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertTrue(s.navigating)
        self.assertEqual(s.pending["phase"], "navigation")
        self.assertEqual(s.pending["before"].page_id, "0")

    def test_unstarted_record_is_recovered_without_claiming_a_retry_attempt(self):
        s = self.make([decision(kind="complete"), recovery_plan(), decision()])
        source = self.seed(s, attempts=0)
        s.next_action(self.adapter.capture())
        recovered = s.graph.targets[s.task_recoveries[0]["target_id"]]
        self.assertIsNone(recovered["retry_of"])
        self.assertEqual(recovered["recovery_of"], source["id"])
        self.assertEqual((source["attempts"], recovered["attempts"]), (0, 0))
        s.next_action(self.adapter.capture())
        self.assertEqual(recovered["attempts"], 1)

    def test_disabled_and_fixed_task_sessions_never_plan_recovery(self):
        s = self.make([decision(kind="complete")] * 3)
        self.seed(s)
        self.config.task_memory.recovery_enabled = False
        for _ in range(3):
            s.next_action(self.adapter.capture())
        self.assertEqual(s.stop_reason, "task_generation_stalled")
        self.assertEqual(s.task_recoveries, [])
        fixed = self.make(task="specified business task")
        self.seed(fixed)
        self.assertFalse(fixed._recover_task(self.adapter.capture(), "fixed"))
        self.assertEqual(fixed.explorer.client.calls, [])

    def test_invalid_hypothesis_can_be_skipped_but_not_retried(self):
        s = self.make([recovery_plan(False, "invalid_hypothesis"), decision(kind="complete")])
        self.seed(s)
        s.next_action(self.adapter.capture())
        self.assertEqual(s.task_recoveries[0]["status"], "skipped")
        invalid = recovery_plan(kind="invalid_hypothesis")
        s = self.make([invalid] * 4)
        self.seed(s)
        with self.assertRaises(ModelError):
            s.next_action(self.adapter.capture())
        self.assertEqual(len(s.graph.targets), 1)
        self.assertIsNone(s.pending)

    def test_blocked_plan_requires_current_change_and_planning_rejects_actions(self):
        for update in ({"failure_kind": "blocked"}, {"strategy": " "}, {"retry_reason": " "},
                       {"action": {"action_type": "click", "element_id": 0}}):
            with self.subTest(update=update):
                bad = recovery_plan() | update
                s = self.make([bad] * 4)
                self.seed(s, status="blocked")
                with self.assertRaises(ModelError):
                    s.next_action(self.adapter.capture())
                self.assertEqual(len(s.graph.targets), 1)
                self.assertEqual(s.budget.actions, 0)
        s = self.make([recovery_plan(kind="blocked") |
                       {"blocker_evidence": "Current screenshot shows the required imported recipe"}])
        self.seed(s, status="blocked")
        s.next_action(self.adapter.capture())
        self.assertEqual(s.task_recoveries[0]["status"], "admitted")

    def test_oversized_source_is_logged_and_next_candidate_can_be_recovered(self):
        self.config.input = InputSettings(task_recovery_max_chars=3000)
        s = self.make([decision(kind="complete"), recovery_plan()])
        self.seed(s, target("huge", preconditions=["X" * 10000]))
        small = self.seed(s, target("small"))
        s.next_action(self.adapter.capture())
        self.assertEqual(s.task_recoveries[0]["status"], "context_over_budget")
        self.assertEqual([r.purpose for r in s.explorer.client.calls], ["decision", "task_recovery"])
        self.assertEqual(s.task_recoveries[1]["source_task_id"], small["id"])
        self.assertEqual(s.task_recoveries[1]["status"], "admitted")

    def test_recovery_budget_measures_the_actual_serialized_text_in_both_modes(self):
        context = {"target": {"preconditions": ["CaseSensitive"], "verification_points": ["visible"]}}
        for mode in ("original", "readable"):
            settings = InputSettings(mode=mode, task_recovery_max_chars=256)
            result, metadata = project(context, "task_recovery", settings)
            text = json.dumps(result, ensure_ascii=False, **({} if mode == "original" else {"separators": (",", ":")}))
            self.assertEqual(metadata["text_chars"], len(text))
            result["target"]["preconditions"].clear()
            self.assertEqual(context["target"]["preconditions"], ["CaseSensitive"])
            with self.assertRaisesRegex(ValueError, "context_over_budget"):
                project({"target": {"verification_points": ["X" * 300]}}, "task_recovery", settings)

    def test_runtime_expiration_during_planning_never_enqueues_work(self):
        s = self.make([decision(kind="complete")])
        self.seed(s)
        def expire(*_):
            s.budget.deadline = time.monotonic() - 1
            return recovery_plan()
        with patch.object(s.explorer, "plan_retry", side_effect=expire), self.assertRaises(RuntimeExhausted):
            s.next_action(self.adapter.capture())
        self.assertEqual(len(s.graph.targets), 1)
        self.assertEqual(s.task_recoveries[0]["status"], "budget_exhausted")
        self.assertIsNone(s.pending)

    def test_request_budget_exhaustion_is_recorded_and_never_enqueues_recovery(self):
        s = self.make([decision(kind="complete")])
        self.seed(s)
        s.config.limits.max_requests = 1
        with self.assertRaises(BudgetExhausted):
            s.next_action(self.adapter.capture())
        self.assertEqual(s.task_recoveries[0]["status"], "budget_exhausted")
        self.assertEqual(len(s.graph.targets), 1)
        self.assertIsNone(s.pending)

    def test_evaluation_adapter_reobserves_before_executing_recovered_task(self):
        s = self.make([decision(kind="complete"), recovery_plan(), decision()])
        self.seed(s)
        adapter = DualAgentAdapter.__new__(DualAgentAdapter)
        adapter.session = s
        adapter.snapshot = lambda _: self.adapter.capture()
        self.assertEqual(adapter.call(None), ["REOBSERVE"])
        self.assertEqual(s.budget.actions, 0)
        actions = adapter.call(None)
        self.assertEqual(len(actions), 1)
        self.assertEqual(json.loads(actions[0])["action_type"], "click")
        self.assertIsNotNone(s.pending)

    def test_search_scope_ambiguity_and_pro_comparison_are_available_to_planner(self):
        cases = (
            ("Search Sesame leaves only Black Sesame Soup", "Tangyuan may match ingredients rather than title",
             "Open Tangyuan and inspect ingredients for Sesame", recovery_plan(False, "invalid_hypothesis")),
            ("PRO rescales embedded 50g rice", "The PRO result equals the prior SIMPLE result",
             "Use factor 3.0 and compare leading and embedded amounts", recovery_plan()),
        )
        for goal, reason, suggestion, plan in cases:
            with self.subTest(goal=goal):
                s = self.make([plan, decision(kind="complete")])
                source = self.seed(s, target(goal))
                source["scenario_detection"].update(reason=reason, suggestion=suggestion)
                s.next_action(self.adapter.capture())
                supplied = json.loads(next(r for r in s.explorer.client.calls
                                           if r.purpose == "task_recovery").text)["target"]
                self.assertEqual(supplied["scenario_detection"]["reason"], reason)
                self.assertEqual(supplied["scenario_detection"]["suggestion"], suggestion)
                self.assertEqual(s.task_recoveries[0]["status"], "skipped" if plan["decision"] == "skip" else "admitted")

    def test_semantic_recovery_preserves_scope_and_passes_existing_review(self):
        for mode in ("original", "readable"):
            with self.subTest(mode=mode):
                self.config.input = InputSettings(mode=mode)
                s = self.make([decision(kind="complete"), recovery_plan()], semantic=True)
                source = self.seed(s, semantic_target(conditions=["Recipe already has a SIMPLE ratio"],
                                                      checks=["Leading quantity changes", "Embedded quantity changes"]))
                s.detector.client.values = [{"reviews": [review(relation="retry", match=source["id"],
                                                                 source=source["task_identity"])]}]
                s.next_action(self.adapter.capture())
                recovered = s.graph.targets[s.task_recoveries[0]["target_id"]]
                for key in ("test_id", "task_identity", "preconditions", "verification_points"):
                    self.assertEqual(recovered[key], source[key])
                self.assertEqual(recovered["test_intent"]["entity"], source["test_intent"]["entity"])
                self.assertEqual(recovered["test_intent"]["operation"], source["test_intent"]["operation"])
                self.assertEqual([r.purpose for r in s.detector.client.calls], ["task_review"])
                self.assertEqual(s.budget.requests, 3)
                self.assertEqual(s.budget.actions, 0)
                s.task_index.close()

    def test_semantic_review_cannot_turn_recovery_into_a_new_test(self):
        s = self.make([recovery_plan(), decision(kind="complete")], [{"reviews": [review()]}], semantic=True)
        self.seed(s)
        s.next_action(self.adapter.capture())
        self.assertEqual(s.task_recoveries[0]["status"], "rejected")
        self.assertEqual(s.task_recoveries[0]["admissions"][0]["reason"], "recovery_scope_changed")
        self.assertEqual(len(s.graph.targets), 1)
        self.assertIsNone(s.pending)
        s.task_index.close()


if __name__ == "__main__":
    unittest.main()
