import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dual_agent_explore.agents import DetectorAgent, ExplorerAgent, TASK_MEMORY_RULES
from dual_agent_explore.config import InputSettings, Limits, Config
from dual_agent_explore.input_projection import project, packed, resolve_snapshot, observation_view
from dual_agent_explore.models import Budget, BudgetExhausted, ModelError
from dual_agent_explore.tests.test_framework import ScriptedClient, detection, decision, target, FakeAndroid
from dual_agent_explore.tests.test_recall_logging import events


def obs(elements, page="one"):
    return {"page_id": page, "activity": "app/Main", "elements": elements, "captured": 123,
            "context_id": "same_even_if_content_changes", "image": "local-only.png"}


def nodes():
    return [{"id": i, "text": "Very long repeated label " * 4, "resource_id": f"app:id/{i}",
             "resource_name": f"app:id/{i}", "class_name": "android.widget.TextView", "package_name": "app",
             "bounds": [0, i, 100, i + 10], "is_enabled": True, "is_checked": False, "hint_text": None,
             "content_description": "", "is_clickable": True, "is_editable": False, "is_scrollable": False,
             "locator_key": "internal"} for i in range(25)]


class ProjectionTests(unittest.TestCase):
    def test_full_snapshots_preserve_changes_order_and_unknown_fields(self):
        start = nodes()
        changed = copy.deepcopy(start)
        changed[0].update(text="PaSsWord 0 -1 999999", is_checked=True, is_enabled=False, custom_state="exact")
        del changed[1]["hint_text"]  # Missing is different from null and empty.
        changed.pop(3)
        changed.append({"id": 99, "text": "", "is_enabled": None})
        changed.reverse()
        trajectory = [{"id": 101, "before": obs(start), "after": obs(changed)},
                      {"id": 205, "before": obs(changed), "after": obs([])},
                      {"id": 206, "before": obs([]), "after": None}]
        context = {"trajectory": trajectory, "target": {"preconditions": ["PaSsWord"], "verification_points": ["saved"]}}
        original = copy.deepcopy(context)
        value, metrics = project(context, "scenario_detection", InputSettings())
        value = json.loads(packed(value))
        for supplied, raw in zip(value["trajectory"], trajectory):
            for name in ("before", "after"):
                self.assertEqual(resolve_snapshot(value, supplied[name]), observation_view(raw[name]))
        for snapshot in value["snapshots"].values():
            self.assertIsInstance(snapshot["elements"], list)
            self.assertTrue(all(isinstance(e, dict) for e in snapshot["elements"]))
        self.assertNotIn("ui_schema", value)
        self.assertNotIn("observations", value)
        self.assertEqual(value["trajectory"][0]["after"], value["trajectory"][1]["before"])
        self.assertEqual(context, original)
        self.assertEqual(metrics["text_chars"], len(packed(value)))

    def test_current_full_and_critical_overflow_retained(self):
        observation = obs(nodes()[:2])
        context = {"observation": observation, "current_target": {"preconditions": ["CaseSensitive"],
                   "verification_points": ["a" * 300]}, "allow_new_targets": False,
                   "history": [{"id": 1, "action": {"text": "PaSs"}, "before": observation, "after": observation}],
                   "uncovered_entries": [], "navigation_reference": [],
                   "experience": [{"experiences": [{"strategy_description": "x" * 1000}]}]}
        value, metrics = project(context, "decision", InputSettings(decision_max_chars=256))
        self.assertEqual(value["observation"]["elements"], observation_view(observation)["elements"])
        self.assertTrue(metrics["overflow"])
        self.assertEqual(value["history"][0]["action"]["text"], "PaSs")
        self.assertEqual(value["current_target"], context["current_target"])
        self.assertEqual(value["experience"], [])
        self.assertNotIn("navigation_reference", value)
        self.assertNotIn("uncovered_entries", value)
        self.assertEqual(len(value["snapshots"]), 0)

    def test_duplicate_ids_remain_full_readable_objects(self):
        values = nodes()
        values[1]["id"] = 0
        value, _ = project({"trajectory": [{"id": 1, "before": obs(nodes()), "after": obs(values)}]},
                           "scenario_detection", InputSettings())
        after = resolve_snapshot(value, value["trajectory"][0]["after"])
        self.assertEqual(after["elements"], observation_view(obs(values))["elements"])

    def test_identity_uses_all_semantics_but_not_screenshot_or_capture_metadata(self):
        original = obs(nodes())
        same = copy.deepcopy(original)
        same.update(image="a-different-screenshot.png", captured=456)
        variations = []
        for key, value in (("page_id", "two"), ("activity", "app/Other"), ("orientation", 1),
                           ("frame", [0, 0, 100, 100]), ("image_size", [100, 100]),
                           ("logical_size", [100, 100])):
            change = copy.deepcopy(original)
            change[key] = value
            variations.append(change)
        change = copy.deepcopy(original)
        change["elements"][0]["is_checked"] = True
        variations.append(change)
        trajectory = [{"id": i, "before": original, "after": changed}
                      for i, changed in enumerate([same, *variations], 1)]
        value, _ = project({"observation": original, "trajectory": trajectory}, "step_detection", InputSettings())
        self.assertEqual(value["trajectory"][0]["before"], value["trajectory"][0]["after"])
        for step in value["trajectory"][1:]:
            self.assertNotEqual(step["before"], step["after"])

    def test_resource_dedup_does_not_change_missing_null_empty_or_false(self):
        for resource in (None, "", False):
            node = {"id": 1, "resource_id": resource, "resource_name": resource,
                    "text": "", "hint_text": None, "is_enabled": False}
            self.assertEqual(observation_view(obs([node]))["elements"], [node])

    def test_original_mode_and_config_validation(self):
        context = {"history": [1], "unknown": "remain"}
        result, _ = project(context, "decision", InputSettings(mode="original"))
        self.assertEqual(result, context)
        self.assertIsNot(result, context)
        for settings in ({"mode": "other"}, {"decision_max_chars": True}, {"summary_max_chars": 255}):
            with self.assertRaises(ValueError):
                InputSettings(**settings)
        self.assertEqual(Config().snapshot()["input"]["mode"], "readable")
        self.assertEqual(InputSettings(mode="compact").mode, "readable")

    def test_generation_context_has_a_hard_budget(self):
        observation = obs(nodes()[:2])
        context = {"allow_new_targets": True, "task_memory": {"facts": []},
                   "observation": observation,
                   "experience": [{"state_id": "x", "experiences": [{"strategy_description": "x" * 10000}]}],
                   "history": [{"id": 1, "detection": {"reason": "x" * 10000}},
                               {"id": 2, "detection": {"reason": "x" * 10000}}],
                   "uncovered_entries": [{"page": "p", "activity": "a", "description": "d" * 5000,
                                          "locator": {"text": "t" * 5000}}]}
        value, metrics = project(context, "decision", InputSettings(generation_max_chars=3000))
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(text), 3000)
        self.assertEqual(metrics["budget_chars"], 3000)
        self.assertEqual(value["task_memory"], {"facts": []})


class EvidenceSupplementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.android = FakeAndroid(self.root)
        observation = self.android.capture().public()
        self.context = {"stage": "step", "target": {"verification_points": ["saved item appears"]},
                        "trajectory": [{"id": 101, "before": observation, "after": observation}]}

    def tearDown(self):
        self.temp.cleanup()

    def wanted(self):
        return {**detection(101), "classification": "inconclusive", "checks": [],
                "evidence_request": {"step_ids": [101], "reason": "Inspect original state"}}

    def client(self, values):
        return ScriptedClient(Budget(Limits()), values)

    def test_one_supplement_no_actions_and_logs_match_inputs(self):
        client = self.client([self.wanted(), detection(101, "pass")])
        log = self.root / "detector.log"
        result = DetectorAgent(client, log_path=log).detect(self.context, [self.android.capture().image])
        self.assertEqual(result["verification"], "pass")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(self.android.executions, [])
        supplied = json.loads(client.calls[1].text)
        self.assertEqual(supplied["supplemental_evidence"][0]["id"], 101)
        self.assertEqual(len(client.calls[1].images), 1)
        self.assertEqual(len(supplied["evidence_image_map"]), 2)
        for logged, request in zip(events(log.with_name("detector.inputs.log")), client.calls):
            self.assertEqual(logged["text"], request.text)
            self.assertEqual(logged["text_chars"], len(request.text))
            self.assertEqual(logged["images"], request.images)
            self.assertTrue(request.metadata["text_chars"] == len(request.text))
            view = json.loads(Path(logged["request_view"]).read_text(encoding="utf-8"))
            self.assertEqual(view["context"], json.loads(request.text))
            self.assertEqual(view["system"], request.system)
            self.assertEqual(view["images"], request.images)
        self.assertNotIn('"text_chars"', log.read_text(encoding="utf-8"))
        self.assertEqual(len(events(log)), 2)

    def test_missing_file_and_exhausted_budget_stay_inconclusive(self):
        for missing in (False, True):
            client = self.client([self.wanted(), BudgetExhausted("no requests")])
            context = copy.deepcopy(self.context)
            if missing:
                context["trajectory"][0]["before"]["image"] = str(self.root / "missing.png")
            result = DetectorAgent(client).detect(context, [])
            self.assertEqual(result["verification"], "inconclusive")
            self.assertEqual(len(client.calls), 1 if missing else 2)

    def test_invalid_ids_and_second_round_request_rejected(self):
        for ids in ([102], [True], [101, 101], [], [101, 102, 103]):
            value = self.wanted()
            value["evidence_request"]["step_ids"] = ids
            with self.assertRaises(ModelError):
                DetectorAgent._validate(value, self.context)
        with self.assertRaises(ModelError):
            DetectorAgent._validate(self.wanted(), {**self.context, "evidence_request": {"step_ids": [101]}})

    def test_execution_prompt_keeps_images_but_omits_generation_rules(self):
        client = self.client([decision()])
        agent = ExplorerAgent(client)
        observation = self.android.capture()
        agent.decide({"observation": observation.public(), "allow_new_targets": False}, observation)
        self.assertEqual(client.calls[0].images, [observation.image])
        self.assertNotIn(TASK_MEMORY_RULES, client.calls[0].system)
        self.assertIn("new_targets=[]", client.calls[0].system)

    def test_scenario_check_names_are_exact_and_retry_preserves_evidence(self):
        invalid = detection(101, "pass")
        invalid["checks"][0]["point"] += "."
        client = self.client([invalid, detection(101, "pass")])
        context = {**self.context, "stage": "scenario"}
        result = DetectorAgent(client).detect(context, [])
        self.assertEqual(result["checks"][0]["point"], "saved item appears")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0].text, client.calls[1].text)
        self.assertIn("VERBATIM", client.calls[1].system)

    def test_custom_prompts_remain_and_receive_protocol(self):
        for name in ("explorer", "detector", "summary"):
            (self.root / (name + ".txt")).write_text("Custom instructions for " + name)
        with patch.dict("os.environ", {"DUAL_AGENT_PROMPT_DIR": str(self.root)}):
            client = self.client([detection(101)])
            DetectorAgent(client).detect(self.context, [])
        self.assertIn("Custom instructions for detector", client.calls[0].system)
        self.assertIn("Readable snapshots", client.calls[0].system)
        self.assertIn("evidence_request", client.calls[0].system)

    def test_request_local_refs_cannot_become_experience_sources(self):
        invalid_target = target()
        invalid_target["experience_sources"] = ["snapshot_1"]
        invalid = decision(targets=[invalid_target])
        corrected = copy.deepcopy(invalid)
        corrected["new_targets"][0]["experience_sources"] = []
        client = self.client([invalid, corrected])
        observation = self.android.capture()
        result = ExplorerAgent(client).decide({"allow_new_targets": True, "experience": [],
                                              "observation": observation.public()}, observation)
        self.assertEqual(result["new_targets"][0]["experience_sources"], [])
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0].text, client.calls[1].text)

    def test_summary_paths_cannot_persist_request_local_refs(self):
        invalid = {"state_summary": {}, "experiences": [{"strategy_description": "Save", "reference_path": ["snapshot_1"]}]}
        corrected = copy.deepcopy(invalid)
        corrected["experiences"][0]["reference_path"] = ["fixture/Main > Save button"]
        client = self.client([invalid, corrected])
        result = ExplorerAgent(client).summarize(self.context["target"], self.context["trajectory"])
        self.assertEqual(result, corrected)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0].text, client.calls[1].text)

    def test_omitted_experience_is_not_an_available_source(self):
        candidate = target()
        candidate["experience_sources"] = ["retrieved_but_omitted"]
        invalid = decision(targets=[candidate])
        corrected = copy.deepcopy(invalid)
        corrected["new_targets"][0]["experience_sources"] = []
        client = self.client([invalid, corrected])
        observation = self.android.capture()
        result = ExplorerAgent(client, input_settings=InputSettings(generation_max_chars=2000)).decide({
            "allow_new_targets": True, "observation": observation.public(),
            "experience": [{"state_id": "retrieved_but_omitted", "experiences": [{"strategy_description": "x" * 5000}]}]}, observation)
        self.assertEqual(result["new_targets"][0]["experience_sources"], [])
        self.assertEqual(json.loads(client.calls[0].text)["experience"], [])
        self.assertEqual(len(client.calls), 2)


class LegacyArtifactTests(unittest.TestCase):
    def test_old_artifacts_remain_readable_offline(self):
        from dual_agent_explore.legacy_input import decode_observation
        context = {"ui_schema": {"columns": ["id", "text", "class_name", "is_enabled"],
                   "dictionaries": {"class_name": ["android.widget.Button"]}}, "observations": {
            "o1": {"page_id": "page", "ui": {"rows": [[10, "SAVE", 0, False]]}},
            "o2": {"page_id": "page", "ui": {"base": "o1", "remove": [], "add": [],
                   "set": [[10, [[1, "SAVED"]]]], "order": [10]}}}}
        decoded = decode_observation(context, {"ref": "o2"})
        self.assertEqual(decoded["elements"], [{"id": 10, "text": "SAVED", "class_name": "android.widget.Button", "is_enabled": False}])


if __name__ == "__main__":
    unittest.main()
