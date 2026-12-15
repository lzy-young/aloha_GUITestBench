"""Read the foreground package on the emulator used by the explorer."""
import re
import subprocess

from GUITestBench.constant import APP2PACKAGE


def is_out_of_app(app_name: str, adb_path: str, console_port: int) -> bool:
    target = APP2PACKAGE.get(app_name, app_name)
    # Prefer the focused window: an external picker/dialog may sit above the
    # target's resumed activity. Ignore null focus and fall back to activity.
    queries = (
        (["window"], ("mCurrentFocus",)),
        (["activity", "activities"], ("topResumedActivity", "mResumedActivity")),
    )
    for service, markers in queries:
        response = subprocess.run(
            [adb_path, "-s", f"emulator-{console_port}", "shell", "dumpsys", *service],
            capture_output=True, text=True, timeout=5, check=True,
        )
        for marker in markers:
            for line in response.stdout.splitlines():
                if marker not in line:
                    continue
                component = re.search(r"\bu\d+\s+([\w.]+)/[\w.$]+", line)
                if component:
                    package = component.group(1)
                    if package != target:
                        print(f"     🚫 前台应用 {package}, 目标应用 {target}")
                    return package != target
    # Unknown is not evidence that it is safe to execute an action.
    raise RuntimeError(f"无法确定 emulator-{console_port} 的前台应用")
