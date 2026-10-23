"""Broad discovery, fair entry hints, and explicit software-test design contracts."""
import copy
import json
import unittest
from unittest.mock import patch

from dual_agent_explore.agents import DIVERSITY_RULES, TEST_DESIGN_RULES, ORACLE_RULES, validate_targets
from dual_agent_explore.config import InputSettings
from dual_agent_explore.exploration_policy import (generation_guidance, coverage_statistics,
                                                   workflow_coverage)
from dual_agent_explore.input_projection import project
from dual_agent_explore.models import ModelError
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import target, decision, detection


class ExplorationPolicyTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def seed(self, session, value=None, status="completed", verdict="pass", page=None):
        observation = self.adapter.capture()
        if page is not None:
            observation.page_id = page
        session.graph.observe(observation)
        tid = session.graph.add_targets([value or target()], observation)[0]
        result = session.graph.targets[tid]
        result.update(status=status, verdict=verdict, attempts=0 if status == "pending" else 1)
        return result

    def workflow_target(self, goal, entity, operation):
        value = target(goal)
        value["test_intent"] = {"kind": "business", "entity": entity, "operation": operation}
        return value

    def test_breadth_priority_is_continuous_and_not_a_fixed_depth_cycle(self):
        s = self.session([], [])
        for i in range(8):
            self.seed(s, target("search", preconditions=["query class " + str(i)]))
            guidance = generation_guidance(s.graph)
            self.assertEqual(guidance["policy"], "breadth_first")
            self.assertNotIn("cycle", guidance)
        concentrated = guidance["business_coverage"][0]
        self.assertEqual(concentrated["business_key"], "search")
        self.assertEqual(concentrated["attempts"], 8)
        self.assertEqual(concentrated["verified_tests"], 8)

    def test_queue_prefers_untested_business_over_a_local_variant(self):
        s = self.session([decision()], [])
        self.seed(s, target("search", preconditions=["positive"]), status="completed")
        variant = self.seed(s, target("search", preconditions=["negative"]), status="pending")
        settings = target("settings", entry=None)
        settings["test_design"]["method"] = "exploratory"
        new = self.seed(s, settings, status="pending", page="settings-entry")
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertIs(s.target, new)
        self.assertEqual(variant["status"], "pending")
        self.assertTrue(s.navigating)

    def test_core_business_precedes_entry_discovery(self):
        s = self.session([decision()], [])
        entry = target("about", entry=None)
        entry["test_intent"] = {"kind": "entry", "entity": "about", "operation": "navigate"}
        entry["test_design"]["method"] = "exploratory"
        core = target("edit recipe")
        core["test_intent"] = {"kind": "business", "entity": "recipe", "operation": "update"}
        core["test_design"]["method"] = "state_transition"
        self.seed(s, entry, status="pending")
        self.seed(s, core, status="pending")
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.target["goal"], "edit recipe")

    def test_operation_labels_do_not_override_discovery_order(self):
        s = self.session([decision()], [])
        navigation = self.workflow_target("about", "about", "navigate")
        write = self.workflow_target("update recipe", "recipe", "update")
        self.seed(s, navigation, status="pending")
        self.seed(s, write, status="pending")
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.target["goal"], "about")

    def test_create_and_update_record_coverage_without_requiring_delete(self):
        s = self.session([], [])
        self.seed(s, self.workflow_target("read recipe", "recipe", "read"))
        self.seed(s, self.workflow_target("create recipe", "recipe", "create"))
        self.seed(s, self.workflow_target("update recipe", "recipe", "update"))
        workflow = workflow_coverage(s.graph)
        self.assertIsNone(workflow["required_next"])
        self.assertIsNone(workflow["recommended_operation"])
        self.assertEqual(set(workflow["entities"]["recipe"]["operations"]), {"read", "create", "update"})

    def test_registered_delete_is_not_reported_as_verified(self):
        s = self.session([], [])
        self.seed(s, self.workflow_target("create recipe", "recipe", "create"))
        self.seed(s, self.workflow_target("update recipe", "recipe", "update"))
        self.seed(s, self.workflow_target("delete recipe", "recipe", "delete"), status="pending")
        self.assertIsNone(workflow_coverage(s.graph)["required_next"])
        self.assertEqual(workflow_coverage(s.graph)["entities"]["recipe"]["operations"]["delete"]["status"],
                         "registered")

    def test_recent_operations_do_not_require_missing_navigation(self):
        s = self.session([], [])
        for i, operation in enumerate(("read", "read", "read", "read", "read", "update")):
            self.seed(s, self.workflow_target("task " + str(i), "recipe", operation))
        workflow = workflow_coverage(s.graph)
        self.assertIsNone(workflow["required_next"])
        self.assertEqual(workflow["recent_operations"], ["update"] + ["read"] * 5)

    def test_read_only_surfaces_do_not_require_a_write(self):
        s = self.session([], [])
        for i in range(6):
            self.seed(s, self.workflow_target("page " + str(i), "navigation", "navigate"))
        workflow = workflow_coverage(s.graph)
        self.assertIsNone(workflow["required_next"])
        self.assertIsNone(workflow["recommended_operation"])
        self.assertEqual(workflow["recent_operations"], ["navigate"] * 6)
        self.assertEqual(set(workflow["entities"]["navigation"]["operations"]), {"navigate"})

    def test_elapsed_task_count_does_not_force_deletion(self):
        s = self.session([], [])
        self.seed(s, self.workflow_target("create recipe", "recipe", "create"))
        for i in range(6):
            self.seed(s, self.workflow_target("other task " + str(i), "other", "read"))
        workflow = workflow_coverage(s.graph)
        self.assertIsNone(workflow["required_next"])

    def test_only_available_deeper_test_remains_executable(self):
        s = self.session([decision()], [])
        self.seed(s, target("search", preconditions=["positive"]))
        deeper = self.seed(s, target("search", preconditions=["empty query"]), status="pending")
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertIs(s.target, deeper)

    def test_original_first_candidates_action_is_not_rebound_to_breadth_candidate(self):
        s = self.session([decision(targets=[target("search", preconditions=["negative"]), target("settings")])], [])
        self.seed(s, target("search", preconditions=["positive"]))
        s.next_action(self.adapter.capture())
        self.assertEqual(s.target["goal"], "search")
        self.assertEqual(next(t for t in s.graph.targets.values() if t["goal"] == "settings")["status"], "pending")

    def test_counts_do_not_treat_queued_or_inconclusive_tests_as_verified(self):
        s = self.session([], [])
        self.seed(s, target("completed"))
        self.seed(s, target("queued"), status="pending", verdict="inconclusive")
        self.seed(s, target("uncertain"), status="incomplete", verdict="inconclusive")
        stats = coverage_statistics(s.graph)
        self.assertEqual((stats["registered_businesses"], stats["attempted_businesses"], stats["verified_businesses"]), (3, 2, 1))
        self.assertEqual(stats["test_methods"], {"use_case": 2})
        self.assertIn("unknown", stats["coverage_note"])

    def test_same_test_recovery_does_not_inflate_unique_business_or_test_coverage(self):
        s = self.session([], [])
        source = self.seed(s, status="incomplete", verdict="inconclusive")
        value = target() | {"retry_of": source["id"], "retry_reason": "Obtain a distinct comparison"}
        recovered = self.seed(s, value)
        recovered["recovery_of"] = source["id"]
        stats = coverage_statistics(s.graph)
        self.assertEqual(stats["registered_businesses"], 1)
        self.assertEqual(stats["business_coverage"][0], {
            "business_key": "create and save", "registered_tests": 1, "attempted_tests": 1,
            "verified_tests": 1, "attempts": 2})

    def add_page(self, graph, page, count=1):
        observation = self.adapter.capture()
        observation.page_id = page
        observation.elements = [dict(observation.elements[0], id=i, text=page + " control " + str(i),
                                     locator_key=page + "-" + str(i)) for i in range(count)]
        graph.observe(observation)
        graph.pages[page]["description"] = "Capabilities of " + page
        return observation

    def test_frontier_includes_later_page_instead_of_only_first_thirty_old_controls(self):
        s = self.session([], [])
        self.add_page(s.graph, "old", 45)
        self.add_page(s.graph, "later")
        current = self.add_page(s.graph, "current")
        frontier = s.graph.generation_frontier(current.page_id)
        self.assertEqual({v["page"] for v in frontier}, {"old", "later", "current"})
        self.assertEqual(frontier[0]["page"], "current")
        self.assertEqual(len(frontier), 30)
        self.assertTrue(all("activity" in v and "description" in v for v in frontier))

    def test_frontier_rotates_pages_and_controls_without_altering_full_scope(self):
        s = self.session([], [])
        self.add_page(s.graph, "large", 50)
        for i in range(35):
            self.add_page(s.graph, "page" + str(i))
        original = copy.deepcopy(s.graph.uncovered())
        included = set()
        for offset in range(36):
            entries = s.graph.generation_frontier("large", limit=5, offset=offset)
            included.update(e["page"] for e in entries)
        self.assertEqual(included, set(s.graph.pages))
        self.assertEqual(s.graph.uncovered(), original)

    def test_used_control_patterns_are_removed_from_breadth_hints(self):
        s = self.session([], [])
        first = self.add_page(s.graph, "first")
        second = self.add_page(s.graph, "second")
        # The same toolbar action is present in two observed state variants.
        for observation in (first, second):
            element = observation.elements[0]
            element.update(resource_id="app:id/drawer", text="", content_description="Open navigation")
            s.graph.pages[observation.page_id]["entries"][element["locator_key"]]["locator"].update(element)
        self.assertEqual(len(s.graph.generation_frontier("first")), 1)
        s.graph.transfer(first, second, {"action_type": "click"}, 1, True, first.elements[0])
        self.assertEqual(s.graph.generation_frontier("second"), [])
        self.assertEqual(len(s.graph.uncovered()), 2)  # Navigation did not prove feature coverage.

    def test_historical_blank_control_patterns_are_collapsed_in_hints(self):
        s = self.session([], [])
        observation = self.add_page(s.graph, "cards", 40)
        for element in observation.elements:
            element.update(text="", class_name="androidx.cardview.widget.CardView")
            s.graph.pages["cards"]["entries"][element["locator_key"]]["locator"].update(element)
        self.add_page(s.graph, "settings")
        frontier = s.graph.generation_frontier("cards")
        self.assertEqual(len(frontier), 2)
        self.assertEqual({v["page"] for v in frontier}, {"cards", "settings"})

    def test_generation_guidance_survives_projection_and_custom_prompts_in_both_modes(self):
        for mode in ("original", "readable"):
            with self.subTest(mode=mode), patch("dual_agent_explore.agents.load_prompt",
                                               side_effect=lambda name, default: "Custom" if name == "explorer" else default):
                self.config.input = InputSettings(mode=mode)
                s = self.session([decision(targets=[target()]), decision()], [detection(1)])
                observation = self.adapter.capture()
                action = s.next_action(observation)
                first = s.explorer.client.calls[0]
                supplied = json.loads(first.text)
                self.assertEqual(supplied["coverage_guidance"]["policy"], "breadth_first")
                self.assertIn("Custom", first.system)
                self.assertIn(DIVERSITY_RULES, first.system)
                self.assertIn(TEST_DESIGN_RULES, first.system)
                self.adapter.execute(action, observation)
                s.after_action(self.adapter.capture())
                s.next_action(self.adapter.capture())
                execution = s.explorer.client.calls[-1]
                current = json.loads(execution.text)["current_target"]
                self.assertEqual(current["test_design"], target()["test_design"])
                self.assertNotIn(DIVERSITY_RULES, execution.system)
                self.assertNotIn(TEST_DESIGN_RULES, execution.system)
                self.assertIn(ORACLE_RULES, s.detector.client.calls[0].system)

    def test_generation_guidance_is_not_silently_deleted_when_soft_budget_overflows(self):
        s = self.session([], [])
        self.seed(s)
        guidance = generation_guidance(s.graph)
        context = {"allow_new_targets": True, "coverage_guidance": guidance}
        value, _ = project(context, "decision", InputSettings(decision_max_chars=256))
        self.assertEqual(value["coverage_guidance"], guidance)
        value["coverage_guidance"]["business_coverage"].clear()
        self.assertTrue(guidance["business_coverage"])

    def test_generation_requires_an_explicit_supported_test_design_before_admission(self):
        invalid = target()
        invalid.pop("test_design")
        s = self.session([decision(targets=[invalid]), decision(targets=[target()])], [])
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(len(s.explorer.client.calls), 2)
        self.assertEqual(len(s.graph.targets), 1)
        self.assertEqual(s.explorer.client.calls[1].format_attempt, 1)

    def test_test_design_validates_cases_and_oracle_and_does_not_create_novelty(self):
        for update in ({"method": "random_clicks"}, {"rationale": " "}, {"coverage_items": []},
                       {"coverage_items": [1]}, {"oracle_basis": None}):
            with self.subTest(update=update):
                value = target()
                value["test_design"].update(update)
                with self.assertRaises(ModelError):
                    validate_targets([value], require_test_design=True)
        s = self.session([], [])
        self.seed(s)
        renamed = target()
        renamed["test_design"]["method"] = "state_transition"
        self.assertEqual(s.graph.add_targets([renamed], self.adapter.capture()), [])
        self.assertEqual(s.graph.last_admissions[0]["reason"], "already_verified")

    def test_state_transition_requires_a_baseline(self):
        value = target("scale servings")
        value["test_design"]["method"] = "state_transition"
        value["test_design"]["evidence_contract"]["baseline"] = []
        with self.assertRaisesRegex(ModelError, "baseline"):
            validate_targets([value], require_test_design=True)

    def test_old_records_without_design_remain_readable_and_fixed_tasks_do_not_get_discovery_policy(self):
        legacy = target()
        legacy.pop("test_design")
        validate_targets([legacy])
        s = self.session([decision()], [], task="specified task")
        s.next_action(self.adapter.capture())
        supplied = json.loads(s.explorer.client.calls[0].text)
        self.assertNotIn("coverage_guidance", supplied)
        self.assertNotIn(DIVERSITY_RULES, s.explorer.client.calls[0].system)


if __name__ == "__main__":
    unittest.main()
