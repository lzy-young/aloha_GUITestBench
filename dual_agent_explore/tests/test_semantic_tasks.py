import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dual_agent_explore.config import InputSettings, TaskMemorySettings
from dual_agent_explore.graph import ExplorationGraph
from dual_agent_explore.input_projection import project
from dual_agent_explore.models import BudgetExhausted, ModelError
from dual_agent_explore.task_review import (TaskIndex, factual_reflection, validate_intent,
                                             validate_reviews)
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import target, decision, detection


def semantic_target(goal="create recipe", conditions=None, checks=None,
                    entity="recipe", operation="read"):
    value = target(goal, preconditions=conditions)
    if checks:
        value["verification_points"] = checks
        value["task_identity"]["verification_keys"] = ["check_" + str(i) for i in range(len(checks))]
    value["test_intent"] = {"feature": "recipes", "hypothesis": goal, "kind": "business",
                            "entity": entity, "operation": operation,
                            "novelty_basis": "new observable question", "related_task_ids": []}
    return value


def review(index=0, relation="new_feature", match=None, candidate=None, source=None):
    source = source or {}
    return {"candidate_index": index, "relation": relation, "matched_task_id": match,
            "matched_candidate_index": candidate, "reason": "Compared business, conditions and checks",
            "condition_matches": [{"index": i, "existing_key": k}
                                  for i, k in enumerate(source.get("condition_keys", []))],
            "verification_matches": [{"index": i, "existing_key": k}
                                     for i, k in enumerate(source.get("verification_keys", []))]}


class SemanticSessionTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def make(self, explorer=(), detector=(), **kwargs):
        self.config.task_memory = TaskMemorySettings(mode="semantic", recovery_enabled=False)
        session = self.session(explorer, detector, **kwargs)
        if session.task_index:
            session.task_index.initialized = True  # Unit tests never load a real embedding model.
            session.task_index.diagnostic["backend"] = "lexical"
        return session

    def seed(self, session, value=None, status="completed", verdict="pass"):
        observation = self.adapter.capture()
        session.graph.observe(observation)
        tid = session.graph.add_targets([value or semantic_target()], observation)[0]
        value = session.graph.targets[tid]
        value.update(status=status, verdict=verdict, attempts=int(status != "pending"))
        return value

    def test_renamed_drawer_is_rejected_without_an_action_or_index_entry(self):
        old = semantic_target("open main drawer", checks=["drawer opens", "destinations displayed"])
        new = semantic_target("verify navigation panel", checks=["panel visible", "navigation items visible"])
        row = review(relation="duplicate", source=old["task_identity"])
        s = self.make([decision(targets=[new])])
        registered = self.seed(s, old)
        row["matched_task_id"] = registered["id"]
        s.detector.client.values = [{"reviews": [row]}]
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(len(s.graph.ledger.items), 1)
        self.assertEqual(s.graph.last_admissions[0]["reason"], "already_verified")
        self.assertEqual(len(s.task_index.texts), 1)
        self.assertEqual(self.adapter.executions, [])
        self.assertEqual(s.budget.requests, 2)
        self.assertEqual(s.detector.client.calls[0].images, [])
        self.assertEqual(s.detector.client.calls[0].purpose, "task_review")

    def test_supplements_and_uncertainty_keep_original_checks_and_do_not_add_step_reviews(self):
        cases = [("new_condition", ["empty title"], ["saved item appears"]),
                 ("new_condition", ["title length 10000"], ["saved item appears"]),
                 ("new_check", [], ["reopen preserves data"]),
                 ("new_check", [], ["cancel preserves original"]),
                 ("new_condition", ["create then delete then undo"], ["item restored"]),
                 ("uncertain", [], ["new result"])]
        for relation, conditions, checks in cases:
            with self.subTest(relation=relation, conditions=conditions, checks=checks):
                new = semantic_target("supplement", conditions, checks)
                s = self.make([decision(targets=[new]), decision()])
                old = self.seed(s)
                row = review(relation=relation, match=old["id"])
                s.detector.client.values = [{"reviews": [row]}, detection(1)]
                action = s.next_action(self.adapter.capture())
                self.assertIsNotNone(action)
                self.assertEqual(s.target["verification_points"], checks)
                self.assertEqual(s.target["preconditions"], conditions)
                self.adapter.execute(action, s.pending["before"])
                s.after_action(self.adapter.capture())
                self.assertIsNotNone(s.next_action(self.adapter.capture()))
                self.assertEqual([r.purpose for r in s.detector.client.calls], ["task_review", "step_detection"])

    def test_same_batch_duplicate_is_not_registered_and_first_action_is_bound(self):
        first, second = semantic_target("first"), semantic_target("paraphrase")
        rows = [review(), review(1, "duplicate", candidate=0, source=first["task_identity"])]
        s = self.make([decision(targets=[first, second])], [{"reviews": rows}])
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.target["goal"], "first")
        self.assertEqual(len(s.graph.targets), 1)
        self.assertEqual(s.graph.last_admissions[1]["reason"], "already_pending")

    def test_supplement_mints_new_keys_when_business_alias_would_collide(self):
        old = semantic_target("old", ["normal"], ["visible"])
        new = semantic_target("new", ["empty"], ["rejected input"])
        new["task_identity"]["condition_keys"] = list(old["task_identity"]["condition_keys"])
        s = self.make([decision(targets=[new])])
        registered = self.seed(s, old)
        s.detector.client.values = [{"reviews": [review(relation="new_condition", match=registered["id"])]}]
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertNotEqual(s.target["test_id"], registered["test_id"])
        self.assertEqual(s.target["preconditions"], ["empty"])
        self.assertEqual(s.target["verification_points"], ["rejected input"])
        self.assertNotEqual(s.target["task_identity"]["verification_keys"], registered["task_identity"]["verification_keys"])
        self.assertNotEqual(s.target["task_identity"]["condition_keys"], registered["task_identity"]["condition_keys"])

    def test_invalid_review_retries_do_not_register_or_execute_anything(self):
        bad = {"reviews": [review(relation="duplicate", match="unknown")]}
        s = self.make([decision(targets=[semantic_target()])], [bad] * 4)
        with self.assertRaises(ModelError):
            s.next_action(self.adapter.capture())
        self.assertEqual(len(s.detector.client.calls), 4)
        self.assertEqual(s.graph.targets, {})
        self.assertIsNone(s.pending)
        self.assertEqual(self.adapter.executions, [])

    def test_original_mode_supports_intents_and_text_only_review(self):
        self.config.input = InputSettings(mode="original")
        s = self.make([decision(targets=[semantic_target()])], [{"reviews": [review()]}])
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertIn("test_intent", s.explorer.client.calls[0].system)
        self.assertEqual(s.detector.client.calls[0].images, [])

    def test_step_id_in_related_tasks_retries_generation_before_review_or_action(self):
        for mode in ("original", "readable"):
            with self.subTest(mode=mode):
                self.config.input = InputSettings(mode=mode)
                bad = semantic_target("negative query", ["no matching title"], ["no results"])
                bad["test_intent"]["related_task_ids"] = ["2"]
                corrected = copy.deepcopy(bad)
                s = self.make()
                old = self.seed(s)
                corrected["test_intent"]["related_task_ids"] = [old["id"]]
                s.explorer.client.values = [decision(targets=[bad]), decision(targets=[corrected])]
                s.detector.client.values = [{"reviews": [review(relation="new_condition", match=old["id"])]}]
                self.assertIsNotNone(s.next_action(self.adapter.capture()))
                self.assertEqual(len(s.explorer.client.calls), 2)
                self.assertEqual(s.explorer.client.calls[1].format_attempt, 1)
                self.assertIn("history step IDs", s.explorer.client.calls[1].system)
                self.assertEqual(len(s.detector.client.calls), 1)
                self.assertEqual(len(s.task_reviews), 1)
                self.assertEqual(s.target["test_intent"]["related_task_ids"], [old["id"]])
                self.assertEqual(self.adapter.executions, [])

    def test_single_top_level_intent_is_normalized_before_review(self):
        value = decision(targets=[semantic_target()])
        intent = value["new_targets"][0].pop("test_intent")
        value["test_intent"] = intent
        s = self.make([value], [{"reviews": [review()]}])
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.target["test_intent"], intent)
        self.assertEqual(len(s.explorer.client.calls), 1)
        self.assertIn("Put test_intent INSIDE", s.explorer.client.calls[0].system)
        self.assertIn("Explorer semantic intent normalized",
                      (s.explorer.log_path).read_text(encoding="utf-8"))

    def test_top_level_intent_with_multiple_targets_retries_without_admission(self):
        bad = decision(targets=[semantic_target("one"), semantic_target("two")])
        intent = bad["new_targets"][0].pop("test_intent")
        bad["new_targets"][1].pop("test_intent")
        bad["test_intent"] = intent
        corrected = decision(targets=[semantic_target("one")])
        s = self.make([bad, corrected], [{"reviews": [review()]}])
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(len(s.explorer.client.calls), 2)
        self.assertEqual(s.explorer.client.calls[1].format_attempt, 1)
        self.assertIn("not at the top level", s.explorer.client.calls[1].system)
        self.assertEqual(len(s.graph.targets), 1)
        self.assertEqual(len(s.detector.client.calls), 1)
        self.assertEqual(self.adapter.executions, [])

    def test_invalid_action_fields_retry_before_device_execution(self):
        for action_type in ("wait", "keyboard_enter"):
            with self.subTest(action_type=action_type):
                bad = decision(action={"action_type": action_type, "element_id": 0},
                               targets=[semantic_target()])
                good = decision(action={"action_type": action_type},
                                targets=[semantic_target()])
                s = self.make([bad, good], [{"reviews": [review()]}])
                prepared = s.next_action(self.adapter.capture())
                self.assertIsNotNone(prepared)
                self.assertEqual(prepared, {"action_type": action_type})
                self.assertEqual(len(s.explorer.client.calls), 2)
                self.assertIn("Unexpected fields for this action type",
                              s.explorer.client.calls[1].system)
                self.assertEqual(self.adapter.executions, [])

    def test_covered_subset_of_verified_task_is_rejected(self):
        old = semantic_target("recipe search", ["recipes list visible"],
                              ["matching recipe shown", "nonmatching recipe hidden"])
        new = semantic_target("repeat search subset", ["recipes list visible"],
                              ["matching recipe shown"])
        s = self.make([decision(targets=[new])])
        registered = self.seed(s, old)
        row = review(relation="covered_subset", match=registered["id"])
        row["condition_matches"] = [{"index": 0, "existing_key":
                                     registered["task_identity"]["condition_keys"][0]}]
        row["verification_matches"] = [{"index": 0, "existing_key":
                                        registered["task_identity"]["verification_keys"][0]}]
        s.detector.client.values = [{"reviews": [row]}]
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.graph.last_admissions[0]["reason"], "already_verified_subset")
        self.assertEqual(len(s.graph.targets), 1)
        self.assertEqual(len(s.detector.client.calls), 1)
        self.assertEqual(self.adapter.executions, [])

    def test_exhausted_invalid_task_references_never_reach_review_or_device(self):
        bad = semantic_target()
        bad["test_intent"]["related_task_ids"] = ["invented"]
        s = self.make([decision(targets=[bad])] * 4)
        with self.assertRaises(ModelError):
            s.next_action(self.adapter.capture())
        self.assertEqual(len(s.explorer.client.calls), 4)
        self.assertEqual(s.detector.client.calls, [])
        self.assertEqual(s.task_reviews, [])
        self.assertEqual(s.graph.targets, {})
        self.assertIsNone(s.pending)

    def test_create_and_update_do_not_force_delete_or_format_retry(self):
        first = decision(targets=[semantic_target("open about", entity="about", operation="navigate")])
        s = self.make([first])
        self.seed(s, semantic_target("read recipe", operation="read"))
        self.seed(s, semantic_target("create recipe", operation="create"))
        self.seed(s, semantic_target("update recipe", operation="update"))
        s.detector.client.values = [{"reviews": [review()]}]
        with patch("dual_agent_explore.engine.generation_guidance", return_value={
                "required_next": {"entity": "recipe", "operation": "delete"}}):
            self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.target["test_intent"]["operation"], "navigate")
        self.assertEqual(len(s.explorer.client.calls), 1)
        self.assertEqual(s.explorer.client.calls[0].format_attempt, 0)
        self.assertEqual(len(s.detector.client.calls), 1)
        self.assertEqual(self.adapter.executions, [])

    def test_supported_candidates_across_capabilities_are_admitted_without_operation_quota(self):
        for goal, entity, operation in (
                ("read an article", "article", "read"),
                ("start playback and observe its state", "player", "navigate"),
                ("delete a test-created bookmark and verify removal", "bookmark", "delete")):
            with self.subTest(entity=entity):
                candidate = semantic_target(goal, entity=entity, operation=operation)
                s = self.make([decision(targets=[candidate])])
                s.detector.client.values = [{"reviews": [review()]}]
                self.assertIsNotNone(s.next_action(self.adapter.capture()))
                self.assertEqual(s.target["goal"], goal)
                self.assertEqual(len(s.explorer.client.calls), 1)
                self.assertEqual(self.adapter.executions, [])

    def test_reflection_ablation_uses_legacy_summary_without_extra_fields(self):
        s = self.make()
        self.config.task_memory.local_reflection = False
        # A new session takes a frozen effective setting from configuration.
        s = self.session([], [])
        t = self.seed(s, status="running", verdict="inconclusive")
        s.target = t
        s.finish_target("blocked", "missing data")
        self.assertNotIn("testing_reflection", t)
        self.assertEqual(s.explorer.client.calls, [])

    def test_two_readiness_lines_can_alias_one_combined_condition(self):
        old = semantic_target("drawer", ["list with toolbar"], ["drawer visible"])
        new = semantic_target("navigation panel", ["list open", "drawer action available"], ["panel visible"])
        s = self.make([decision(targets=[new])])
        registered = self.seed(s, old)
        row = review(relation="duplicate", match=registered["id"], source=registered["task_identity"])
        row["condition_matches"].append({"index": 1, "existing_key": "list with toolbar"})
        s.detector.client.values = [{"reviews": [row]}]
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.graph.last_admissions[0]["reason"], "already_verified")

    def test_rejected_first_action_is_not_rebound_to_accepted_second(self):
        first, second = semantic_target("duplicate"), semantic_target("new task")
        s = self.make([decision(targets=[first, second])])
        old = self.seed(s)
        rows = [review(relation="duplicate", match=old["id"], source=old["task_identity"]), review(1)]
        s.detector.client.values = [{"reviews": rows}]
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertIsNone(s.pending)
        self.assertIsNone(s.target)
        self.assertEqual([t["goal"] for t in s.graph.targets.values() if t["status"] == "pending"], ["new task"])

    def test_alias_retry_uses_same_test_id_and_keeps_attempt_limits(self):
        new = semantic_target("rephrased retry")
        s = self.make([decision(targets=[new])])
        old = self.seed(s, status="blocked", verdict="inconclusive")
        new.update(retry_of=old["id"], retry_reason="required data now visible")
        row = review(relation="retry", match=old["id"], source=old["task_identity"])
        s.detector.client.values = [{"reviews": [row]}]
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.target["test_id"], old["test_id"])
        self.assertEqual(s.target["goal"], "rephrased retry")
        s.target.update(status="incomplete", verdict="inconclusive")
        latest = s.target
        s.target = s.pending = None
        third = semantic_target("third attempt")
        third.update(retry_of=latest["id"], retry_reason="another plan")
        s.explorer.client.values = [decision(targets=[third])]
        s.detector.client.values = [{"reviews": [review(relation="retry", match=latest["id"], source=latest["task_identity"])]}]
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.graph.last_admissions[0]["reason"], "attempt_limit")

    def test_exact_rejection_needs_no_extra_review_and_exact_mode_stays_compatible(self):
        value = semantic_target()
        s = self.make([decision(targets=[value])])
        self.seed(s, value)
        self.assertIsNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.detector.client.calls, [])
        self.assertEqual(s.budget.requests, 1)
        self.config.task_memory.mode = "exact"
        legacy = self.session([decision(targets=[target()])], [])
        self.assertIsNotNone(legacy.next_action(self.adapter.capture()))
        self.assertIsNone(legacy.task_index)

    def test_bad_review_or_budget_prevents_execution_and_is_saved(self):
        for error in (ModelError("review unavailable"), BudgetExhausted("budget exhausted")):
            with self.subTest(error=type(error).__name__):
                s = self.make([decision(targets=[semantic_target()])], [error])
                with self.assertRaises(type(error)):
                    s.next_action(self.adapter.capture())
                self.assertIsNone(s.pending)
                self.assertEqual(s.graph.targets, {})
                self.assertEqual(s.task_reviews[-1]["status"], "error")
                self.assertEqual(s.pending_work[-1]["stage"], "task_review")
                self.assertTrue((s.run_dir / "task_reviews.json").is_file())

    def test_deadline_after_review_never_admits_or_prepares_action(self):
        s = self.make([decision(targets=[semantic_target()])])
        def late_review(context):
            s.budget.deadline = 0
            return {"reviews": [review()]}
        s.detector.review_tasks = late_review
        with self.assertRaises(BudgetExhausted):
            s.next_action(self.adapter.capture())
        self.assertEqual(s.graph.targets, {})
        self.assertIsNone(s.pending)

    def test_context_overflow_or_unknown_explicit_id_never_calls_reviewer(self):
        for overflow in (True, False):
            s = self.make()
            value = semantic_target()
            if overflow:
                self.config.task_memory.review_max_chars = 256
                value["preconditions"] = ["boundary " * 200]
                value["task_identity"]["condition_keys"] = ["long"]
            else:
                value["test_intent"]["related_task_ids"] = ["unknown"]
            s.explorer.client.values = [decision(targets=[value])]
            with self.assertRaises(ModelError):
                if overflow:
                    s.next_action(self.adapter.capture())
                else:
                    # Defense in depth also protects direct admission callers;
                    # generated references now get format retries in Explorer.
                    s._admit_candidates([value], self.adapter.capture(), "D-direct")
            self.assertEqual(s.detector.client.calls, [])
            self.assertIsNone(s.pending)

    def test_reflection_reuses_summary_and_facts_cannot_be_generated(self):
        memory = Mock()
        memory.recall.return_value = []
        memory.last_recall = {}
        summary = {"state_summary": {}, "experiences": [], "testing_reflection": {
            "open_questions": ["restart persistence?"], "suggested_tests": ["reopen"],
            "avoid_repeats": ["ordinary rename"], "verified_facts": ["invented success"]}}
        s = self.make([decision(targets=[semantic_target()]), decision(kind="complete"), summary],
                      [{"reviews": [review()]}, detection(1), detection(1, "pass")], memory=memory)
        before = self.adapter.capture()
        action = s.next_action(before)
        self.adapter.execute(action, before)
        s.after_action(self.adapter.capture())
        self.assertIsNone(s.next_action(self.adapter.capture()))
        done = next(iter(s.graph.targets.values()))
        reflection = done["testing_reflection"]
        self.assertEqual(reflection["verified_facts"][0]["point"], "saved item appears")
        self.assertNotIn("invented success", json.dumps(reflection))
        self.assertTrue(reflection["unverified_suggestions"])
        self.assertEqual([x.purpose for x in s.explorer.client.calls], ["decision", "decision", "summary"])
        self.assertNotIn("testing_reflection", memory.ingest.call_args.args[0])

    def test_failure_reflection_has_no_facts_or_extra_summary_call(self):
        s = self.make()
        t = self.seed(s, status="running", verdict="inconclusive")
        s.target = t
        s.finish_target("blocked", "missing data")
        self.assertEqual(t["testing_reflection"]["verified_facts"], [])
        self.assertEqual(t["testing_reflection"]["open_questions"], t["verification_points"])
        self.assertEqual(s.explorer.client.calls, [])

    def test_normal_and_exception_finalization_close_only_own_index(self):
        for broken in (False, True):
            s = self.make()
            s.task_index.client = Mock()
            s.task_index.collection = Mock()
            client, name = s.task_index.client, s.task_index.name
            if broken:
                with patch.object(s, "_finalize", side_effect=RuntimeError("disk error")):
                    with self.assertRaises(RuntimeError):
                        s.finalize()
            else:
                s.finalize()
                self.assertTrue(s.result["task_index_cleanup"]["closed"])
                s.finalize()
            client.delete_collection.assert_called_once_with(name)
            self.assertTrue(s.task_index.closed)
            self.assertTrue((s.run_dir / "config.json").exists())

    def test_cleanup_failure_is_logged_without_changing_run_result(self):
        s = self.make()
        s.task_index.collection = Mock()
        s.task_index.client = Mock()
        s.task_index.client.delete_collection.side_effect = RuntimeError("cleanup failure")
        result = s.finalize("interrupted")
        self.assertEqual(result["stop_reason"], "interrupted")
        self.assertIn("cleanup failure", result["task_index_cleanup"]["error"])

    def test_fixed_task_bypasses_semantic_generation(self):
        s = self.make([decision()], [], task="specified benchmark")
        self.assertIsNone(s.task_index)
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.detector.client.calls, [])


