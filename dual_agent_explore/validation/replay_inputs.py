"""Replay identical evidence with original/readable inputs; no device operations.

Default is offline size/round-trip verification. --online calls configured models.
All outputs are under experiments-dual-agent/validation/input-compaction/.
"""
import argparse
import copy
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from dual_agent_explore.agents import ExplorerAgent, DetectorAgent
from dual_agent_explore.config import Config, InputSettings, Limits
from dual_agent_explore.input_projection import project, packed, resolve_snapshot, observation_view
from dual_agent_explore.models import Budget, ModelClient
from dual_agent_explore.observation import convert_action
from dual_agent_explore.utils import atomic_json

SOURCE = ROOT / "experiments-dual-agent/runs/broccoli/20261016-172751-315485-96547967"


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def make_cases(output):
    trace, graph = load(SOURCE / "trajectory.json"), load(SOURCE / "graph.json")
    targets = graph["targets"]
    first = copy.deepcopy(targets[trace[0]["target_id"]])
    running = {k: v for k, v in first.items() if k not in ("scenario_detection", "end_reason")}
    running.update(status="running", verdict="inconclusive", steps=list(range(1, 12)))
    scene = copy.deepcopy(trace[:13])
    # The historical final step's result was not available at step-detection time.
    step_scene = copy.deepcopy(scene)
    step_scene[-1].pop("detection", None)
    step_scene[-1]["detection_status"] = "pending"
    cases = [
        ("generation", "decision", {"decision_id": "replay-generation", "observation": trace[0]["before"],
         "current_target": None, "allow_new_targets": True, "navigating": False, "history": [], "experience": [],
         "task_memory": {"facts": [], "records": [], "total_count": 0, "facts_omitted": 0,
                         "detail_count": 0, "included_count": 0, "omitted_count": 0}},
         [trace[0]["before"]["image"]]),
        ("execution", "decision", {"decision_id": "replay-execution", "observation": trace[11]["before"],
         "current_target": running, "allow_new_targets": False, "navigating": False,
         "history": trace[3:11], "experience": []}, [trace[11]["before"]["image"]]),
        ("step", "step_detection", {"stage": "step", "target": running, "trajectory": step_scene,
         "execution_error": None, "experience": []}, [scene[-1]["before"]["image"], scene[-1]["after"]["image"]]),
        ("scenario", "scenario_detection", {"stage": "scenario", "target": running, "trajectory": scene,
         "execution_error": False, "experience": []}, [scene[0]["before"]["image"], scene[-1]["after"]["image"]]),
        ("summary", "summary", {"target": first, "trajectory": scene}, []),
    ]
    # Synthetic evidence is explicitly labeled; never confused with actual app runs.
    from PIL import Image, ImageDraw
    for kind, before_text, after_text, expected, verification, verdict in (
        ("onr", "Name: Example\nSave (enabled)", "Name: Example\nSave (enabled)",
         "Contract: valid synchronous Save must display Saved within 1 second. Capture is 10 seconds after a confirmed delivered click; no loading or validation errors.",
         "Save displays Saved within one second", "bug"),
        ("utr", "Quantity: 2\nUnit price: 3\nCalculate", "Quantity: 2\nUnit price: 3\nTotal: 9",
         "Calculate total as quantity times unit price, with no taxes or extra fees", "Total is 6", "bug"),
        ("nle", "Account\nOpen profile", "404 Page Not Found",
         "Open the existing user's profile", "Profile opens without error", "bug"),
        ("missing", "Save", None, "Save and verify persistence after restart",
         "Saved item persists after restart", "inconclusive"),
    ):
        observations = []
        for side, text in (("before", before_text), ("after", after_text)):
            if text is None:
                observations.append(None)
                continue
            path = output / f"synthetic-{kind}-{side}.png"
            image = Image.new("RGB", (600, 400), "white")
            ImageDraw.Draw(image).text((30, 40), text, fill="black", font_size=24)
            image.save(path)
            observations.append({"page_id": f"synthetic-{kind}-{side}", "activity": "fixture/Main",
                "image": str(path), "logical_size": [600, 400], "image_size": [600, 400],
                "elements": [{"id": 0, "text": text, "bounds": [20, 20, 580, 380], "is_enabled": True}]})
        context = {"stage": "scenario", "target": {"goal": expected, "preconditions": ["Synthetic controlled test fixture"],
                   "verification_points": [verification]}, "trajectory": [{"id": 101, "before": observations[0],
                   "after": observations[1], "action": {"action_type": "click", "x": 100, "y": 100},
                   "expected": expected, "execution_error": None, "detection_status": "completed"}], "execution_error": False}
        cases.append((kind, "scenario_detection", context, [o["image"] for o in observations if o]))
    return cases


def round_trip(context, value):
    for name in ("history", "trajectory"):
        for old, new in zip(context.get(name, []), value.get(name, [])):
            for side in ("before", "after"):
                expected = observation_view(old.get(side))
                assert resolve_snapshot(value, new[side]) == expected


