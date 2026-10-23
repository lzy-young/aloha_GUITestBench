"""Close application windows on the test device without clearing app data."""
import re
import time


def application_root_tasks(output):
    """Read ActivityManager's root-task list, preserving home/system containers.

    RootTask/Stack IDs are activity-manager IDs, not process IDs or packages.
    Removing a standard root task also closes system choosers in that task.
    """
    headers = list(re.finditer(r"(?m)^\s*(?:RootTask|Stack) id=(\d+)\b", output))
    if not headers:
        if output.strip():
            raise RuntimeError("Cannot read application task list: unrecognized ActivityManager output")
        return []
    result = []
    for index, header in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(output)
        block = output[header.end():end]
        kind = re.search(r"\bmActivityType=(\w+)", block)
        if kind is None:
            raise RuntimeError("Cannot determine activity type of task " + header.group(1))
        if kind.group(1) == "standard":
            task_id = int(header.group(1))
            if task_id not in result:
                result.append(task_id)
    return result


def close_application_windows(controller):
    """Close every current application task, then verify none remains."""
    from android_world.env import adb_utils

    def roots():
        response = adb_utils.issue_generic_request(["shell", "am", "stack", "list"], controller)
        adb_utils.check_ok(response, "Failed to list application windows")
        return application_root_tasks(response.generic.output.decode("utf-8", errors="replace"))

    closed = []
    # A system dialog or task transition can expose another root while closing.
    # Bound cleanup passes rather than racing an indefinitely spawning window.
    for _ in range(3):
        pending = roots()
        if not pending:
            return {"closed_root_tasks": closed, "all_application_windows_closed": True}
        for task_id in pending:
            response = adb_utils.issue_generic_request(
                ["shell", "am", "stack", "remove", str(task_id)], controller)
            adb_utils.check_ok(response, "Failed to close application task " + str(task_id))
            closed.append(task_id)
        # Root removal is asynchronous (including launcher exit animations).
        # Let the device settle before deciding it still has application windows.
        time.sleep(0.5)
    if roots():
        raise RuntimeError("Application windows remained after three cleanup passes")
    return {"closed_root_tasks": closed, "all_application_windows_closed": True}
