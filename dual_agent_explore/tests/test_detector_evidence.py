import copy
import json
import unittest

from dual_agent_explore.agents import DetectorAgent
from dual_agent_explore.models import ModelError
from dual_agent_explore.input_projection import resolve_snapshot, observation_view
from dual_agent_explore.tests import test_framework as fixtures
from dual_agent_explore.tests.test_framework import decision, detection, target


class DetectorEvidenceTests(unittest.TestCase):
    setUp = fixtures.FrameworkTests.setUp
    tearDown = fixtures.FrameworkTests.tearDown
    session = fixtures.FrameworkTests.session

    def test_ninth_step_keeps_first_step_evidence_and_retries_future_id(self):
        invalid = detection(10, "pass")
        corrected = detection(9, "pass")
        corrected["evidence_steps"] = [1, 9]
        corrected["checks"][0]["evidence_steps"] = [1, 9]
        session = self.session([decision(targets=[target()])] + [decision()] * 8,
                               [detection(i) for i in range(1, 9)] + [invalid, corrected])
        for _ in range(9):
            before = self.adapter.capture()
            action = session.next_action(before)
            self.adapter.execute(action, before)
            session.after_action(self.adapter.capture())

        self.assertIsNone(session.stop_reason)
        self.assertEqual(session.errors, [])
        self.assertEqual(session.pending_work, [])
        self.assertEqual(len(self.adapter.executions), 9)
        self.assertEqual(len(session.detector.client.calls), 10)
        self.assertTrue(all(step["detection_status"] == "completed" for step in session.trace))
        calls = session.detector.client.calls[-2:]
        self.assertEqual(calls[0].text, calls[1].text)
        self.assertEqual(calls[0].images, calls[1].images)
        self.assertIn("received [10]", calls[1].system)
        self.assertIn("available step IDs: [1, 2, 3, 4, 5, 6, 7, 8, 9]", calls[1].system)
        context = json.loads(calls[0].text)
        self.assertEqual([step["id"] for step in context["trajectory"]], list(range(1, 10)))
        early = context["trajectory"][0]
        self.assertEqual(resolve_snapshot(context, early["before"])["elements"][0]["text"], "Save")
        self.assertEqual(resolve_snapshot(context, early["after"])["page_id"], "1")
        self.assertEqual(early["action"], session.trace[0]["action"])
        self.assertNotIn("detection", early)
        self.assertNotIn("captured", early["before"])
        for received, original in zip(context["trajectory"], session.trace):
            for name in ("before", "after"):
                expected = json.loads(json.dumps(observation_view(original[name])))
                self.assertEqual(resolve_snapshot(context, received[name]), expected)
        self.assertIn("detection", session.trace[0])
        self.assertIn("captured", session.trace[0]["before"])
        self.assertEqual(session.trace[-1]["detection"]["evidence_steps"], [1, 9])

    def test_compaction_keeps_only_current_target_and_does_not_mutate_trace(self):
        session = self.session([], [])
        observation = self.adapter.capture()
        session._observe(observation)
        tid = session.graph.add_targets([target()], observation)[0]
        session._start_target(session.graph.targets[tid])
        session.trace = [{"id": 1, "target_id": "other-target"}] + [
            {"id": i, "target_id": tid, "action": {"action_type": "wait"},
             "before": observation.public(), "after": None if i == 2 else observation.public(),
             "execution_error": "missing observation" if i == 2 else None,
             "detection_status": "pending" if i == 2 else "completed"}
            for i in range(2, 12)]
        original = copy.deepcopy(session.trace)

        trajectory = session.step_detection_trace()

        self.assertEqual([step["id"] for step in trajectory], list(range(2, 12)))
        self.assertIsNone(trajectory[0]["after"])
        self.assertEqual(trajectory[0]["execution_error"], "missing observation")
        self.assertEqual(session.trace, original)
        with self.assertRaisesRegex(ModelError, "available step IDs: \\[2, 3"):
            DetectorAgent._validate(detection(1, "pass"), {"trajectory": trajectory})

    def test_evidence_validation_remains_strict_for_verdicts_checks_and_bugs(self):
        context = {"trajectory": [{"id": 9}]}
        for ids in ([], [1], [10], [True], [9.0], ["9"], None):
            for field in ("verdict", "check", "bug"):
                value = detection(9, "pass")
                if field == "verdict":
                    value["evidence_steps"] = ids
                elif field == "check":
                    value["checks"][0]["evidence_steps"] = ids
                else:
                    value.update(classification="bug", verification="bug", bugs=[
                        {"type": "ONR", "description": "No response", "evidence_steps": ids}])
                with self.subTest(ids=ids, field=field), self.assertRaisesRegex(
                        ModelError, "available step IDs: \\[9\\]"):
                    DetectorAgent._validate(value, context)

    def test_trajectory_ids_are_global_ids_not_array_positions(self):
        context = {"trajectory": [{"id": 101}, {"id": 205}]}
        self.assertEqual(DetectorAgent._validate(detection(205, "pass"), context)["verification"], "pass")
        with self.assertRaisesRegex(ModelError, "available step IDs: \\[101, 205\\]"):
            DetectorAgent._validate(detection(2, "pass"), context)
