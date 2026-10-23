import json
import unittest

from dual_agent_explore.agents import validate_targets
from dual_agent_explore.models import BudgetExhausted, ModelError, ModelFormatError
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import decision, detection, target


class TargetGroundingTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def dropdown(self):
        observation = self.adapter.capture()
        element = observation.elements[0]
        observation.elements = [dict(element, id=i, locator_key=f"entry-{i}") for i in range(7)]
        return observation

    def test_unsolicited_stale_targets_are_ignored_during_execution(self):
        observation = self.dropdown()
        stale = decision(action={"action_type": "click", "element_id": 5}, targets=[
            target("search recipes", entry=19), target("open recipe", entry=39)])
        session = self.session([stale], [detection(1)])
        session._observe(observation)
        current_id = session.graph.add_targets([target("filter recipes")], observation)[0]
        session._start_target(session.graph.targets[current_id])
        current = session.target

        action = session.next_action(observation)

        self.assertIs(session.target, current)
        self.assertEqual(current["status"], "running")
        self.assertEqual(len(session.graph.targets), 1)
        self.assertEqual(session.pending["locator"]["id"], 5)
        calls = session.explorer.client.calls
        self.assertEqual([request.format_attempt for request in calls], [0])
        self.assertFalse(json.loads(calls[0].text)["allow_new_targets"])
        self.assertEqual(self.adapter.executions, [])

        self.adapter.execute(action, observation)
        session.after_action(self.adapter.capture())
        self.assertEqual(len(self.adapter.executions), 1)
        self.assertEqual(session.trace[0]["detection_status"], "completed")
        self.assertIsNone(session.stop_reason)
        self.assertEqual(session.errors, [])
        log = session.explorer.log_path.read_text(encoding="utf-8")
        self.assertIn('"entry": 39', log)
        self.assertIn("generation_disabled", log)

    def test_exhausted_retries_do_not_partially_add_targets(self):
        observation = self.dropdown()
        # The valid first candidate must not be inserted before the second is checked.
        invalid = decision(targets=[target("valid candidate"), target("stale candidate", entry=39)])
        session = self.session([invalid] * 4, [])

        with self.assertRaisesRegex(ModelFormatError, r"new_targets\[1\].entry=39"):
            session.next_action(observation)

        self.assertEqual(len(session.explorer.client.calls), 4)
        self.assertEqual(session.graph.targets, {})
        self.assertTrue(all(not entry["target_ids"]
                            for entry in session.graph.pages[observation.page_id]["entries"].values()))
        self.assertIsNone(session.target)
        self.assertIsNone(session.pending)
        self.assertEqual(self.adapter.executions, [])

    def test_target_retries_respect_request_budget(self):
        self.config.limits.max_requests = 2
        session = self.session([decision(targets=[target(entry=19)])] * 4, [])

        with self.assertRaises(BudgetExhausted):
            session.next_action(self.dropdown())

        self.assertEqual(len(session.explorer.client.calls), 2)
        self.assertEqual(session.graph.targets, {})
        self.assertIsNone(session.pending)
        self.assertEqual(self.adapter.executions, [])

    def test_entry_types_bounds_and_empty_observation(self):
        observation = self.dropdown()
        for entry in (-1, 7, 19, 39, True, False, 1.0, "5", [], {}):
            with self.subTest(entry=entry), self.assertRaises(ModelError):
                validate_targets([target(entry=entry)], observation)
        for entry in (0, 6, None):
            with self.subTest(entry=entry):
                validate_targets([target(entry=entry)], observation)
        observation.elements = []
        validate_targets([target(entry=None)], observation)
        with self.assertRaisesRegex(ModelError, "valid element IDs: none"):
            validate_targets([target(entry=0)], observation)

    def test_valid_current_entries_need_no_retry(self):
        session = self.session([decision(targets=[target(entry=6)])], [])
        observation = self.dropdown()

        session.next_action(observation)

        self.assertEqual(len(session.explorer.client.calls), 1)
        self.assertEqual(session.target["entry_key"], observation.elements[6]["locator_key"])
        self.assertEqual(json.loads(session.explorer.client.calls[0].text)["decision_id"], "D000001")
