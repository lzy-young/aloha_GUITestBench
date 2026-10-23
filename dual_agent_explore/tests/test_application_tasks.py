"""Close all app task windows before reopening, while keeping launcher/system tasks."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dual_agent_explore.application_tasks import application_root_tasks, close_application_windows


def root(task_id, kind="standard", component="com.example/.MainActivity", header="RootTask"):
    return (f"{header} id={task_id} bounds=[0,0][1080,2400] displayId=0 userId=0\n"
            f" configuration={{winConfig={{ mActivityType={kind} mWindowingMode=fullscreen }}}}\n"
            f"  taskId={task_id}: {component} userId=0 visible=true\n\n")


def response(output=""):
    return SimpleNamespace(generic=SimpleNamespace(output=output.encode("utf-8")))


class ApplicationTaskTests(unittest.TestCase):
    def setUp(self):
        delay = patch("dual_agent_explore.application_tasks.time.sleep")
        self.sleep = delay.start()
        self.addCleanup(delay.stop)

    def test_parser_includes_external_and_chooser_windows_but_preserves_home_and_system_containers(self):
        listing = (root(100) + root(101, component="android/com.android.internal.app.ChooserActivity") +
                   root(1, "home") + root(2, "recents") + root(3, "undefined"))
        self.assertEqual(application_root_tasks(listing), [100, 101])

    def test_stack_alias_and_numeric_task_ids_are_supported(self):
        self.assertEqual(application_root_tasks(root(123, header="Stack")), [123])
        self.assertEqual(application_root_tasks(""), [])
        for invalid in ("Error: command unavailable", "RootTask id=12\n activity type absent\n",
                        "RootTask id=1; injected-command\n"):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                application_root_tasks(invalid)

    def test_every_application_window_is_removed_before_cleanup_reports_success(self):
        controller = object()
        windows = {100: root(100), 101: root(101, component="android/.ChooserActivity")}
        calls = []
        def issue(args, actual_controller):
            self.assertIs(actual_controller, controller)
            calls.append(args)
            if args == ["shell", "am", "stack", "list"]:
                return response("".join(windows.values()) + root(1, "home"))
            self.assertEqual(args[:4], ["shell", "am", "stack", "remove"])
            del windows[int(args[4])]
            return response()
        with patch("android_world.env.adb_utils.issue_generic_request", side_effect=issue), \
             patch("android_world.env.adb_utils.check_ok"):
            result = close_application_windows(controller)
        self.assertEqual(result, {"closed_root_tasks": [100, 101], "all_application_windows_closed": True})
        self.assertEqual(calls, [["shell", "am", "stack", "list"],
                                 ["shell", "am", "stack", "remove", "100"],
                                 ["shell", "am", "stack", "remove", "101"],
                                 ["shell", "am", "stack", "list"]])
        self.sleep.assert_called_once_with(0.5)

    def test_already_empty_desktop_needs_no_removals(self):
        with patch("android_world.env.adb_utils.issue_generic_request", return_value=response(root(1, "home"))) as issue, \
             patch("android_world.env.adb_utils.check_ok"):
            result = close_application_windows(object())
        self.assertEqual(result["closed_root_tasks"], [])
        self.assertEqual(issue.call_count, 1)

    def test_windows_exposed_during_cleanup_are_also_closed(self):
        replies = [response(root(10)), response(), response(root(11)), response(), response(root(1, "home"))]
        with patch("android_world.env.adb_utils.issue_generic_request", side_effect=replies), \
             patch("android_world.env.adb_utils.check_ok"):
            result = close_application_windows(object())
        self.assertEqual(result["closed_root_tasks"], [10, 11])

    def test_persistently_spawning_windows_do_not_create_an_infinite_cleanup_loop(self):
        replies = [response(root(10)), response(), response(root(11)), response(),
                   response(root(12)), response(), response(root(13))]
        with patch("android_world.env.adb_utils.issue_generic_request", side_effect=replies) as issue, \
             patch("android_world.env.adb_utils.check_ok"), self.assertRaisesRegex(RuntimeError, "three cleanup passes"):
            close_application_windows(object())
        self.assertEqual(issue.call_count, 7)

    def test_command_failure_is_not_reported_as_successful_cleanup(self):
        with patch("android_world.env.adb_utils.issue_generic_request", return_value=response()) as issue, \
             patch("android_world.env.adb_utils.check_ok", side_effect=RuntimeError("Device offline")), \
             self.assertRaisesRegex(RuntimeError, "Device offline"):
            close_application_windows(object())
        self.assertEqual(issue.call_count, 1)

    def test_failed_cleanup_does_not_launch_the_target_application(self):
        from dual_agent_explore.observation import AndroidAdapter
        manager = Mock()
        adapter = AndroidAdapter.__new__(AndroidAdapter)
        adapter.manager, adapter.app = manager, "broccoli"
        with patch("dual_agent_explore.application_tasks.close_application_windows", side_effect=RuntimeError("Cleanup failed")), \
             patch("android_world.env.adb_utils.issue_generic_request") as issue, self.assertRaises(RuntimeError):
            adapter.reopen()
        manager.open_app.assert_not_called()
        manager.prepare_environment.assert_not_called()
        issue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
