"""core.py - AutoExplorerV1 主类 (核心 BFS 循环, LLM 模式)

Pipeline:
    主循环 = 出队 + 测 state
    测 state = observe→retrieve→generate 生成 test_tasks → 遍历每个 task (planner 子循环)
    BFS 推进唯一来源: 测 task 跳到 post_h != h 且 post_h 是新 hash → 入队 (chain 增长)

经验闭环:
    state 测完 → ingest_state 写经验库; 下个 state observe→retrieve→generate 读经验库指导.
"""
import os
import json
import time
import datetime
from collections import deque
from pathlib import Path
from android_world.env.json_action import JSONAction

from GUIAgent.state_fingerprint import state_fingerprint
from .kb import short_class_name
from .filter import candidates
from .actions import execute_action
from .enqueue import EnqueueMixin
from .experience_manager import ExperienceManager


_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class AutoExplorerV1(EnqueueMixin):
    """BFS 探索器 (LLM 模式).

    BFS 推进唯一来源: 测 task 跳到新 hash → 入队
    chain 增长: 测 task 产生的 actions 自动 append 到 chain 里

    核心数据结构:
    - _state_queue: BFS 队列 [(hash, chain), ...]   (不存 state, 出队时 replay 现取)
    - _in_queue: 队列里的 hash 集合
    - _tested_states: 已测/探完的 hash 集合 (永久, 永不重入队)
    - _test_methods: hash -> 待测 task 队列 (task dict)
    - _tested_methods: hash -> 已测 task 历史
    - _replay_failures: hash -> replay 失败跳过的 task
    - _current_chain / _current_hash: 出队后记录
    """

    def __init__(self, env, app_name: str = "broccoli", output_dir: str = None,
                 mode: str = "llm", planner=None,
                 llm_global_action_cap: int = 0,
                 llm_sub_step_cap: int = 10,
                 adb_path: str = "adb", console_port: int = 5556,
                 task_generator=None,
                 max_runtime_minutes: int = 0):
        """Args:
        - mode: 保留参数 (向后兼容 run.py), 实际只走 LLM 路径
        - llm_global_action_cap: 全局 LLM step 次数上限 (0=不限)
        - llm_sub_step_cap: 测一个 task 时 LLM 子循环最大步数
        - task_generator: BfsTaskGenerator (per state observe→retrieve→generate)
        - max_runtime_minutes: 运行时间上限 (分钟), 0=不限
        """
        self._env = env
        self._app_name = app_name
        self._output_dir = Path(output_dir) if output_dir else (
            Path(_PROJECT_ROOT) / "experiments-explore-v1"
        )
        self._output_dir.mkdir(parents=True, exist_ok=True)
        self._mode = mode  # 保留向后兼容, 实际不用

        # 经验库 (跨 state 增量插入): 一个 state 测完后总结经验插入
        # 放 output_dir 下跟实验走; 初始化失败降级 None 不阻断探索
        try:
            self._exp_manager = ExperienceManager(
                db_dir=self._output_dir / "experience_db",
                chroma_dir=self._output_dir / ".chroma",
            )
        except Exception as e:
            print(f"⚠️ ExperienceManager 初始化失败, 经验插入禁用: {e}")
            self._exp_manager = None

        self._planner = planner
        self._task_generator = task_generator
        self._adb_path = adb_path
        self._console_port = console_port

        # LLM 模式参数
        self._llm_global_action_cap = llm_global_action_cap
        self._llm_sub_step_cap = llm_sub_step_cap
        self._llm_action_count = 0  # 全局 LLM step 计数 (子循环每步都计)

        # 运行时间上限 (秒), 0=不限
        self._max_runtime_seconds = max_runtime_minutes * 60 if max_runtime_minutes > 0 else 0
        self._start_time = 0.0

        # LLM 调用失败重试 (从 config 读)
        try:
            from .prompts import config as _cfg
            self._llm_retry = max(0, int(_cfg.get("llm_max_retry", 2) or 2))
            self._retrieve_min_sim = float(_cfg.get("experience_retrieve_min_sim", 0.75) or 0.75)
        except Exception:
            self._llm_retry = 2
            self._retrieve_min_sim = 0.75

        # BFS 主结构 (两态: in_queue 待测 / tested_states 已测)
        self._state_queue = deque()    # [(hash, chain), ...]
        self._in_queue = set()
        self._tested_states = set()
        self._revert_chains: dict = {}  # hash -> chain (从初始到此 hash 的操作序列)

        # task 队列模式 (存 task dict)
        self._test_methods: dict = {}     # hash -> 待测 task 队列
        self._tested_methods: dict = {}   # hash -> 已测 task 历史
        self._replay_failures: dict = {}  # hash -> replay 失败跳过的 task
        self._replay_failure_log: list = []

        # 历史
        self._last_hashes = deque(maxlen=10)
        self._step_log = []
        self._llm_bug_log = []    # BugDetector 抓的 bug

        # 当前所在状态
        self._current_chain = []
        self._current_hash = None

    # ─── 主循环 ─────────────────────────────

    def explore(self, max_steps: int = 50, max_revisit: int = 5) -> dict:
        """BFS 主循环"""
        print(f"\n{'='*60}")
        print(f"AutoExplorerV1 - BFS explore (max_steps={max_steps})")
        print(f"{'='*60}\n")

        # 清理旧实验数据: 删掉该 app 之前的 trace_storage 和截图, 重建目录
        app_dir = self._output_dir / self._app_name
        if app_dir.exists():
            import shutil
            print(f"🧹 清理旧实验数据: {app_dir}")
            shutil.rmtree(str(app_dir))
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "trace_storage").mkdir(parents=True, exist_ok=True)

        # 初始 state 入队
        try:
            state = self._env.get_state(wait_to_stabilize=True)
            h = self._compute_hash(state)
            self._enqueue_if_new(h, state, chain=[])
            print(f"[Init] hash={h} queue={len(self._state_queue)}\n")
        except Exception as e:
            print(f"[Init] 获取初始 state 失败: {e}")
            return self._summary(0)

        import time as _time
        self._start_time = _time.time()
        self._last_reminder_minute = 0  # 最近一次提醒的分钟数
        if self._max_runtime_seconds > 0:
            print(f"[Time] 运行时间上限: {self._max_runtime_seconds / 60:.0f} 分钟\n")

        step = 0
        while self._state_queue and step < max_steps:
            # 时间上限检查 + 每 10 分钟剩余时间提醒
            if self._max_runtime_seconds > 0:
                elapsed = _time.time() - self._start_time
                if elapsed >= self._max_runtime_seconds:
                    print(f"\n[Stop] 运行时间达到上限 ({self._max_runtime_seconds / 60:.0f} 分钟, 实际 {elapsed / 60:.1f} 分钟)")
                    break
                current_minute = int(elapsed / 60)
                if current_minute > 0 and current_minute % 10 == 0 and current_minute != self._last_reminder_minute:
                    remain = max(0, (self._max_runtime_seconds - elapsed) / 60)
                    print(f"\n⏱️ [{current_minute}分钟] 剩余约 {remain:.0f} 分钟 "
                          f"(state={self._current_hash[:8] if self._current_hash else '?'}, "
                          f"step={step}/{max_steps})\n")
                    self._last_reminder_minute = current_minute
            # 卡死防护: 最近 N 步 hash 全相同 → 标 tested 跳过, 不停整个探索
            if self._is_stuck(max_revisit):
                print(f"\n[Stuck] 最近 {max_revisit} 步 hash 重复, 跳过当前 state")
                if self._current_hash:
                    self._mark_state_tested(self._current_hash)
                # 清空 last_hashes 防止下个 state 立刻又判卡死
                self._last_hashes.clear()
                continue
            # LLM 全局 cap
            if (self._llm_global_action_cap
                    and self._llm_action_count >= self._llm_global_action_cap):
                print(f"\n[Stop] LLM 调用达到全局上限 ({self._llm_global_action_cap})")
                break

            step += 1
            h, chain = self._state_queue.popleft()
            self._in_queue.discard(h)
            self._current_chain = list(chain)
            self._current_hash = h

            print(f"\n[Step {step}] hash={h[:8]}... queue={len(self._state_queue)}, "
                  f"chain={len(chain)} 步")

            # 唯一核心: 测 state (测 task 跳出 → 入队, chain 增长)
            try:
                self._test_state_completely(h)
            except Exception as e:
                print(f"\n[Error] 测 state {h[:8]} 时异常: {e}")
                self._mark_state_tested(h)
                continue

        return self._summary(step)

    # ─── 状态指纹 ─────────────────────────────

    def _compute_hash(self, state) -> str:
        return state_fingerprint(state.ui_elements)

    # ─── 测 state (BFS 推进唯一来源) ─────────────────────────────

    def _test_state_completely(self, h: str) -> None:
        """测 h 上的所有 task: observe→retrieve→generate 生成 test_tasks → 遍历测.

        测 task 跳出新 state → 入队 (chain 增长).
        """
        # 第一次进来: 生成 test_tasks + 重放还原
        if h not in self._test_methods:
            # 取当前 state (从 env 拿, _current_hash 出队时刚设过)
            try:
                state = self._env.get_state(wait_to_stabilize=True)
            except Exception as e:
                print(f"  ⚠️ 获取 state 失败: {e}, 跳过 state {h[:8]}")
                self._test_methods[h] = []
                return
            self._tested_methods.setdefault(h, [])
            self._replay_failures.setdefault(h, [])

            if self._task_generator:
                # 时间到就不继续了
                if self._max_runtime_seconds > 0 and time.time() - self._start_time >= self._max_runtime_seconds:
                    self._test_methods[h] = []
                    print(f"  ⏰ 运行时间到, 跳过 state {h[:8]}")
                    return

                # B 方案: observe → retrieve → generate (不依赖 KB)
                try:
                    candidates_text = self._get_candidates_text(state)
                    from .planner import save_state_pixels
                    screenshot_path = save_state_pixels(
                        state, dir=str(self._output_dir / "llm_screenshots"))
                    # ① observe → state_summary (对齐 experience state_summary 风格)
                    state_summary = self._task_generator.observe(candidates_text, screenshot_path)
                    print(f"  👁️ observe: page_pattern='{state_summary.get('page_pattern', '?')}', "
                          f"description='{state_summary.get('description', '')[:80]}'")
                    # ② 检索经验库相似 state
                    references = []
                    if self._exp_manager is not None:
                        references = self._exp_manager.retrieve(state_summary)
                        # 过滤低于阈值的经验 (默认 0.75)
                        min_sim = float(
                            getattr(self, '_retrieve_min_sim', 0.75)
                        )
                        refs_all = len(references)
                        references = [r for r in references if r["similarity"] >= min_sim]
                        if references:
                            print(f"  🔍 retrieve: {len(references)}/{refs_all} 个相似 state "
                                  f"(min_sim={min_sim}):")
                            for r in references:
                                n_exp = len(r.get("experiences", []))
                                print(f"     - {r['state_id']} sim={r['similarity']:.3f} "
                                      f"page='{r['page_pattern']}' ({n_exp} exps)")
                        else:
                            print(f"  🔍 retrieve: 无相似 state (min_sim={min_sim}, 原始 {refs_all} 个)")
                    # ③ generate (state_summary + references + screenshot, 不传 KB)
                    result = self._task_generator.generate(
                        candidates_text,
                        state_summary=state_summary, references=references,
                        screenshot_path=screenshot_path,
                    )
                    test_tasks = result.get("test_tasks", [])
                    print(f"  📋 TaskGenerator: state='{state_summary.get('page_pattern', '?')}', "
                          f"refs={len(references)}, tasks={len(test_tasks)}")
                    for i, t in enumerate(test_tasks, 1):
                        proc_preview = t.get("procedure", [])
                        proc_str = proc_preview[0][:60] + ("..." if len(proc_preview[0]) > 60 else "") if proc_preview else ""
                        print(f"     [{i}] method='{t.get('method', '?')}' "
                              f"target='{t.get('target_widget', '?')}'")
                        print(f"         desc: {t.get('description', '')[:80]}")
                        if proc_str:
                            print(f"         proc[0]: {proc_str}")
                    self._log_task_generator_output(h, {
                        "state_summary": state_summary,
                        "references": references,
                        "test_tasks": test_tasks,
                    })
                    # 直接存 task dict 列表
                    self._test_methods[h] = list(test_tasks)
                except Exception as e:
                    print(f"  ⚠️ TaskGenerator 链路失败: {e}, 跳过 state {h[:8]}")
                    self._test_methods[h] = []
                    return
            else:
                # 无 TaskGenerator: 兜底空 (不测)
                self._test_methods[h] = []

            # 还原到 h (第一次必做, 之后每轮开头也做)
            if not self._replay_to_target(h, self._current_chain):
                skipped = list(self._test_methods[h])
                self._replay_failures[h].extend(skipped)
                self._test_methods[h].clear()
                self._replay_failure_log.append({
                    "hash": h,
                    "chain_length": len(self._current_chain),
                    "skipped_methods": skipped,
                })
                self._mark_state_tested(h)
                print(f"  ⚠️ replay 失败, hash={h[:8]} 标 tested 退出")
                return

        chain = list(self._current_chain or [])
        total = len(self._test_methods[h]) + len(self._tested_methods[h]) + len(self._replay_failures.get(h, []))

        while self._test_methods[h]:
            item = self._test_methods[h][0]  # task dict
            method_name = item.get("method", str(item)) if isinstance(item, dict) else item
            print(f"\n  🧪 测: '{method_name}' (hash={h[:8]}, "
                  f"待测={len(self._test_methods[h])}/{total}, chain={len(chain)})")

            # 还原 (每轮开头都做, 保证在 h 上)
            if not self._replay_to_target(h, chain):
                skipped = list(self._test_methods[h])
                self._replay_failures[h].extend(skipped)
                self._test_methods[h].clear()
                self._replay_failure_log.append({
                    "hash": h,
                    "chain_length": len(chain),
                    "skipped_methods": skipped,
                })
                self._mark_state_tested(h)
                print(f"  ⚠️ replay 失败, 整 hash 标 tested 退出")
                return

            # 测 task (LLM 子循环)
            actions, post_state, result = self._test_method(item)
            self._step_log.append({
                "step": "test",
                "hash": h,
                "method": method_name,
                "result": result,
                "actions_count": len(actions),
            })

            if result == "skip":
                continue

            # 跳出 app → pop 掉当前 task, 回到 while 开头走 _replay_to_target 还原
            if result == "out_of_app":
                self._test_methods[h].pop(0)
                self._replay_failures.setdefault(h, []).append(item)
                print(f"  🚫 跳出 app, 终止当前 task, 还原后继续测下一个 (待测={len(self._test_methods[h])})")
                continue

            # 测完一个, pop
            self._test_methods[h].pop(0)
            self._tested_methods[h].append(item)

            # 测 task 跳出 → 入队新 state (chain 自然增长)
            try:
                post_h = self._compute_hash(post_state)
                if post_h != h and post_h not in self._in_queue and post_h not in self._tested_states:
                    new_chain = chain + list(actions)
                    reason = self._enqueue_if_new(post_h, post_state, new_chain)
                    EnqueueMixin.print_enqueue_result(self, f"测 task [{method_name}] 跳出", post_h, reason)
                    print(f"  ➕ chain 增长 {len(actions)} 步, 新 chain 长度 {len(new_chain)}")
            except Exception as e:
                print(f"  ⚠️ 计算 post_hash 失败: {e}")

            # ★ 每个 task 测完后检查时间: 到时间就不测剩余 task, 直接总结经验退出
            if self._max_runtime_seconds > 0 and time.time() - self._start_time >= self._max_runtime_seconds:
                remain = len(self._test_methods[h])
                print(f"\n  ⏰ 运行时间到, 剩余 {remain} 个 task 跳过, 开始总结经验")
                self._test_methods[h].clear()
                break

        # 全部 task 测完 (或时间到清空后跳出)
        self._mark_state_tested(h)
        print(f"  ✓ hash={h[:8]} 标 tested")

        # state 测完: 总结经验插入经验库
        if self._exp_manager is not None:
            trace_dir = self._output_dir / self._app_name / h / "trace_storage"
            n_traces = len(sorted(trace_dir.glob("trace_*.json"))) if trace_dir.exists() else 0
            print(f"\n  🧠 开始总结经验 (h={h[:8]}, {n_traces} 个 trace)")
            try:
                result = self._exp_manager.ingest_state(h, trace_dir)
                print(f"  ✅ 经验总结完成: action={result.get('action')}, "
                      f"state_id={result.get('state_id')}, "
                      f"exps={result.get('experience_count')}\n")
            except Exception as e:
                print(f"  ⚠️ 经验插入失败: {e}\n")

    # ─── 还原 ─────────────────────────────

    def _replay_to_target(self, h: str, chain) -> bool:
        """重启 app + 走 chain 还原到 h, 失败返回 False"""
        from .replay import replay_chain_to_state
        return replay_chain_to_state(
            self._env, self._app_name, self._adb_path, self._console_port,
            chain, h, self._compute_hash,
        )

    # ─── 测 task (LLM) ─────────────────────────────

    def _test_method(self, method_or_task) -> tuple:
        """测一个 task (LLM 模式).
        返回 (actions, post_state, result)
            actions:    测这个 task 过程中产生的 action 列表 (用于 chain 增长)
            post_state: 测完后程序读到的 state
            result:     "pass" / "fail" / "skip"

        method_or_task 是 dict: {method, target_widget, description, procedure}
        """
        return self._test_method_llm(method_or_task)

    def _test_method_llm(self, method_or_task) -> tuple:
        """LLM 模式: 子循环, LLM 持续选 action 直到报 stop sentinel

        method_or_task 可以是:
        - dict: {"method": str, "target_widget": str, "description": str, "procedure": [str]}  (TaskGenerator)
        - str:  方法名 (兜底, 无 TaskGenerator 时)

        procedure (TaskGenerator 生成的 step-by-step 步骤) 透传给 planner,
        planner 不再需要从头构思步骤, 直接按 procedure 执行.
        """
        if self._planner is None:
            print(f"  ⚠️ 无 planner, 跳过")
            state = self._env.get_state(wait_to_stabilize=True)
            return ([], state, "skip")

        # 解析 method_or_task
        if isinstance(method_or_task, dict):
            method = method_or_task.get("method", "")
            test_task = method_or_task.get("description", method)
            procedure = method_or_task.get("procedure", [])
        else:
            method = str(method_or_task)
            test_task = method
            procedure = []

        # 测 task 之前重置 adapter (清空 action_history / reflection cache)
        # 防止跨 task token 累积爆 context
        if hasattr(self._planner.agent, "reset"):
            self._planner.agent.reset()

        from .planner import save_state_pixels, _is_stop_action

        actions = []
        result = "pass"  # 默认 pass, 子循环中可能被覆盖
        bug_baseline = len(self._llm_bug_log)  # 记录当前 bug 数, 用于判 pass/fail
        post_state = self._env.get_state(wait_to_stabilize=True)
        # prev 信息: 给 planner 做"反思+决策"用
        # ★ 第一步 (sub_step=0) 没有上一步动作, 不喂 prev 截图, 不做反思
        prev_screenshot = None
        prev_action = None

        for sub_step in range(self._llm_sub_step_cap):
            # 全局 cap 检查
            if (self._llm_global_action_cap
                    and self._llm_action_count >= self._llm_global_action_cap):
                print(f"  🛑 LLM 全局 cap 达到, 退出 task 子循环")
                break

            # 截图
            try:
                screenshot_path = save_state_pixels(
                    post_state, dir=str(self._output_dir / "llm_screenshots"),
                )
            except Exception as e:
                print(f"  ⚠️ 截图失败: {e}")
                break

            # LLM 决策 (计 1 次, 异常可重试)
            self._llm_action_count += 1
            print(f"  🤖 LLM step {sub_step + 1}/{self._llm_sub_step_cap} "
                  f"(全局 {self._llm_action_count}"
                  f"{f'/{self._llm_global_action_cap}' if self._llm_global_action_cap else ''})")
            action = None
            for retry in range(self._llm_retry + 1):
                try:
                    action = self._planner.step(
                        post_state, screenshot_path,
                        test_task=test_task,
                        procedure=procedure,
                        prev_screenshot=prev_screenshot,  # 合 reflect 用
                        prev_action=prev_action,           # 合 reflect 用
                    )
                    break  # 成功则跳出重试
                except Exception as e:
                    if retry < self._llm_retry:
                        wait = 2 ** retry  # 退避: 1s, 2s, 4s...
                        print(f"  ⚠️ LLM 调用失败 (第{retry + 1}次), {wait}s 后重试: {e}")
                        time.sleep(wait)
                    else:
                        print(f"  ⚠️ LLM 调用失败 ({self._llm_retry + 1} 次均失败): {e}")
                        action = None

            # stop / NOOP → LLM 报测完
            if action is None or _is_stop_action(action):
                print(f"  🤖 LLM 报 stop, task '{method}' 测完")
                break

            action_type = action.get("action_type", "?") if isinstance(action, dict) else "?"
            print(f"  🤖 LLM action: {action_type}")

            # 执行 (容错: LLM 返回格式可能不合 JSONAction)
            try:
                execute_action(self._env, JSONAction(**action))
            except Exception as e:
                print(f"  ⚠️ 执行失败: {e}")
                break

            time.sleep(1)
            # 更新 prev 信息: 当前 screenshot/action 给下一步用
            prev_screenshot = screenshot_path
            try:
                prev_action = dict(action) if isinstance(action, dict) else {}
            except Exception:
                prev_action = {}
            try:
                post_state = self._env.get_state(wait_to_stabilize=True)
            except Exception as e:
                print(f"  ⚠️ 获取 state 失败: {e}")
                break
            actions.append(dict(action))

            # 检查是否跳出目标 app (跳到系统设置/其他 app 等)
            try:
                out_of_app = self._is_out_of_app(post_state)
            except Exception as e:
                print(f"  ⚠️ _is_out_of_app 异常: {e}")
                out_of_app = False
            if out_of_app:
                print(f"  🚫 跳出目标 app ({self._app_name}), 强制终止 task (不存经验)")
                print(f"     state.app_name={getattr(post_state, 'app_name', 'N/A')}")
                self._llm_bug_log.append({
                    "source": "AppBoundary",
                    "text": f"Task navigated outside {self._app_name}",
                    "ts": datetime.datetime.now().strftime("%Y%m%d_%H%M%S"),
                })
                result = "out_of_app"  # 特殊标记, 不存 trace
                break

            # 抓 BugDetector 报告
            self._collect_llm_bugs()

        # 判 pass/fail: 当前 task 抓到新 bug → fail, 否则 pass
        new_bugs = len(self._llm_bug_log) - bug_baseline
        if result != "out_of_app":
            result = "fail" if new_bugs > 0 else "pass"
        print(f"  🧪 task '{method}' 结果: {result} "
              f"(actions={len(actions)}, new_bugs={new_bugs})")

        # ★ 清截图缓存 (防止长时间运行内存泄漏)
        from .planner import clear_screenshot_cache
        clear_screenshot_cache()

        # ★ 存 trace_storage (经验提取的原料); 跳出 app 的不存
        if result != "out_of_app":
            self._save_trace_storage(self._current_hash, method, test_task, result)

        return (actions, post_state, result)

    def _collect_llm_bugs(self) -> None:
        """从 planner.agent.trace 里收集 BugDetector 报的 bug"""
        if self._planner is None:
            return
        try:
            for entry in self._planner.agent.trace:
                if entry.get("types") == "BugDetector":
                    action = entry.get("action", {})
                    actions = action.get("actions", [])
                    for a in actions:
                        if isinstance(a, dict) and a.get("action_type") == "answer":
                            text = a.get("text", "")
                            # 去重 (trace 可能重复)
                            if any(b.get("text") == text for b in self._llm_bug_log):
                                continue
                            self._llm_bug_log.append({
                                "source": "BugDetector",
                                "text": text,
                                "ts": datetime.datetime.now().strftime("%Y%m%d_%H%M%S"),
                            })
                            print(f"  🐛 LLM 报 bug: {text[:80]}")
        except Exception:
            pass

    def _is_out_of_app(self, state) -> bool:
        """检查当前 state 是否仍在目标 app 内.

        复用 android_world 的 adb_utils.get_current_activity,
        比手动 dumpsys 解析更稳定.
        """
        # 1. 优先用 state 自带的 app_name (如果存在)
        state_app = getattr(state, "app_name", None)
        if state_app:
            return state_app != self._app_name

        # 2. 用 adb dumpsys 直接查前台 activity (比 adb_utils 更可靠)
        try:
            import subprocess
            result = subprocess.run(
                [self._adb_path, "shell", "dumpsys", "activity", "activities"],
                capture_output=True, text=True, timeout=5,
            )
            output = result.stdout
            # 找 "topResumedActivity" 或 "mResumedActivity" 行
            for line in output.splitlines():
                if "topResumedActivity" in line or "mResumedActivity" in line:
                    # 提取包名: ... u0 com.xxx.yyy/...
                    from GUITestBench.constant import APP2PACKAGE
                    target_pkg = APP2PACKAGE.get(self._app_name, self._app_name)
                    out = target_pkg not in line
                    if out:
                        print(f"     🔍 _is_out_of_app: target={target_pkg} not in focus → True")
                    return out
        except Exception as e:
            print(f"     ⚠️ _is_out_of_app 异常: {e}")
        return False

    def _get_candidates_text(self, state) -> str:
        """生成 candidates 的文本表示, 喂给 TaskGenerator."""
        lines = []
        for i, el in enumerate(candidates(state.ui_elements), 1):
            cls = short_class_name(getattr(el, "class_name", "") or "")
            text = (getattr(el, "text", "") or "").strip()
            desc = (getattr(el, "content_description", "") or
                    getattr(el, "content_desc", "") or "").strip()
            rid = (getattr(el, "resource_id", "") or
                   getattr(el, "resource_name", "") or "").strip()
            label = text or desc or f"(rid={rid[-20:]})" if rid else "(no text)"
            lines.append(f"[{i}] [{cls}] '{label}'")
        return "\n".join(lines)

    def _log_task_generator_output(self, h: str, result: dict) -> None:
        """把 TaskGenerator 输出存为 JSON 日志, 方便看生成结果."""
        import json as _json
        log_path = self._output_dir / "task_generator_logs"
        log_path.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        file = log_path / f"tasks_{h[:8]}_{ts}.json"
        try:
            with open(file, "w", encoding="utf-8") as f:
                _json.dump(result, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"  ⚠️ 写 TaskGenerator 日志失败: {e}")

    def _save_trace_storage(self, h: str, method: str, test_task: str, result: str) -> None:
        """把 adapter.trace 存为 trace_storage JSON, 为经验提取做准备.

        每个 task 测完后存一份, 包含:
        - metadata: hash / method / test_task / result / timestamp
        - trace: planner + actor + bug_detector 每步的完整记录
          (observation / thought / reflection / expectation / action)
        """
        if self._planner is None or not hasattr(self._planner.agent, "trace"):
            return
        import json
        trace_dir = self._output_dir / f"{self._app_name}" / f"{h}" / "trace_storage"
        trace_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        file = trace_dir / f"trace_{h[:8]}_{ts}.json"
        metadata = {
            "hash": h,
            "method": method,
            "test_task": test_task,
            "result": result,
            "timestamp": ts,
            "app_name": self._app_name,
        }
        bug_reports = []
        for t in self._planner.agent.trace:
            if not isinstance(t, dict):
                continue
            if t.get("types") == "BugDetector":
                for bug in (t.get("actions") or []):
                    if isinstance(bug, dict):
                        bug_reports.append(bug.get("text", ""))
        payload = {
            "metadata": metadata,
            "test_task": test_task,
            "trace": self._planner.agent.trace,
            "bug_reports": bug_reports,
        }
        try:
            with open(file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            print(f"  📦 trace 存到: {file.name} ({len(self._planner.agent.trace)} 步)")
        except Exception as e:
            print(f"  ⚠️ 写 trace_storage 失败: {e}")

    # ─── 总结 ─────────────────────────────

    def _summary(self, steps: int) -> dict:
        unique_hashes = set(self._tested_methods.keys()) | set(self._test_methods.keys())
        total_methods = sum(len(m) for m in self._tested_methods.values())
        bug_count = len(self._llm_bug_log)

        result = {
            "app_name": self._app_name,
            "steps": steps,
            "unique_states": len(unique_hashes),
            "tested_states": len(self._tested_states),
            "total_methods_tested": total_methods,
            "bug_count": bug_count,
            "test_methods": {h: list(m) for h, m in self._test_methods.items()},
            "tested_methods": {h: list(m) for h, m in self._tested_methods.items()},
            "replay_failures": {h: list(m) for h, m in self._replay_failures.items()},
            "revert_chains": {
                h: self._revert_chains.get(h, [])
                for h in (self._tested_methods.keys() | self._test_methods.keys())
            },
            "llm_bug_log": list(self._llm_bug_log),
            "llm_action_count": self._llm_action_count,
            "replay_failure_log": list(self._replay_failure_log),
        }

        print(f"\n{'='*60}")
        print(f"探索完成")
        print(f"{'='*60}")
        print(f"  总步数:        {steps}")
        print(f"  运行时间:      {(time.time() - self._start_time) / 60:.1f} 分钟" if self._start_time else "")
        print(f"  唯一 state:    {len(unique_hashes)}")
        print(f"  已测/探完:     {len(self._tested_states)} (永不再入队)")
        print(f"  测试任务总数:  {total_methods}")
        print(f"  🐛 Bug 数:      {bug_count}")
        print(f"  🤖 LLM step:   {self._llm_action_count}")
        print()
        if self._llm_bug_log:
            print(f"  LLM Bug 列表:")
            for i, bug in enumerate(self._llm_bug_log, 1):
                print(f"    [{i}] [{bug.get('source', '?')}] {bug.get('text', '?')[:80]}")
        print()
        print(f"  各 state 详情:")
        for h in unique_hashes:
            pending = self._test_methods.get(h, [])
            done = self._tested_methods.get(h, [])
            fail = self._replay_failures.get(h, [])
            total = len(pending) + len(done) + len(fail)
            status = "✓" if not pending else ("⚠" if fail else "✗")
            chain_len = len(self._revert_chains.get(h, []))
            # done 是 task dict, 提取 method 名打印
            done_names = [d.get("method", str(d)) if isinstance(d, dict) else d for d in done]
            print(f"    {status} {h[:8]}... tested={len(done)}/{total}  chain={chain_len}  done={done_names}")

        out_file = self._output_dir / f"{self._app_name}_v1_result.json"
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"\n  结果保存到: {out_file}")

        return result