def assess(name, purpose, context, result):
    if result is None:
        return {"passed": False, "reason": "No validated result"}
    if name in ("onr", "utr", "nle", "missing"):
        expected = "inconclusive" if name == "missing" else "bug"
        types = {b["type"] for b in result.get("bugs", [])}
        passed = result.get("verification") == expected and (name == "missing" or name.upper() in types)
        return {"passed": passed, "expected_verdict": expected, "expected_bug": None if name == "missing" else name.upper()}
    if purpose == "scenario_detection":
        points = {c["point"]: c for c in result.get("checks", [])}
        exact = all(p in points and points[p]["verdict"] == "pass" for p in context["target"]["verification_points"])
        return {"passed": result.get("verification") == "pass" and not result.get("bugs") and exact,
                "semantic_verdict_pass": result.get("verification") == "pass", "exact_checks": exact}
    if purpose == "step_detection":
        return {"passed": result.get("classification") == "ok" and not result.get("bugs")}
    if purpose == "decision":
        return {"passed": result.get("decision") == "action", "action": result.get("action")}
    return {"passed": bool(result.get("experiences")), "manual_evidence_review_required": True}


def run(online=False, only_cases=None, modes=("original", "readable")):
    output = ROOT / "experiments-dual-agent/validation/input-compaction" / datetime.now().strftime("%Y%m%d-%H%M%S")
    output.mkdir(parents=True)
    print("REPLAY_DIR=" + str(output), flush=True)
    report, records = [], []
    config = Config()
    budget = Budget(Limits(max_requests=120, runtime_seconds=1200))
    for name, purpose, context, images in make_cases(output):
        if only_cases and name not in only_cases:
            continue
        original_context = copy.deepcopy(context)
        value, metrics = project(context, purpose, InputSettings())
        round_trip(context, value)
        assert context == original_context
        row = {"case": name, "purpose": purpose, "original_chars": len(json.dumps(context, ensure_ascii=False)),
               "readable_chars": len(packed(value)), "metrics": metrics, "round_trip": True, "runs": []}
        report.append(row)
        atomic_json(output / f"{name}-source.json", {"context": context, "images": images})
        if online:
            for mode in modes:
                start, began = len(records), time.monotonic()
                role = "explorer" if purpose in ("decision", "summary") else "detector"
                client = ModelClient.for_role(config, role, budget, records)
                settings = InputSettings(mode=mode)
                result, error = None, None
                try:
                    if purpose == "decision":
                        observation = SimpleNamespace(**context["observation"])
                        result = ExplorerAgent(client, output / f"{name}-{mode}.log", settings).decide(context, observation)
                        if result["decision"] == "action":
                            convert_action(result["action"], observation)
                    elif purpose == "summary":
                        result = ExplorerAgent(client, output / f"{name}-{mode}.log", settings).summarize(context["target"], context["trajectory"])
                        valid = {s["id"] for s in context["trajectory"]}
                        for item in result["experiences"]:
                            assert item.get("evidence_steps") and set(item["evidence_steps"]) <= valid
                    else:
                        result = DetectorAgent(client, settings, output / f"{name}-{mode}.log").detect(context, images)
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                attempts = records[start:]
                if purpose == "decision" and context.get("allow_new_targets") and result:
                    valid_sources = {e["state_id"] for e in context.get("experience", []) if e.get("state_id")}
                    if any(source not in valid_sources for target in result["new_targets"] for source in target["experience_sources"]):
                        error = error or "Unregistered experience source in generated target"
                for record in attempts:
                    record.update(replay_case=name, replay_mode=mode)
                tokens = [(r.get("usage") or {}).get("prompt_tokens") for r in attempts]
                row["runs"].append({"mode": mode, "result": result, "error": error,
                    "quality": assess(name, purpose, context, result) if not error else {"passed": False, "reason": error},
                    "seconds": time.monotonic() - began, "requests": len(attempts),
                    "known_input_tokens": sum(t for t in tokens if t is not None),
                    "missing_usage": sum(t is None for t in tokens),
                    "format_errors": sum(r.get("error_kind") == "output_format" for r in attempts),
                    "supplement_requests": sum(r.get("evidence_supplement", False) for r in attempts)})
                atomic_json(output / "requests.json", records)
                atomic_json(output / "report.json", report)
                print(name, mode, row["runs"][-1]["known_input_tokens"], error or "ok", flush=True)
                if error and "URLError" in error:
                    raise RuntimeError("Network unavailable; rerun with network permission")
        atomic_json(output / "report.json", report)
    print("REPLAY_COMPLETE=" + str(output), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--online", action="store_true")
    parser.add_argument("--cases", nargs="+")
    parser.add_argument("--modes", nargs="+", choices=("original", "readable"), default=["original", "readable"])
    args = parser.parse_args()
    run(args.online, args.cases, args.modes)
