"""Thin adapter for MobileAgentEnv. The host, exclusively, executes actions."""
import json
import time
from .config import Config
from .engine import ExplorationSession
from .memory import ExperienceStore
from .observation import Snapshot, AndroidAdapter
from .models import BudgetExhausted, RuntimeExhausted


class DualAgentAdapter:
    name = "Dual-Agent"
    logname = "guitest.log"

    def __init__(self, task, app_name, manager, output, config_path=None):
        config = Config(config_path)
        memory = ExperienceStore.from_config(config, output)
        self.session = ExplorationSession(config, app_name, output, memory=memory, task=task)
        self.manager = manager
        self.session.adapter = AndroidAdapter(manager, app_name, self.session.run_dir)
        self.count = 0
        self._last = None
        self.stale_decisions = 0

    def snapshot(self, observation):
        elements = [e.ui_element for e in observation.text_desc]
        params = self.manager.get_params()
        activity = getattr(observation, "url", "") or ""
        self.count += 1
        return Snapshot.from_image(self.session.app, activity, observation.image_dir, elements, params,
            str(self.count), getattr(self, 'capture_started', time.monotonic()),
            getattr(self, 'capture_seconds', 0))

    def call(self, observation):
        self._last = self.snapshot(observation)
        if self.session.stop_reason:
            return ["NOOP"]
        try:
            if not self.session.adapter.in_app(self._last):
                self._last = self.session.recover_outside_app(self._last)
                self.stale_decisions = 0
                return ["NOOP"] if self.session.stop_reason else ["REOBSERVE"]
            action = self.session.next_action(self._last)
        except BudgetExhausted as exc:
            self.session.stop_reason = "runtime_exhausted" if isinstance(exc, RuntimeExhausted) else "budget_exhausted"
            return ["NOOP"]
        if action:
            return [json.dumps(action, ensure_ascii=False)]
        return ["NOOP"] if self.session.stop_reason else ["REOBSERVE"]

    def before_action(self, observation):
        current = self.snapshot(observation)
        if not self.session.adapter.in_app(current):
            try:
                self._last = self.session.recover_outside_app(current)
                self.stale_decisions = 0
            except BudgetExhausted as exc:
                self.session.pending = None
                self.session.stop_reason = "runtime_exhausted" if isinstance(exc, RuntimeExhausted) else "budget_exhausted"
            return False
        if self._last.context_id != current.context_id:
            self.session.pending = None
            self.stale_decisions += 1
            if self.stale_decisions >= 3:
                raise RuntimeError("State changed before three consecutive decisions")
            return False
        self.stale_decisions = 0
        try:
            self.session.budget.check(action=True)
        except BudgetExhausted as exc:
            self.session.stop_reason = "runtime_exhausted" if isinstance(exc, RuntimeExhausted) else "budget_exhausted"
            self.session.pending = None
            return False
        self.session.pending["before"] = current
        return True

    def after_action(self, observation, execution_error=None, execution_seconds=0):
        after = self.snapshot(observation) if observation else None
        self.session.after_action(after, execution_error, execution_seconds)

    def finalize(self, reason=None):
        return self.session.finalize(reason)

    def extract_steps(self):
        return [{**s, "types": "Executor", "actual_action": s["action"],
                 "action": {"actions": [json.dumps(s["action"])]}}
                for s in self.session.trace]
