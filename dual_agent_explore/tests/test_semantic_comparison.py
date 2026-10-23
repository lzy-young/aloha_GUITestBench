import json
import tempfile
import unittest
from pathlib import Path

from dual_agent_explore.config import Config
from dual_agent_explore.utils import atomic_json
from dual_agent_explore.validation.semantic_comparison import prepare, collect


class ComparisonTests(unittest.TestCase):
    def test_nine_trials_have_identical_budgets_and_isolated_experience_copies(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            source.mkdir()
            data = {"state_id": "state_original", "state_summary": {}, "experiences": []}
            atomic_json(source / "state_original.json", data)
            config = Config()
            config.memory["db_dir"] = str(source)
            config.api_keys = {"TEST": "secret-must-not-appear"}
            manifest = prepare(config, root / "comparison")
            self.assertEqual(len(manifest["trials"]), 9)
            banks = set()
            for trial in manifest["trials"]:
                settings = json.loads(Path(trial["config"]).read_text(encoding="utf-8"))
                self.assertNotIn("secret-must-not-appear", json.dumps(settings))
                self.assertEqual(settings["limits"]["runtime_seconds"], 1800)
                self.assertEqual(settings["limits"]["max_actions"], 200)
                self.assertEqual(settings["limits"]["max_requests"], 600)
                bank = Path(settings["memory"]["db_dir"])
                banks.add(bank)
                self.assertEqual(json.loads((bank / "state_original.json").read_text()), data)
            self.assertEqual(len(banks), 9)
            self.assertEqual(json.loads((source / "state_original.json").read_text()), data)

    def test_reports_do_not_present_raw_bug_count_or_missing_usage_as_confirmed_results(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            run = output / "runs" / "broccoli" / "run1"
            run.mkdir(parents=True)
            atomic_json(run / "result.json", {"stop_reason": "runtime_exhausted", "actions": 1,
                "model_requests": 2, "elapsed_seconds": 10, "request_statistics": {}, "bug_count": 2})
            atomic_json(run / "graph.json", {"targets": {}})
            atomic_json(run / "model_requests.json", [
                {"actual_model": "deepseek-flash", "usage": {"prompt_tokens": 100, "completion_tokens": 10}},
                {"usage": None}])
            report = collect({"output": str(output)})
            self.assertEqual(report["model_reported_bugs"], 2)
            self.assertIsNone(report["manual_unique_confirmed_bugs"])
            self.assertIsNone(report["manual_duplicate_execution_rate"])
            self.assertEqual(report["requests_without_usage"], 1)
            self.assertTrue((run / "manual_review.json").exists())


if __name__ == "__main__":
    unittest.main()
