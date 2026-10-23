"""Real environment integration probe; no scripted/model agent acceptance claims."""
import argparse
import json
import time
import uuid
from pathlib import Path
from .observation import AndroidAdapter, convert_action
from .graph import ExplorationGraph
from .utils import atomic_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", default="broccoli")
    parser.add_argument("--adb_path", default="adb")
    parser.add_argument("--console_port", type=int, default=5556)
    parser.add_argument("--grpc_port", type=int, default=8557)
    parser.add_argument("--output", default="experiments-dual-agent/validation")
    parser.add_argument("--entry", default="New Recipe",
                        help="Exact text or content_description of a reversible navigation entry")
    args = parser.parse_args()
    from GUITestBench.app_environment import AppEnvironmentManager
    manager = AppEnvironmentManager(args.console_port, args.grpc_port, args.adb_path)
    root = Path(args.output).resolve() / "action_checks" / uuid.uuid4().hex
    adapter = AndroidAdapter(manager, args.app, root)
    graph, trace = ExplorationGraph(), []
    started = time.monotonic()
    result = {"online_acceptance": "not_completed", "model_agents_tested": False,
              "device": f"emulator-{args.console_port}", "app": args.app}
    try:
        adapter.prepare()
        current = adapter.capture()
        # A database snapshot does not reset the foreground UI stack. Normalize the
        # known broccoli drawer through a real, recorded action before the probe.
        setup = []
        if args.app == "broccoli" and any(e.get("text") == "Settings" for e in current.elements):
            before = current
            adapter.execute({"action_type": "navigate_back"}, current)
            current = adapter.capture()
            setup.append({"action": {"action_type": "navigate_back"}, "before": before.public(),
                          "after": current.public()})
        atomic_json(root / "setup.json", setup)
        graph.observe(current)
        atomic_json(root / "initial.json", current.public())
        entries = [e for e in current.elements if e.get("is_clickable") and
                   args.entry in (e.get("text"), e.get("content_description"))]
        if len(entries) != 1:
            raise RuntimeError(f"Expected one navigation entry '{args.entry}', found {len(entries)}")
        first_page = current.page_id
        for value in ({"action_type": "click", "element_id": entries[0]["id"]},
                      {"action_type": "navigate_back"}):
            action = convert_action(value, current)
            before = current
            adapter.execute(action, before)  # Only the existing manager executes the action.
            current = adapter.capture()
            if not adapter.in_app(current):
                raise RuntimeError("Probe left the target application")
            graph.observe(current)
            graph.transfer(before, current, action, len(trace) + 1, True)
            trace.append({"id": len(trace) + 1, "action": action, "before": before.public(),
                          "after": current.public(), "changed": before.context_id != current.context_id})
            atomic_json(root / "trajectory.json", trace)
            graph.save(root / "graph.json")
        result.update(environment_check="passed" if all(s["changed"] for s in trace)
                      and current.page_id == first_page else "failed",
                      actions=len(trace), pages_discovered=len(graph.pages),
                      initial_elements=len(trace[0]["before"]["elements"]),
                      returned_to_initial_page=current.page_id == first_page)
    except Exception as exc:
        result.update(environment_check="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        result["elapsed_seconds"] = time.monotonic() - started
        atomic_json(root / "result.json", result)
        adapter.close()
        print(json.dumps({**result, "artifacts": str(root)}, ensure_ascii=False, indent=2))
    return 0 if result["environment_check"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
