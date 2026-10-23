"""Prepare/run nine isolated Broccoli trials. Execution requires --run and a passed online replay."""
import argparse
import copy
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from dual_agent_explore.config import Config
from dual_agent_explore.memory import ExperienceStore
from dual_agent_explore.utils import atomic_json


PACKAGE = "com.flauschcode.broccoli"
PREFS = "/data/user/0/" + PACKAGE + "/shared_prefs/"
GROUPS = {"exact": ("exact", False), "review": ("semantic", False), "reflection": ("semantic", True)}


def fingerprint():
    root = Path(__file__).resolve().parents[1]
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*.py")) if "__pycache__" not in p.parts}


def prepare(config, root):
    root.mkdir(parents=True, exist_ok=False)
    source = Path(config.memory["db_dir"])
    if not source.is_absolute():
        source = Path(config.run.output) / source
    snapshot = root / "experience_snapshot"
    snapshot.mkdir()
    hashes = {}
    if source.exists():
        for p in sorted(source.glob("state_*.json")):
            shutil.copyfile(p, snapshot / p.name)
            hashes[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    manifest = {"created": datetime.now().astimezone().isoformat(), "app": "broccoli",
                "code_hashes": fingerprint(), "experience_hashes": hashes, "trials": [],
                "manual_acceptance": "pending", "status": "prepared"}
    for rep in range(3):
        order = list(GROUPS)
        order = order[rep:] + order[:rep]  # Interleave to limit time-of-day ordering effects.
        for group in order:
            trial = root / f"repeat-{rep+1}-{group}"
            trial.mkdir()
            output = trial / "output"
            bank = output / "experience_db"
            bank.mkdir(parents=True)
            for p in snapshot.glob("*.json"):
                shutil.copyfile(p, bank / p.name)
            settings = copy.deepcopy(config.snapshot())
            settings["api_keys_file"] = str(config.api_keys_path) if config.api_keys_path else None
            settings["limits"].update(runtime_seconds=1800, max_actions=200, max_requests=600)
            settings["run"].update(app="broccoli", task=None, output=str(output.resolve()))
            settings["memory"].update(db_dir=str(bank.resolve()), chroma_dir=str((output / ".chroma").resolve()))
            mode, reflection = GROUPS[group]
            settings["task_memory"].update(mode=mode, local_reflection=reflection)
            config_path = trial / "config.json"
            atomic_json(config_path, settings)
            manifest["trials"].append({"group": group, "repeat": rep+1, "config": str(config_path.resolve()),
                                       "output": str(output.resolve()), "status": "pending"})
    atomic_json(root / "manifest.json", manifest)
    return manifest


def adb(config, *args, data=None):
    command = [config.run.adb_path, "-s", f"emulator-{config.run.console_port}", *args]
    result = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if result.returncode:
        raise RuntimeError("ADB initial-state operation failed: " + result.stderr.decode("utf-8", errors="replace")[:1000])
    return result.stdout


def preference_names(config):
    listing = adb(config, "shell", "su", "root", "ls", "-1", PREFS).decode().splitlines()
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in listing):
        raise RuntimeError("Unexpected preference filename; refusing automated restore")
    return listing


def snapshot_preferences(config, root):
    adb(config, "shell", "am", "force-stop", PACKAGE)
    directory = root / "initial_preferences"
    directory.mkdir()
    files = {}
    for name in preference_names(config):
        content = adb(config, "shell", "su", "root", "cat", PREFS + name)
        owner = adb(config, "shell", "su", "root", "stat", "-c", "%u:%g", PREFS + name).decode().strip()
        if not re.fullmatch(r"\d+:\d+", owner):
            raise RuntimeError("Invalid preference owner")
        (directory / name).write_bytes(content)
        files[name] = {"sha256": hashlib.sha256(content).hexdigest(), "owner": owner}
    if not files:
        raise RuntimeError("No initial preference files; cannot verify identical settings")
    atomic_json(directory / "snapshot.json", files)
    return files


def restore_preferences(config, root, files):
    adb(config, "shell", "am", "force-stop", PACKAGE)
    # Only validated filenames in this explicitly named app directory; no recursive deletes.
    for name in preference_names(config):
        if name not in files:
            adb(config, "shell", "su", "root", "rm", "-f", PREFS + name)
    for name, meta in files.items():
        content = (root / "initial_preferences" / name).read_bytes()
        adb(config, "shell", "su", "root", "tee", PREFS + name, data=content)
        adb(config, "shell", "su", "root", "chown", meta["owner"], PREFS + name)
        adb(config, "shell", "su", "root", "chmod", "660", PREFS + name)
        actual = adb(config, "shell", "su", "root", "cat", PREFS + name)
        if hashlib.sha256(actual).hexdigest() != meta["sha256"]:
            raise RuntimeError("Initial preference hash mismatch")


