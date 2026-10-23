"""11:03 restoration: autonomous goals, UI data operations, evidence-based verdicts."""
import copy
import json
import unittest
from unittest.mock import patch

from dual_agent_explore.agents import DATA_OPERATION_RULES, DIVERSITY_RULES
from dual_agent_explore.config import InputSettings, TaskMemorySettings
from dual_agent_explore.input_projection import project
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import decision, target, detection
from dual_agent_explore.tests.test_semantic_tasks import semantic_target, review


class RestoredDiscoveryTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def test_autonomous_generation_needs_no_focus_or_operation_fields_in_both_modes(self):
        for mode in ("original", "readable"):
            with self.subTest(mode=mode):
                self.config.input = InputSettings(mode=mode)
                self.config.task_memory = TaskMemorySettings(mode="semantic", recovery_enabled=False)
                value = semantic_target("inspect an independent capability")
                value["test_intent"].pop("entity")
                value["test_intent"].pop("operation")
                s = self.session([decision(targets=[value])], [{"reviews": [review()]}])
                s.task_index.initialized = True
                s.task_index.diagnostic["backend"] = "lexical"
                self.assertIsNotNone(s.next_action(self.adapter.capture()))
                self.assertEqual(s.budget.requests, 2)
                request = s.explorer.client.calls[0]
                context = json.loads(request.text)
                self.assertNotIn("coverage_focus", context)
                self.assertNotIn("coverage_focus", s.target)
                self.assertNotIn("focus_disposition", request.system)
                self.assertNotIn("workflow_coverage", context["coverage_guidance"])
                self.assertIn(DIVERSITY_RULES, request.system)

    def test_data_permission_reaches_generation_execution_and_custom_systems(self):
        for mode in ("original", "readable"):
            for custom in (False, True):
                with self.subTest(mode=mode, custom=custom), patch(
                    "dual_agent_explore.agents.load_prompt",
                    side_effect=lambda name, default: "Custom system" if custom and name == "explorer" else default,
                ):
                    self.config.input = InputSettings(mode=mode)
                    s = self.session([decision(targets=[target()]), decision()], [detection(1)])
                    before = self.adapter.capture()
                    action = s.next_action(before)
                    self.adapter.execute(action, before)
                    s.after_action(self.adapter.capture())
                    s.next_action(self.adapter.capture())
                    for request in s.explorer.client.calls:
                        self.assertEqual(request.system.count(DATA_OPERATION_RULES), 1)
                        self.assertNotIn("After creating or editing data, consider", request.system)
                        self.assertNotIn("required sequence or checklist", request.system)
                    self.assertEqual(self.adapter.restores, 0)

    def test_deletion_is_admitted_without_an_operation_quota(self):
        value = target("Delete the selected experimental record")
        value["preconditions"] = ["The exact record is visible and no pending test needs it"]
        value["task_identity"]["condition_keys"] = ["record_available_without_dependencies"]
        value["test_design"]["evidence_contract"]["baseline"] = ["The record is present"]
        s = self.session([decision(targets=[value])], [])
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        self.assertEqual(s.target["goal"], value["goal"])
        self.assertEqual(len(s.explorer.client.calls), 1)

    def test_actual_business_evidence_can_complete_despite_a_different_historical_page_id(self):
        s = self.session([decision(), decision(kind="complete")], [detection(1), detection(1, "pass")])
        observation = self.adapter.capture()
        s.graph.observe(observation)
        tid = s.graph.add_targets([target()], observation)[0]
        task = s.graph.targets[tid]
        task.update(page="old-layout", coverage_focus={"page": "other-old-layout", "entry": "legacy"})
        self.adapter.execute(s.next_action(observation), observation)
        s.after_action(self.adapter.capture())
        self.assertTrue(s.navigating)
        s.next_action(self.adapter.capture())
        self.assertEqual((task["status"], task["verdict"]), ("completed", "pass"))
        self.assertNotEqual(task["end_reason"], "Target page not reached")

    def test_model_completion_without_business_evidence_remains_incomplete(self):
        s = self.session([decision(targets=[target()]), decision(kind="complete")],
                         [detection(1), detection(1)])
        observation = self.adapter.capture()
        self.adapter.execute(s.next_action(observation), observation)
        s.after_action(self.adapter.capture())
        s.next_action(self.adapter.capture())
        task = next(iter(s.graph.targets.values()))
        self.assertEqual((task["status"], task["verdict"]), ("incomplete", "inconclusive"))

    def test_navigation_reference_uses_recent_edges_without_forced_destination(self):
        s = self.session([decision()], [])
        observation = self.adapter.capture()
        s.graph.observe(observation)
        tid = s.graph.add_targets([target()], observation)[0]
        s.graph.targets[tid]["page"] = "historical-page"
        s.graph.edges = [{"source": str(i), "target": str(i + 1), "action": {"action_type": "navigate_back"},
                          "locator": None, "evidence_step": i, "success": True} for i in range(25)]
        s.next_action(observation)
        context = json.loads(s.explorer.client.calls[0].text)
        self.assertEqual([e["evidence_step"] for e in context["navigation_reference"]], list(range(5, 25)))

    def test_historical_locator_registration_does_not_add_new_entry_identity(self):
        s = self.session([], [])
        observation = self.adapter.capture()
        observation.elements.append(dict(observation.elements[0], id=1, bounds=[40, 20, 60, 40]))
        s.graph.observe(observation)
        self.assertEqual(list(s.graph.pages[observation.page_id]["entries"]), ["save"])
        self.assertNotIn("entry_key", observation.elements[0])
        self.assertNotIn("entry_label", observation.elements[0])

    def test_newer_artifact_fields_do_not_enter_readable_task_input(self):
        task = target() | {"coverage_focus": {"page": "obsolete"}}
        context = {"current_target": task, "navigating": False}
        before = copy.deepcopy(context)
        value, _ = project(context, "decision", InputSettings(mode="readable"))
        self.assertNotIn("coverage_focus", value["current_target"])
        self.assertEqual(context, before)

    def test_fixed_task_still_has_no_autonomous_generation_contract(self):
        s = self.session([decision()], [], task="specified workflow")
        self.assertIsNotNone(s.next_action(self.adapter.capture()))
        context = json.loads(s.explorer.client.calls[0].text)
        self.assertFalse(context["allow_new_targets"])
        self.assertNotIn("coverage_guidance", context)


if __name__ == "__main__":
    unittest.main()
