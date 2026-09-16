import base64
import json
import logging
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from http import HTTPStatus
from io import BytesIO
from typing import Dict, List
import openai
import requests
from PIL import Image
from GUIAgent.Aloha_Act.config import config
from GUIAgent.Aloha_Act.ui_aloha.act.utils.app_utils import(
     initialize_agent_components,
    load_api_keys,
)
from GUIAgent.Aloha_Act.ui_aloha.act.utils.visualize_utils import plot_action_vis

from core.data_model import Observation


class AlohaActAdapter:
    name = "Aloha-Act"
    logname = "aloha_act"

    def __init__(self, task: str, app_name: str):

        self.task = task
        self.app_name = app_name
        self.trace_dir= config.get("trace_dir", "GUIAgent/Aloha_Act/trace_data")
        self.api_keys = load_api_keys("GUIAgent/Aloha_Act/config/api_keys.json")
        self.agent_model=initialize_agent_components(config, self.trace_dir, self.api_keys)
        self.trace = []
        self.screen_width = 1080
        self.screen_height = 2400
        self.action_history = []
        self.task_id = f"{app_name}_{self.task[:30]}"
        self._cached_skill_guidance = ""
        self._cached_subgoals = []
        self._cached_subtask_plan = {"goal": "", "subtasks": []}
        self._cached_subtask_plan_text = ""
        self._cached_trajectory = ""
        # 反思 + 重试状态
        self._prev_screenshot = None
        self._prev_screenshot_path = ""  # 文件路径, 给 planner 喂 prev_image_dir 用
        self._prev_plan_action = None
        self._prev_expectation = None
        self._prev_actor_output = None
        self._prev_plan_details = None
        self._retry_count = 0
        self._max_retries = 2
        self._last_action_failed = False
        self._last_reflection_reason = ""
        self._consecutive_fail_count = 0
        self._suggested_next_step = ""
        self._recovery_mode = False
        self.client_password = ""
        self._prev_observation = None
        self._reported_bugs = set()
        self._current_subtask_idx = 0


    def read_image(self, image_path: str) -> bytes:
        self.screen_width, self.screen_height = Image.open(image_path).size
        with open(image_path, "rb") as img_file:
            return (img_file.read())

    def reset(self):
        """清空 adapter 内部累积状态, 防止 token 跨 method 累积爆 context.

        每次 BFS 测 method 之前调一次, 等价于新一次 __init__ 但保留 components
        (planner/observer/actor/bug_detector 等耗时构造的对象不重建).
        """
        self.action_history = []
        self.trace = []
        # reflection / 上一轮状态
        self._prev_screenshot = None
        self._prev_screenshot_path = ""
        self._prev_observation = None
        self._prev_plan_action = None
        self._prev_expectation = None
        self._prev_actor_output = None
        self._prev_plan_details = None
        # retry / reflection 计数器
        self._retry_count = 0
        self._max_retries = 2
        self._last_action_failed = False
        self._last_reflection_reason = ""
        self._consecutive_fail_count = 0
        self._suggested_next_step = ""
        self._recovery_mode = False
        # task decomposition cache
        self._cached_skill_guidance = ""
        self._cached_subgoals = []
        self._cached_subtask_plan = {"goal": "", "subtasks": []}
        self._cached_subtask_plan_text = ""
        self._cached_trajectory = ""
        # bug 跟踪
        self._reported_bugs = set()
        # subtask 索引
        self._current_subtask_idx = 0

    @staticmethod
    def _format_ui_text(text_desc) -> str:
        """将 UI 元素描述格式化为纯文字字符串，供 reflect 使用。"""
        if not text_desc:
            return ""
        if isinstance(text_desc, str):
            return text_desc
        if isinstance(text_desc, list):
            # SeeActElement 列表 → 提取 description
            parts = []
            for el in text_desc:
                if hasattr(el, "description"):
                    parts.append(el.description)
                elif isinstance(el, str):
                    parts.append(el)
            return " | ".join(parts)
        return str(text_desc)

    def call(self, observation: Observation) -> list[str]:
        planner=self.agent_model['planner']
        actor=self.agent_model['actor']

        # ================================================================
        # Step 0: test_task 从 observation 外部传入 (TaskGenerator 生成)
        # ================================================================
        # ★ TaskGenerator 已从 core._test_state_completely 每 state 调一次,
        #   生成全量 test_tasks (method / description / procedure).
        #   这里直接读 observation.test_task, 不再调用 task_decomposer.
        #
        #   procedure (step-by-step NL 步骤) 也透传过来了, 但当前 prompt 模板
        #   暂不用 procedure (让 planner 自己看), 留着给后续 retrieval 用.
        # ================================================================
        test_task = observation.test_task or self.task
        self._cached_task_goal = test_task
        task_goal = test_task  # BugDetector 需要

        actions = []

        # ================================================================
        # Step 1+: 对上一步动作做反思验证（跳过第一步）
        # 当前 obs['screenshot'] 是上一步执行后的截图
        # self._prev_screenshot 是上一步执行前的截图（带红色叉号标记）
        # 传入前后两张截图做对比
        #
        # ★ 精简: 砍 reflect LLM call (省 ~15000 tokens/步)
        #   - 不再调 observer.reflect (一次额外 LLM call + 多图对比)
        #   - 直接把 prev_image_dir / prev_action / prev_reasoning 透传给 planner
        #   - planner prompt 模板让 LLM 自己看前后两张图做反思
        #   - 保留 BugDetector (有真实价值, 抓崩溃/错误/异常状态)
        # ================================================================
        reflection_signal = {}
        prev_image_dir_for_planner = ""
        prev_action_for_planner = None
        prev_reasoning_for_planner = ""

        # ★ 第一步不需要单独的判断: prev 信息都从 self._prev_* 拿, 第一步这些字段都是 None/空
        #   planner 内部根据 prev_image_dir 是否为空决定是否反思
        if self._prev_plan_action is not None and self._prev_expectation is not None:
            current_subtask_desc = ""
            print("[reflect-skipped] using planner self-reflection via prev_image_dir/prev_action")
            # 走兜底: 没有 reflect 原因, 只把 prev 信息透传给 planner
            prev_image_dir_for_planner = self._prev_screenshot_path or ""
            prev_action_for_planner = self._prev_plan_action
            prev_reasoning_for_planner = ""  # 砍了 reflect 后没有 reason, 让 planner 自己看图

            # 保留 BugDetector 判定 (它只看 prev/after 两图, 不会因 reflect 砍了而失效)
            tap_pos = self._prev_actor_output.get("position", []) if self._prev_actor_output else []
            ui_els = self._prev_observation.text_desc if self._prev_observation else None
            after_ui_text = self._format_ui_text(observation.text_desc)
            before_ui_text = self._format_ui_text(self._prev_observation.text_desc) if self._prev_observation else ""
            bug_info = self.agent_model['bug_detector'].analyze(
                before_screenshot=self._prev_screenshot or self.read_image(observation.image_dir),
                after_screenshot=self.read_image(observation.image_dir),
                prev_action=self._prev_plan_action,
                expectation=self._prev_expectation,
                task=task_goal,
                ui_elements=ui_els,
                tap_position=tap_pos,
                after_ui_text=after_ui_text,
                before_ui_text=before_ui_text,
                roidiff_progress="uncertain",
                roidiff_score=0.0,
            )
            bug_type = bug_info.get("bug_type", "")
            bug_summary = bug_info.get("bug_summary", "")
            if bug_info.get("is_bug"):
                print(f"[BUG-DETECTED] {bug_type}: {bug_summary}")
                bug_key = f"{bug_type}:{str(self._prev_plan_action or '')}"
                if bug_key not in self._reported_bugs:
                    self._reported_bugs.add(bug_key)
                    self.trace.append({
                        'types': 'BugDetector',
                        'observation': observation.image_dir,
                        'action': {
                            'raw_action': [str(self._prev_plan_action or "")],
                            'actions': [{"action_type": "answer", "text": f"{bug_type}: {bug_summary}"}]
                        }
                    })

        # 保存当前截图作为下一轮反射的 "before" 截图

        # ================================================================
        # Step 2: 观察 — 砍 Observer LLM call
        # ================================================================
        # ★ 精简: 砍 observer LLM call (省 1 次 LLM 调用 + 截图 token)
        #   - BFS 测 method 是单步动作, 不需要 subtask 推进判断
        #   - observer 输出的 observation / rationale 由 planner 自己看图完成
        #   - 走兜底: 给 planner 传空 hint + method_hint, planner 自己 focus 当前 method
        #   - 保留 BugDetector (有真实价值, 抓崩溃/错误/异常状态)
        # ================================================================
        observation_hint = ""
        rationale = ""
        subtask_text = ""
        progress = ""
        changed_elements = ""

        # ================================================================
        # Step 3: 规划 — Planner 决定下一步动作
        # ★ BFS 探索: 用 test_task (LLM 合成的具体任务) 替代抽象的 EXPLORATION_TASK
        #   planner 收到 "Click X to verify Y" 这种具体指令, 不会无边界的自由探索
        # ================================================================
        planning = planner(
            task=test_task,
            screenshot_path=observation.image_dir,
            trajectory=self._cached_trajectory,
            action_history=self.action_history,
            current_subtask=subtask_text,
            observation_hint=observation_hint,
            progress=progress,
            changed_elements=changed_elements,
            client_password=self.client_password,
            ui_text=self._format_ui_text(observation.text_desc),
            # BFS 探索新增 (合 reflect 进 planner)
            method_hint=observation.method_hint or "",
            prev_image_dir=prev_image_dir_for_planner,
            prev_action=prev_action_for_planner,
            prev_reasoning=prev_reasoning_for_planner,
        )

        # ★ 把 planner 反思结果 (Reflection) 显式打印出来, 方便看 log
        #   - 取代原来 observer.reflect(...) 的输出
        #   - 之前是 [Reflection] success=..., reason=...; 现在是 [Planner-Reflection] text
        planning_reflection = planning.get('Reflection', '')
        if planning_reflection:
            print(f"[Planner-Reflection] {planning_reflection[:300]}")
        print(planning)

        planning_observation = planning.get('Observation', '')
        planning_next_action = planning.get('Action', '')
        planning_reasoning = planning.get('Reasoning', '')
        planning_reflection = planning.get('Reflection', '')  # 保留, 给 step_info 透传
        curr_traj_step = planning.get('Current Step', 1)
        curr_traj_step_explanation = planning.get('Current Step Explanation', '')
        actor_input = planning

        # ================================================================
        # Step 4: 执行 — Actor 生成可执行代码
        # ================================================================
        model_mode=getattr(actor, "model", "oai-operator")
        action, complete_flag = actor(
            mode=model_mode,
            messages=actor_input,
            screenshot_path=observation.image_dir,
        )
        content = action.get("content", {})
        if isinstance(content, str):
            content = {}

        # 任务完成 → 返回 NOOP 通知环境结束
        act_name = content.get("action") or content.get("action_type", "")
        if act_name in ("STOP", "FINISH"):
            actions.append("NOOP")
            return actions

        android_action = self._to_android(content)
        actions.append(android_action)

        # ================================================================
        # 保存状态供下一轮反思使用
        # ================================================================
        plot_action_vis(content,observation.image_dir,observation.image_dir.replace(".png", "_action_vis.png"))
        self._prev_screenshot = self.read_image(observation.image_dir)
        self._prev_screenshot_path = observation.image_dir or ""  # 路径给 planner prev_image_dir 用
        self._prev_observation = observation
        plan_details = {
            "step_info": curr_traj_step_explanation,
            "observation": planning_observation,
            "reasoning": planning_reasoning,
            "reflection": planning_reflection,  # ★ planner 自反思结果
            "action": planning_next_action
        }
        self._prev_plan_action = planning_next_action
        self._prev_expectation = planning.get('Expectation', '')
        self._prev_actor_output = content
        self._prev_plan_details = plan_details

        self.action_history.append(f"Executing guidance trajectory step [{curr_traj_step}]: {{Plan: {plan_details}, Code: {action}}}\n")

        self.trace.append({
            'types': 'Executor',
            'test_task': observation.test_task or self.task,  # ★ 当前测的 test task
            'observation': planning_observation,
            'reflection': planning_reflection,          # ★ planner 自反思结果
            'expectation': planning.get('Expectation', ''),  # ★ 期望 (oracle 用)
            'action': planning_next_action
        })
        return actions


    def _to_android(self, content: dict) -> str:
        action = content.get("action") or content.get("action_type", "")
        position = content.get("position") or []
        value = content.get("value") or content.get("text", "")
        touch_xy = content.get("touch_xy") or []
        lift_xy = content.get("lift_xy") or []
        direction = content.get("direction", "")
        app_name = content.get("app_name", "")
        keycode = content.get("keycode", "")
        mapping = {
            "CLICK": "click",
            "ANSWER": "answer",
            "DOUBLE_CLICK": "double_tap",
            "LONG_PRESS": "long_press",
            "INPUT": "input_text",
            "SCROLL": "scroll",
            "SWIPE": "swipe",
            "DRAG": "drag_and_drop",
            "DRAG_AND_DROP": "drag_and_drop",
            "HOME": "navigate_home",
            "BACK": "navigate_back",
            "OPEN_APP": "open_app",
            "ENTER": "keyboard_enter",
            "PRESS": "press_keyboard",
            "WAIT": "wait",
        }
        android_type = mapping.get(action.upper(), action)
        result = {"action_type": android_type}

        if position and len(position) >= 2:
            result["x"] = int(position[0])
            result["y"] = int(position[1])
        if value and android_type in ("input_text", "answer"):
            result["text"] = value
        if direction:
            result["direction"] = direction
        if touch_xy and len(touch_xy) >= 2:
            result["touch_xy"] = [int(touch_xy[0]), int(touch_xy[1])]
        if lift_xy and len(lift_xy) >= 2:
            result["lift_xy"] = [int(lift_xy[0]), int(lift_xy[1])]
        if app_name:
            result["app_name"] = app_name
        if keycode and android_type == "press_keyboard":
            result["keycode"] = keycode

        return json.dumps(result, ensure_ascii=False)

    def extract_steps(self) -> list:
        return self.trace
