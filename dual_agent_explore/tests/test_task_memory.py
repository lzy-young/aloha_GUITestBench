"""Coverage identities, bounded boundary context, and safe execution admission."""
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dual_agent_explore.agents import TASK_BOUNDARY_RULES, TASK_MEMORY_RULES, validate_targets
from dual_agent_explore.config import TaskMemorySettings, InputSettings
from dual_agent_explore.input_projection import project
from dual_agent_explore.evaluation import DualAgentAdapter
from dual_agent_explore.models import ModelError, ModelFormatError
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import decision, detection, target
from dual_agent_explore.tests.test_recall_logging import events


class TaskMemoryTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def observe(self, s):
        o = self.adapter.capture()
        s._observe(o)
        return o

    def seed(self, s, value=None):
        o = self.observe(s)
        return s.graph.targets[s.graph.add_targets([value or target()], o)[0]]

    def perform(self, s):
        o = self.adapter.capture()
        action = s.next_action(o)
        self.adapter.execute(action, o)
        s.after_action(self.adapter.capture())

    def context(self, s):
        return json.loads(s.explorer.client.calls[-1].text)

    def memory(self, s, limit=6000):
        return s.graph.ledger.context(self.adapter.capture(), limit)

    def test_readable_projection_preserves_task_memory_even_when_over_budget(self):
        s = self.session([], [])
        self.seed(s, target("已测业务", preconditions=["CaseSensitive 0 -1"])).update(
            status="completed", verdict="pass", attempts=1)
        blocked = self.seed(s, target("受阻业务"))
        blocked.update(status="blocked", attempts=1, end_reason="缺少文件")
        self.seed(s, target("排队业务"))
        memory = self.memory(s)
        original = copy.deepcopy(memory)
        context = {"allow_new_targets": True, "task_memory": memory, "observation": self.adapter.capture().public()}
        for mode in ("original", "readable", "compact"):
            value, _ = project(context, "decision", InputSettings(mode=mode, decision_max_chars=256))
            self.assertEqual(value["task_memory"], original)
            self.assertIsNot(value["task_memory"], memory)
        self.assertEqual(memory, original)

    def test_original_and_readable_have_same_memory_admissions_retries_queue_and_results(self):
        outcomes = []
        for mode in ("original", "readable"):
            self.adapter.page = 0
            self.adapter.executions.clear()
            self.config.input = InputSettings(mode=mode)
            s = self.session([], [])
            self.seed(s, target("已测业务")).update(status="completed", verdict="pass", attempts=1)
            blocked = self.seed(s, target("受阻业务"))
            blocked.update(status="blocked", attempts=1, end_reason="缺少文件")
            retry = target("受阻业务")
            retry.update(retry_of=blocked["id"], retry_reason="已导入文件，重新验证")
            s.explorer.client.values = [decision(targets=[target("已测业务")]),
                decision(targets=[target("受阻业务")]), decision(targets=[retry]),
                decision(kind="complete"), decision(targets=[target("受阻业务")]), decision(), decision(kind="complete")]
            s.detector.client.values = [detection(1), detection(1, "pass"), detection(2), detection(2, "pass")]
            self.assertIsNone(s.next_action(self.adapter.capture()))
            self.assertIsNone(s.next_action(self.adapter.capture()))
            self.perform(s)
            self.assertIsNone(s.next_action(self.adapter.capture()))
            self.assertIsNone(s.next_action(self.adapter.capture()))
            observation = self.adapter.capture()
            s.graph.add_targets([target("排队业务")], observation)
            self.perform(s)  # Pending work is selected without generating a new task.
            self.assertIsNone(s.next_action(self.adapter.capture()))
            contexts = [json.loads(request.text) for request in s.explorer.client.calls]
            self.assertEqual(["task_memory" in c for c in contexts], [True, True, True, False, True, False, False])
            if mode == "readable":
                for request in s.explorer.client.calls[:3]:
                    self.assertIn(TASK_MEMORY_RULES, request.system)
            outcomes.append({"memory": [c.get("task_memory") for c in contexts],
                "targets": s.graph.targets, "ledger": s.graph.ledger.public(),
                "events": s.graph.ledger.events, "completed": s.graph.completed_scenarios,
                "requests": s.budget.requests, "actions": s.budget.actions})
            self.assertEqual(s.errors, [])
            self.assertEqual(s.graph.completed_scenarios, 2)
            self.assertEqual(len(self.adapter.executions), 2)
        self.assertEqual(outcomes[0], outcomes[1])

    def test_execution_omits_history_and_generation_uses_actual_verified_result(self):
        s = self.session([decision(targets=[target("创建食谱")]), decision(),
                          decision(kind="complete"), decision(targets=[target("搜索食谱")])],
                         [detection(1), detection(2), detection(2, "pass"), detection(3)])
        self.perform(s)
        self.assertTrue(self.context(s)["allow_new_targets"])
        self.assertEqual(self.context(s)["task_memory"]["records"], [])
        self.perform(s)
        self.assertFalse(self.context(s)["allow_new_targets"])
        self.assertNotIn("task_memory", self.context(s))
        self.assertNotIn("pending_targets", self.context(s))
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.perform(s)
        record = self.context(s)["task_memory"]["records"][0]
        self.assertEqual((record["status"], record["verdict"], record["started"]), ("completed", "pass", True))
        self.assertEqual(record["verification_points"], ["saved item appears"])
        saved = json.loads((s.run_dir / "graph.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["version"], 4)
        self.assertEqual(saved["targets"][record["id"]]["steps"], [1, 2])
        self.assertIn("scenario_detection", saved["targets"][record["id"]])
        self.assertIn(record["test_id"], saved["task_ledger"]["items"])
        self.assertEqual((s.budget.requests, s.budget.actions), (8, 3))

    def test_identity_ignores_wording_strategy_page_and_sample_names(self):
        s = self.session([], [])
        first = self.seed(s)
        first.update(attempts=1, status="completed", verdict="pass")
        o = self.observe(s)
        o.page_id = "different"
        s.graph.observe(o)
        renamed = target("保存番茄食谱", entry=None)
        renamed["strategy"] = "different entry"
        renamed["task_identity"] = copy.deepcopy(first["task_identity"])
        self.assertEqual(s.graph.add_targets([renamed], o), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "already_verified")
        self.assertEqual(len(s.graph.targets), 1)

    def test_new_conditions_and_checks_are_valid_supplements(self):
        s = self.session([], [])
        self.seed(s)
        changed_condition = target(preconditions=["empty title"])
        changed_check = target()
        changed_check["verification_points"] = ["reopened detail has correct title"]
        changed_check["task_identity"]["verification_keys"] = ["detail_title"]
        self.assertEqual(len(s.graph.add_targets([changed_condition, changed_check], self.observe(s))), 2)

    def test_key_normalization_and_set_identity(self):
        s = self.session([], [])
        a = target(preconditions=["A", "B"])
        a["task_identity"]["business_key"] = " ＲＥＣＩＰＥ.CREATE "
        a["task_identity"]["condition_keys"] = [" FIRST ", "second"]
        first = self.seed(s, a)
        b = copy.deepcopy(a)
        b["task_identity"]["business_key"] = "recipe.create"
        b["preconditions"] = ["B", "A", "A"]
        b["task_identity"]["condition_keys"] = ["second", "first", "first"]
        self.assertEqual(s.graph.add_targets([b], self.observe(s)), [])
        self.assertEqual(s.graph.last_admissions[0]["matched_execution_id"], first["id"])

    def test_batch_and_pending_duplicates_are_rejected(self):
        s = self.session([], [])
        o = self.observe(s)
        self.assertEqual(len(s.graph.add_targets([target(), target(), target("other")], o)), 2)
        self.assertEqual(s.graph.last_admissions[1]["reason"], "already_pending")
        self.assertEqual(s.graph.add_targets([target()], o), [])
        chosen = s.graph.select(o.page_id)
        s._start_target(chosen)
        self.assertEqual(s.graph.add_targets([target()], o), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "already_running")

    def test_reusing_definition_cannot_silently_change_meaning(self):
        s = self.session([], [])
        self.seed(s, target(preconditions=["normal title"]))
        conflict = target(preconditions=["empty title"])
        conflict["task_identity"]["condition_keys"] = ["normal title"]
        conflict["task_identity"]["verification_keys"] = ["a_new_key"]
        self.assertEqual(s.graph.add_targets([conflict], self.observe(s)), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "identity_definition_conflict")
        self.assertNotIn("a_new_key", s.graph.ledger.definitions["create and save"]["verifications"])

    def test_definition_conflicts_preserve_case_sensitive_conditions(self):
        s = self.session([], [])
        original = target(preconditions=["password=ABC"])
        original["task_identity"]["condition_keys"] = ["password_input"]
        self.seed(s, original)
        conflict = copy.deepcopy(original)
        conflict["preconditions"] = ["password=abc"]
        self.assertEqual(s.graph.add_targets([conflict], self.observe(s)), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "identity_definition_conflict")

    def test_retry_requires_latest_reference_new_basis_and_two_attempt_limit(self):
        s = self.session([], [])
        original = self.seed(s)
        s._start_target(original)
        s.finish_target("blocked", "missing file")
        o = self.observe(s)
        self.assertEqual(s.graph.add_targets([target()], o), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "retry_basis_required")
        retry = target()
        retry.update(retry_of="unknown", retry_reason="file now available")
        self.assertEqual(s.graph.add_targets([retry], o), [])
        retry["retry_of"] = original["id"]
        second = s.graph.targets[s.graph.add_targets([retry], o)[0]]
        self.assertNotEqual(second["id"], original["id"])
        self.assertEqual(second["test_id"], original["test_id"])
        s._start_target(second)
        s.finish_target("incomplete", "budget")
        retry["retry_of"] = second["id"]
        self.assertEqual(s.graph.add_targets([retry], o), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "attempt_limit")
        record = self.memory(s)["records"][0]
        self.assertEqual((record["attempt_count"], record["status"], record["verdict"]), (2, "incomplete", "inconclusive"))
        self.assertEqual(len(s.graph.ledger.items), 1)
        self.assertEqual(original["end_reason"], "missing file")

    def test_retry_cannot_reference_different_test(self):
        s = self.session([], [])
        original = self.seed(s)
        original.update(status="blocked", attempts=1)
        value = target("unrelated")
        value.update(retry_of=original["id"], retry_reason="different business")
        self.assertEqual(s.graph.add_targets([value], self.observe(s)), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "invalid_retry_reference")

    def test_verified_bug_also_prevents_retry(self):
        s = self.session([], [])
        original = self.seed(s)
        original.update(status="completed", verdict="bug", attempts=1)
        retry = target()
        retry.update(retry_of=original["id"], retry_reason="try again")
        self.assertEqual(s.graph.add_targets([retry], self.observe(s)), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "already_verified")

    def test_execution_guard_skips_existing_duplicate_without_attempt(self):
        s = self.session([], [])
        original = self.seed(s)
        duplicate = copy.deepcopy(original)
        duplicate.update(id="old_duplicate", created_order=1)
        s.graph.targets[duplicate["id"]] = duplicate
        item = s.graph.ledger.items[original["test_id"]]
        item["execution_ids"].append(duplicate["id"])
        self.assertEqual(s.graph.select(original["page"])["id"], original["id"])
        self.assertEqual((duplicate["status"], duplicate["attempts"]), ("skipped", 0))
        # Also guard the last instant before start, even if select was bypassed.
        duplicate["status"] = "pending"
        original.update(status="completed", verdict="pass", attempts=1)
        self.assertFalse(s._start_target(duplicate))
        self.assertEqual(duplicate["end_reason"], "already_verified")
        self.assertEqual(s.budget.actions, 0)

    def test_rejected_first_action_is_not_rebound_to_second_candidate(self):
        s = self.session([decision(targets=[target(), target("search")]), decision()], [])
        old = self.seed(s)
        old.update(status="completed", verdict="pass", attempts=1)
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertIsNone(s.pending)
        self.assertIsNone(s.target)
        self.assertEqual(self.adapter.executions, [])
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.target["goal"], "search")
        self.assertFalse(self.context(s)["allow_new_targets"])
        self.assertNotIn("task_memory", self.context(s))

    def test_three_rejected_generations_stop_without_claiming_coverage(self):
        s = self.session([decision(targets=[target()])] * 3, [])
        old = self.seed(s)
        old.update(status="blocked", attempts=1)
        for _ in range(3):
            self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.stop_reason, "task_generation_stalled")
        self.assertEqual((s.budget.requests, s.budget.actions), (3, 0))
        self.assertEqual(s.graph.completed_scenarios, 0)
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(len(s.explorer.client.calls), 3)

    def test_evaluation_adapter_uses_same_stall_guard_without_host_actions(self):
        s = self.session([decision(targets=[target()])] * 3, [])
        self.seed(s).update(status="blocked", attempts=1)
        adapter = DualAgentAdapter.__new__(DualAgentAdapter)
        adapter.session = s
        adapter.snapshot = lambda _: self.adapter.capture()
        self.assertEqual(adapter.call(None), ["REOBSERVE"])
        self.assertEqual(adapter.call(None), ["REOBSERVE"])
        self.assertEqual(adapter.call(None), ["NOOP"])
        self.assertEqual(adapter.call(None), ["NOOP"])
        self.assertEqual(s.stop_reason, "task_generation_stalled")
        self.assertEqual((s.budget.requests, s.budget.actions), (3, 0))

    def test_premature_empty_scope_exhaustion_stalls_instead_of_passing(self):
        s = self.session([decision(kind="scope_exhausted")] * 3, [])
        for _ in range(3):
            s.next_action(self.adapter.capture())
        self.assertEqual(s.stop_reason, "task_generation_stalled")

    def test_large_history_is_bounded_and_preserves_identity_facts(self):
        s = self.session([], [])
        for i in range(40):
            t = self.seed(s, target(f"业务{i}", preconditions=["关键条件" * 8]))
            t.update(status="completed", verdict="pass", attempts=1)
        payload = self.memory(s, 1500)
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False)), 1500)
        self.assertEqual(payload["total_count"], 40)
        self.assertGreater(payload["facts_omitted"], 0)
        self.assertTrue(payload["facts"])
        for fact in payload["facts"]:
            self.assertEqual(len(fact["condition_keys"]), 1)
            self.assertEqual(fact["verification_keys"], ["saved_visible"])
        payload["facts"][0]["condition_keys"].clear()
        self.assertTrue(all(t["preconditions"] for t in s.graph.targets.values()))
        self.assertEqual(len(s.graph.ledger.items), 40)

    def test_compact_facts_keep_omitted_businesses_visible(self):
        s = self.session([], [])
        for i in range(20):
            t = self.seed(s, target(f"business {i}"))
            t.update(status="completed", verdict="pass", attempts=1)
        payload = self.memory(s, 1200)
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False)), 1200)
        self.assertGreater(payload["facts_omitted"], 0)
        self.assertTrue(payload["facts"])
        self.assertEqual(payload["included_count"] + payload["omitted_count"], 20)

    def test_current_run_size_fits_all_identity_facts(self):
        s = self.session([], [])
        for i in range(21):
            t = self.seed(s, target(f"business {i}", preconditions=[f"condition {i}"]))
            t.update(status="completed", verdict="pass", attempts=1)
        payload = self.memory(s, 18000)
        self.assertEqual(len(payload["facts"]), 21)
        self.assertEqual(payload["facts_omitted"], 0)

    def test_oversized_record_is_skipped_not_truncated_or_blocking_smaller_records(self):
        s = self.session([], [])
        small = self.seed(s, target("small"))
        self.seed(s, target("huge", preconditions=["X" * 10000]))
        payload = self.memory(s, 2500)
        self.assertEqual([r["id"] for r in payload["records"]], [small["id"]])
        self.assertEqual(payload["omitted_count"], 1)
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False)), 2500)

    def test_memory_priority_page_then_activity_then_recent(self):
        s = self.session([], [])
        same_page = self.seed(s, target("same page"))
        o = self.adapter.capture()
        o.page_id = "other-page"
        s.graph.observe(o)
        same_activity = s.graph.targets[s.graph.add_targets([target("same activity")], o)[0]]
        o.page_id, o.activity = "other-app-screen", "test/Other"
        s.graph.observe(o)
        other = s.graph.targets[s.graph.add_targets([target("other")], o)[0]]
        self.assertEqual([r["id"] for r in self.memory(s)["records"]],
                         [same_page["id"], same_activity["id"], other["id"]])

    def test_omitted_history_still_blocks_duplicate(self):
        s = self.session([], [])
        old = self.seed(s)
        old.update(status="completed", verdict="pass", attempts=1)
        for i in range(20):
            self.seed(s, target(f"other {i}"))
        self.assertEqual(self.memory(s, 256)["records"], [])
        self.assertEqual(s.graph.add_targets([target()], self.observe(s)), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "already_verified")

    def test_more_than_twenty_pending_tasks_are_scheduled_without_prompt_dump(self):
        s = self.session([decision()], [])
        for i in range(26):
            self.seed(s, target(f"queued {i}"))
        s.next_action(self.adapter.capture())
        self.assertNotIn("pending_targets", self.context(s))
        self.assertNotIn("task_memory", self.context(s))
        self.assertEqual(sum(t["status"] == "pending" for t in s.graph.targets.values()), 25)

    def test_unstarted_cancelled_work_is_not_tested_and_new_run_is_empty(self):
        s = self.session([], [])
        old = self.seed(s)
        s.finalize("interrupted")
        record = self.memory(s)["records"][0]
        self.assertEqual((record["started"], record["attempt_count"], record["verdict"]), (False, 0, "inconclusive"))
        fresh = self.session([decision(targets=[target("new")])], [])
        fresh.next_action(self.adapter.capture())
        self.assertEqual(self.context(fresh)["task_memory"]["total_count"], 0)
        self.assertNotEqual(s.run_id, fresh.run_id)
        self.assertEqual(old["attempts"], 0)

    def test_scenario_or_summary_failure_preserves_actual_result(self):
        for failed_stage in ("scenario", "summary"):
            with self.subTest(stage=failed_stage):
                self.adapter.page = 0
                memory = SimpleNamespace(recall=lambda _: [], ingest=Mock(side_effect=RuntimeError("ingest error")))
                summaries = [] if failed_stage == "scenario" else [{"state_summary": {}, "experiences": []}]
                s = self.session([decision(targets=[target()])] + summaries,
                                 [detection(1), RuntimeError("detect error") if failed_stage == "scenario" else detection(1, "pass")],
                                 memory=memory)
                self.perform(s)
                s.finish_target("completed", "done")
                record = self.memory(s)["records"][0]
                expected = ("incomplete", "inconclusive") if failed_stage == "scenario" else ("completed", "pass")
                self.assertEqual((record["status"], record["verdict"]), expected)
                self.assertEqual(record["attempt_count"], 1)
                self.assertTrue(s.pending_work)

    def test_fixed_task_has_program_identity_and_cannot_generate_unrelated_work(self):
        s = self.session([decision(targets=[{"invalid": True}])], [], task="specified benchmark")
        s.next_action(self.adapter.capture())
        self.assertTrue(s.target["task_identity"]["business_key"].startswith("benchmark."))
        self.assertEqual(len(s.graph.targets), 1)
        self.assertFalse(self.context(s)["allow_new_targets"])
        self.assertNotIn("task_memory", self.context(s))

    def test_actual_input_logging_and_format_retry_share_one_memory_snapshot(self):
        s = self.session([{"decision": "bad"}, decision(targets=[target("新任务")])], [])
        self.seed(s, target("已测任务")).update(status="blocked", attempts=1, end_reason="缺少文件")
        s.next_action(self.adapter.capture())
        log = events(s.explorer.log_path, "Explorer 任务记忆（本次实际输入）")
        self.assertEqual(len(log), 1)
        actual = self.context(s)["task_memory"]
        self.assertEqual(log[0]["task_memory"], actual)
        self.assertEqual(log[0]["serialized_chars"], len(json.dumps(actual, ensure_ascii=False)))
        self.assertLessEqual(log[0]["serialized_chars"], 6000)
        self.assertEqual(s.explorer.client.calls[0].text, s.explorer.client.calls[1].text)
        self.assertEqual((s.budget.requests, s.budget.actions), (2, 0))
        self.assertEqual(s.detector.client.calls, [])
        audit = events(s.explorer.log_path, "Explorer 任务记忆选择与查重")[0]
        self.assertEqual(audit["decision_id"], log[0]["decision_id"])
        self.assertTrue(audit["events"])
        self.assertGreaterEqual(audit["admission_seconds"], 0)

    def test_default_and_custom_system_include_identity_and_memory_rules(self):
        for custom in (None, "Custom Explorer instructions"):
            with self.subTest(custom=custom), patch("dual_agent_explore.agents.load_prompt",
                    side_effect=lambda name, default: custom if custom and name == "explorer" else default):
                s = self.session([decision(targets=[target()])], [])
                s.next_action(self.adapter.capture())
                system = s.explorer.client.calls[0].system
                self.assertIn(TASK_MEMORY_RULES, system)
                self.assertIn("condition_keys", system)
                self.assertIn("Omitted tests", system)
                if custom:
                    self.assertIn(custom, system)

    def test_task_boundaries_reach_every_decision_mode_phase_and_custom_prompt(self):
        for mode in ("original", "readable", "compact"):
            for custom in (None, "Custom Explorer instructions"):
                with self.subTest(mode=mode, custom=custom), patch(
                        "dual_agent_explore.agents.load_prompt",
                        side_effect=lambda name, default: custom if custom and name == "explorer" else default):
                    self.config.input = InputSettings(mode=mode)
                    s = self.session([decision(targets=[target()]), decision()], [detection(1)])
                    self.perform(s)  # Generate and execute before requesting the next decision.
                    s.next_action(self.adapter.capture())  # Continue without generation.
                    requests = s.explorer.client.calls
                    self.assertEqual([json.loads(r.text)["allow_new_targets"] for r in requests], [True, False])
                    for request in requests:
                        self.assertEqual(request.system.count(TASK_BOUNDARY_RULES), 1)
                        self.assertNotIn("do not blindly repeat actions", request.system)
                        if custom:
                            self.assertIn(custom, request.system)

    def test_verified_drawer_test_does_not_block_navigation_for_settings_or_supplements(self):
        drawer = target("Verify drawer destinations")
        drawer["verification_points"] = ["drawer destinations visible"]
        drawer["task_identity"]["verification_keys"] = ["destinations_visible"]
        settings = target("Verify settings persist", entry=None)
        s = self.session([decision(targets=[drawer]), decision(targets=[settings]), decision()],
                         [detection(1), detection(2)])
        old = self.seed(s, drawer)
        old.update(status="completed", verdict="pass", attempts=1)
        # A separate repeat of the verified drawer test is still rejected.
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.graph.last_admissions[0]["reason"], "already_verified")
        self.assertIsNone(s.pending)
        # The same click is allowed as a step of the new Settings goal, including continuation.
        self.perform(s)
        settings_id = s.target["id"]
        self.perform(s)
        self.assertEqual(s.target["id"], settings_id)
        self.assertEqual(s.target["goal"], settings["goal"])
        self.assertEqual(len(self.adapter.executions), 2)
        self.assertEqual(old["attempts"], 1)
        self.assertEqual(old["status"], "completed")
        self.assertEqual((s.budget.requests, s.budget.actions), (5, 2))
        # A meaningful new check on the same drawer business remains admissible.
        supplement = copy.deepcopy(drawer)
        supplement["verification_points"] = ["drawer closes after selecting a destination"]
        supplement["task_identity"]["verification_keys"] = ["closes_on_selection"]
        self.assertEqual(len(s.graph.add_targets([supplement], self.observe(s))), 1)
        self.assertEqual(s.errors, [])

    def test_identity_validation_retries_before_any_insertion(self):
        invalid = target()
        invalid.pop("task_identity")
        s = self.session([decision(targets=[target("valid"), invalid])] * 4, [])
        with self.assertRaises(ModelFormatError):
            s.next_action(self.adapter.capture())
        self.assertEqual(s.graph.targets, {})
        self.assertEqual(s.graph.ledger.items, {})
        self.assertEqual(len(s.explorer.client.calls), 4)

    def test_identity_validation_rejects_misaligned_keys_and_invalid_retry(self):
        for update in ({"task_identity": None},
                       {"task_identity": {"business_key": "x", "condition_keys": [], "verification_keys": []}},
                       {"retry_of": "old", "retry_reason": " "},
                       {"retry_of": 1, "retry_reason": "new file"}, {"retry_reason": True}):
            with self.subTest(update=update), self.assertRaises(ModelError):
                validate_targets([target() | update])

    def test_character_budget_settings(self):
        self.assertEqual(self.config.task_memory.prompt_max_chars, 18000)
        self.assertEqual(self.config.snapshot()["task_memory"], {
            "prompt_max_chars": 18000, "facts_max_chars": 8000, "detail_max_chars": 10000,
            "detail_max_records": 3, "mode": "exact", "review_max_chars": 24000,
            "local_reflection": True, "recovery_enabled": False})
        self.assertEqual(TaskMemorySettings(256).prompt_max_chars, 256)
        for invalid in (0, -1, True, 255, "6000", 6000.0):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                TaskMemorySettings(invalid)
