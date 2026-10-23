"""Offline retrieval replay; --online adds real text-only reviews, never device actions."""
import argparse
import copy
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from dual_agent_explore.agents import DetectorAgent
from dual_agent_explore.config import Config
from dual_agent_explore.graph import ExplorationGraph
from dual_agent_explore.models import Budget, ModelClient
from dual_agent_explore.task_review import TaskIndex
from dual_agent_explore.utils import atomic_json


def candidate(goal, conditions, checks, business="recipe.save"):
    return {"goal": goal, "strategy": "business", "entry": None, "preconditions": conditions,
            "verification_points": checks, "experience_sources": [], "retry_of": None, "retry_reason": None,
            "task_identity": {"business_key": business,
                              "condition_keys": ["condition_" + str(i) for i in range(len(conditions))],
                              "verification_keys": ["check_" + str(i) for i in range(len(checks))]},
            "test_intent": {"feature": "recipe management", "hypothesis": goal, "kind": "business",
                            "entity": "recipe", "operation": "read",
                            "novelty_basis": "compare actual conditions and checks", "related_task_ids": []}}


def cases():
    ordinary = candidate("Create recipe and verify it is saved", ["normal nonempty title"], ["saved recipe visible in list"])
    result = []
    historical = Path("experiments-dual-agent/runs/broccoli/20261017-144246-509145-beb54a31/graph.json")
    if historical.exists():
        targets = list(json.loads(historical.read_text(encoding="utf-8"))["targets"].values())
        a, b = copy.deepcopy(targets[0]), copy.deepcopy(targets[13])
        for value in (a, b):
            value["entry"] = None
            value["test_intent"] = {"feature": "navigation drawer", "hypothesis": value["goal"],
                                    "entity": "navigation", "operation": "navigate",
                "kind": "entry", "novelty_basis": "drawer access", "related_task_ids": []}
        result.append(("historical_drawer_paraphrase", "historical", a, b, True))
    for name, goal, conditions, checks, duplicate in [
        ("rename", "Add a dish and check it appears", ["normal nonempty title"], ["new recipe shown in list"], True),
        ("empty", "Observe saving with empty title", ["title is empty"], ["save feedback matches stored data"], False),
        ("boundary", "Check very long title", ["title length is 10000 characters"], ["observe saved content and feedback"], False),
        ("cancel", "Cancel an edit", ["existing recipe edited but not saved"], ["original content unchanged"], False),
        ("persistence", "Check recipe survives restart", ["normal nonempty title"], ["saved recipe exists after app restart"], False),
        ("combination", "Create delete and undo", ["recipe created then deleted"], ["undo restores the recipe"], False),
        ("partial_overlap", "Save then restart", ["normal nonempty title"],
         ["saved recipe visible in list", "saved recipe exists after app restart"], False)]:
        result.append((name, "synthetic", ordinary, candidate(goal, conditions, checks, "alias." + name), duplicate))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--online", action="store_true")
    parser.add_argument("--config")
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    config = Config(args.config)
    root = Path(args.output or ("experiments-dual-agent/validation/semantic-tasks/" + datetime.now().strftime("%Y%m%d-%H%M%S")))
    root.mkdir(parents=True, exist_ok=False)
    budget = Budget(config.limits)
    records, results = [], []
    detector = DetectorAgent(ModelClient.for_role(config, "detector", budget, records), config.input, root / "detector.log")
    for name, source, old, new, duplicate in cases():
        graph, index = ExplorationGraph(), TaskIndex()
        observation = SimpleNamespace(elements=[], page_id="offline")
        graph.pages["offline"] = {"activity": "offline", "entries": {}}
        old = copy.deepcopy(old)
        tid = graph.add_targets([old], observation)[0]
        graph.targets[tid].update(status="completed", verdict="pass", attempts=1)
        # Put the reference outside the recent-five window: recall must find it among distractors.
        for feature in ("settings", "search", "category filter", "favorites", "export file", "delete category",
                        "serving scale", "import file", "theme", "backup", "restore", "cooking directions"):
            other = candidate("Verify " + feature, ["feature available"], [feature + " result visible"], "other." + feature)
            other["test_intent"]["feature"] = feature
            other_id = graph.add_targets([other], observation)[0]
            graph.targets[other_id].update(status="completed", verdict="pass", attempts=1)
        item = {"case": name, "source": source, "expected_duplicate": duplicate,
                "labels": "Historical duplicate inspected by implementation agent; other cases are synthetic expectations"}
        try:
            context = index.context({0: new}, graph.ledger, name)
            atomic_json(root / (name + "_context.json"), context)
            item["retrieval_hit"] = tid in [r["id"] for r in context["related_tests"]]
            item["backend"] = context["retrieval_info"]["backend"]
            if args.online:
                response = detector.review_tasks(context)
                graph.add_targets([new], observation, {r["candidate_index"]: r for r in response["reviews"]})
                admission = graph.last_admissions[0]
                item.update(review=response, admission=admission,
                            correct=(not admission["accepted"]) == duplicate,
                            false_rejection=not duplicate and not admission["accepted"])
        except Exception as exc:
            item["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            item["cleanup_error"] = index.close()
            results.append(item)
            atomic_json(root / "model_requests.json", records)
            atomic_json(root / "result.json", {"online": args.online, "device_actions": 0, "cases": results,
                                               "actual_requests": budget.requests})
        print(name, json.dumps({k: item.get(k) for k in ("retrieval_hit", "correct", "false_rejection", "error")}), flush=True)
    successful = all(not x.get("error") and x["retrieval_hit"] and (not args.online or x.get("correct")) for x in results)
    report = {"online": args.online, "device_actions": 0, "cases": results, "actual_requests": budget.requests,
              "passed": successful, "tokens": {
                  key: sum((r.get("usage") or {}).get(key, 0) for r in records)
                  for key in ("prompt_tokens", "completion_tokens", "total_tokens")},
              "request_seconds": sum(r.get("seconds", 0) for r in records)}
    atomic_json(root / "result.json", report)
    print(root, flush=True)
    return 0 if successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