class RetrievalAndValidationTests(unittest.TestCase):
    def test_historical_intent_does_not_require_entity_or_operation(self):
        value = semantic_target()
        value["test_intent"].pop("entity")
        value["test_intent"].pop("operation")
        validate_intent(value)
        # Newer artifact metadata remains optional and does not gate admission.
        value["test_intent"].update(entity="", operation="write")
        validate_intent(value)

    def test_retrieval_ignores_generation_budget_and_uses_latest_ledger_state(self):
        graph = ExplorationGraph()
        observation = SimpleNamespace(elements=[], page_id="p", activity="app/Main")
        graph.pages["p"] = {"activity": "app/Main", "entries": {}}
        for i in range(20):
            v = semantic_target("recipe task " + str(i))
            v["entry"] = None
            graph.add_targets([v], observation)
        ledger = graph.ledger
        old = next(iter(graph.targets.values()))
        index = TaskIndex()
        index.initialized = True
        index.diagnostic["backend"] = "lexical"
        query = semantic_target("recipe task 0")
        query["test_intent"]["related_task_ids"] = [old["id"]]
        self.assertLess(ledger.context(observation, 256)["included_count"], 20)
        context = index.context({0: query}, ledger, "D1")
        self.assertIn(old["id"], [r["id"] for r in context["related_tests"]])
        self.assertEqual(context["valid_keys"][old["id"]]["condition_keys"],
                         old["task_identity"]["condition_keys"])
        self.assertEqual(context["valid_keys"][old["id"]]["verification_keys"],
                         old["task_identity"]["verification_keys"])
        old.update(status="completed", verdict="pass", attempts=1)
        context = index.context({0: query}, ledger, "D2")
        self.assertEqual(next(r for r in context["related_tests"] if r["id"] == old["id"])["verdict"], "pass")
        self.assertLessEqual(len(json.dumps(context, ensure_ascii=False)), 24000)
        for mode in ("original", "readable"):
            projected, _ = project(context, "task_review", InputSettings(mode=mode))
            self.assertEqual(projected, context)

    def test_chunking_keeps_tail_and_never_exceeds_token_limit(self):
        class Tokenizer:
            def encode(self, text, add_special_tokens=False):
                return SimpleNamespace(ids=list(range(len(text))), offsets=[(i, i+1) for i in range(len(text))])
        index = TaskIndex(tokenizer=Tokenizer(), max_tokens=12)
        text = "normal condition " * 20 + "boundary=-1,EMPTY"
        chunks = index.chunks(text)
        self.assertEqual("".join(chunks), text)
        self.assertTrue(all(len(c) <= 10 for c in chunks))
        self.assertTrue("".join(chunks).endswith("boundary=-1,EMPTY"))

    def test_missing_embedding_cache_falls_back_without_downloading(self):
        from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2
        index = TaskIndex()
        with patch.object(ONNXMiniLM_L6_V2, "DOWNLOAD_PATH", "Z:/codex-nonexistent-embedding-cache"):
            index._initialize()
        self.assertEqual(index.diagnostic["backend"], "lexical")
        self.assertIn("downloads disabled", index.diagnostic["error"])
        index.close()

    def test_review_rejects_unknown_ids_incomplete_mappings_and_forward_aliases(self):
        old, new = semantic_target("old", ["normal"]), semantic_target("new", ["normal"])
        old.update(id="T01", status="completed", verdict="pass")
        context = {"candidates": [{"candidate_index": 0, "target": new}], "related_tests": [old]}
        good = review(relation="duplicate", match="T01", source=old["task_identity"])
        self.assertEqual(validate_reviews({"reviews": [good]}, context)["reviews"], [good])
        bad_key = copy.deepcopy(good)
        bad_key["condition_matches"][0]["existing_key"] = "not_supplied"
        with self.assertRaisesRegex(ModelError, "not supplied"):
            validate_reviews({"reviews": [bad_key]}, context)
        for update in ({"matched_task_id": "unknown"}, {"condition_matches": []},
                       {"verification_matches": []}, {"matched_candidate_index": 1},
                       {"relation": "uncertain"}, {"candidate_index": True}):
            with self.subTest(update=update), self.assertRaises(ModelError):
                validate_reviews({"reviews": [good | update]}, context)

    def test_covered_subset_requires_verified_task_and_all_candidate_mappings(self):
        old, new = semantic_target("old", ["normal"]), semantic_target("new", ["normal"])
        old.update(id="T01", status="incomplete", verdict="inconclusive")
        context = {"candidates": [{"candidate_index": 0, "target": new}],
                   "related_tests": [old]}
        row = review(relation="covered_subset", match="T01", source=old["task_identity"])
        with self.assertRaises(ModelError):
            validate_reviews({"reviews": [row]}, context)
        old.update(status="completed", verdict="pass")
        row["verification_matches"] = []
        with self.assertRaises(ModelError):
            validate_reviews({"reviews": [row]}, context)

    def test_semantic_settings_validate_and_legacy_defaults_remain_exact(self):
        self.assertEqual(TaskMemorySettings().mode, "exact")
        for fields in ({"mode": "unknown"}, {"review_max_chars": 255},
                       {"review_max_chars": True}, {"local_reflection": "yes"}):
            with self.assertRaises(ValueError):
                TaskMemorySettings(**fields)


if __name__ == "__main__":
    unittest.main()