def collect(trial):
    output = Path(trial["output"])
    results = sorted(output.glob("runs/broccoli/*/result.json"))
    if not results:
        return {"error": "No result.json produced; inspect console.log"}
    path = results[-1]
    result = json.loads(path.read_text(encoding="utf-8"))
    graph = json.loads((path.parent / "graph.json").read_text(encoding="utf-8"))
    records = json.loads((path.parent / "model_requests.json").read_text(encoding="utf-8"))
    targets = list(graph["targets"].values())
    verified = [t for t in targets if t["status"] == "completed" and t["verdict"] in ("pass", "bug")]
    totals = {k: sum((r.get("usage") or {}).get(k, 0) for r in records)
              for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
    known = [r for r in records if r.get("usage")]
    hit = sum((r["usage"].get("prompt_cache_hit_tokens") or
               r["usage"].get("prompt_tokens_details", {}).get("cached_tokens", 0)) for r in known)
    flash = known and all("deepseek" in str(r.get("actual_model", "")).lower() and
                          "flash" in str(r.get("actual_model", "")).lower() for r in known)
    low = ((totals["prompt_tokens"]-hit)*0.15 + hit*0.003 + totals["completion_tokens"]*0.6)/1e6
    report = {"result_path": str(path.resolve()), "stop_reason": result["stop_reason"],
              "actions": result["actions"], "requests": result["model_requests"],
              "elapsed_seconds": result["elapsed_seconds"], "tokens": totals,
              "requests_without_usage": len(records)-len(known), "verified_tasks": len(verified),
              "entry_kind_count": sum(t.get("test_intent", {}).get("kind") == "entry" for t in verified),
              "unclassified_kind_count": sum(not t.get("test_intent") for t in verified),
              "incomplete_fraction": sum(t["status"] in ("blocked", "incomplete") for t in targets)/max(1, len(targets)),
              "request_statistics": result["request_statistics"], "model_reported_bugs": result["bug_count"],
              "raw_model_reported_bugs": result.get("raw_bug_count", result["bug_count"]),
              "manual_unique_confirmed_bugs": None, "manual_duplicate_execution_rate": None,
              "manual_unique_condition_check_coverage": None,
              "price_estimate_usd_range": [low, 2*low] if flash else None,
              "price_note": "Estimate at 2026-10-19 DeepSeek Flash rates, not invoice; missing usage excluded. "
                            "https://api-docs.deepseek.com/quick_start/pricing/"}
    atomic_json(path.parent / "manual_review.json", {"status": "pending", "tasks": [
        {"id": t["id"], "goal": t["goal"], "conditions": t["preconditions"],
         "checks": t["verification_points"], "kind": t.get("test_intent", {}).get("kind"),
         "duplicate_of": None, "confirmed_unique_checks": None} for t in targets],
         "confirmed_bugs": [], "review_false_rejections": None, "review_false_acceptances": None})
    return report


def execute(manifest, root, config):
    files = snapshot_preferences(config, root)
    manifest["initial_preference_hashes"] = files
    try:
        for trial in manifest["trials"]:
            print("START", trial["repeat"], trial["group"], flush=True)
            restore_preferences(config, root, files)
            trial["initial_preferences_verified"] = True
            child_config = Config(trial["config"])
            ExperienceStore.from_config(child_config, trial["output"]).rebuild()
            trial["status"] = "running"
            atomic_json(root / "manifest.json", manifest)
            with (Path(trial["config"]).parent / "console.log").open("w", encoding="utf-8") as stream:
                completed = subprocess.run([sys.executable, "-X", "utf8", "-m", "dual_agent_explore",
                                            "--config", trial["config"]], stdout=stream, stderr=subprocess.STDOUT,
                                           timeout=2400)
            trial["exit_code"] = completed.returncode
            trial["report"] = collect(trial)
            trial["status"] = "completed" if completed.returncode == 0 and "error" not in trial["report"] else "failed"
            atomic_json(root / "manifest.json", manifest)
            print("END", trial["repeat"], trial["group"], trial["status"], flush=True)
            if trial["status"] == "failed":
                raise RuntimeError("Trial failed; stopped remaining trials. See console.log and manifest.json")
        manifest["status"] = "execution_completed_manual_review_pending"
    except Exception as exc:
        manifest.update(status="blocked", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        try:
            restore_preferences(config, root, files)
        except Exception as exc:
            manifest["preference_restore_error"] = str(exc)
        atomic_json(root / "manifest.json", manifest)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--output")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--gate-report")
    args = parser.parse_args(argv)
    config = Config(args.config)
    if args.run:
        if not args.gate_report:
            parser.error("--run requires --gate-report from a passed --online semantic_tasks replay")
        gate = json.loads(Path(args.gate_report).read_text(encoding="utf-8"))
        if not gate.get("passed") or not gate.get("online"):
            parser.error("Online replay gate did not pass")
    root = Path(args.output or ("experiments-dual-agent/validation/semantic-comparison/" + datetime.now().strftime("%Y%m%d-%H%M%S"))).resolve()
    manifest = prepare(config, root)
    print(root, flush=True)
    if args.run:
        try:
            execute(manifest, root, config)
        except Exception as exc:
            manifest.update(status="blocked", error=f"{type(exc).__name__}: {exc}")
            atomic_json(root / "manifest.json", manifest)
            print(manifest["error"], flush=True)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
