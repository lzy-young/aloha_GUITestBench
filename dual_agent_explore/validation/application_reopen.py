"""Device smoke: close all application windows, reopen APK, preserve saved rows.

No model calls, environment preparation, snapshot restore, or data reset.
"""
import argparse
import json
import re
from datetime import datetime
from pathlib import Path

from GUITestBench.mobile_env import MobileBaseEnv
from GUITestBench.constant import APP2PACKAGE, DB_PATH
from dual_agent_explore.observation import AndroidAdapter
from dual_agent_explore.utils import atomic_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", default="broccoli")
    parser.add_argument("--adb_path", default="adb")
    parser.add_argument("--console_port", type=int, default=5556)
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    output = Path(args.output or ("experiments-dual-broccoli/validation/application-reopen/" +
                                 datetime.now().strftime("%Y%m%d-%H%M%S")))
    output.mkdir(parents=True, exist_ok=False)
    manager = MobileBaseEnv(args.console_port, 8557, args.adb_path)
    result = {"app": args.app, "device": f"emulator-{args.console_port}", "model_calls": 0}
    try:
        controller = manager._get_controller()
        def counts():
            if args.app != "broccoli":
                return None
            # Read-only, fixed SQL. Never expose recipe contents or change rows.
            sql = "SELECT COUNT(*) FROM recipes; SELECT COUNT(*) FROM categories;"
            return controller._adb(["shell", "sqlite3", DB_PATH["broccoli"], '"' + sql + '"']).strip()
        result["saved_rows_before"] = counts()
        adapter = AndroidAdapter(manager, args.app, output)
        result["cleanup"] = adapter.reopen()
        focus = controller._adb(["shell", "dumpsys", "activity", "activities"])
        match = re.search(r"(?:topResumedActivity|mResumedActivity).*? ([\w.]+/[\w.$]+)", focus)
        result["foreground_activity"] = match.group(1) if match else None
        result["returned_to_apk"] = bool(match and match.group(1).split("/", 1)[0] == APP2PACKAGE[args.app])
        result["saved_rows_after"] = counts()
        result["saved_rows_preserved"] = result["saved_rows_before"] == result["saved_rows_after"]
        result["passed"] = result["returned_to_apk"] and result["saved_rows_preserved"]
        return 0 if result["passed"] else 1
    except Exception as exc:
        result.update(passed=False, error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        atomic_json(output / "result.json", result)
        manager.close()
        print(json.dumps({**result, "artifacts": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    raise SystemExit(main())
