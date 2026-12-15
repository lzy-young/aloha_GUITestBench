# GUI Testing 探索阶段设计文档（最终版）

> 历史设计（2026-10-10 标记）：本文描述保留的旧 `auto_explore_v1/`，其中 BFS、任务间强制恢复和旧 Planner／Actor 不属于新链路。当前实现以 [双 Agent 使用说明](dual_agent_explore/README.md) 和 [重构计划](docs/dual_agent_refactor_plan.md) 为准。

> 配套 `proposal.md` 使用。聚焦 exploration 阶段的工程实现细节。
> 核心方案：**测试任务 BFS + 强制回退续测 + 元组去重 (page_hash, task_history)**。

## 1. 核心架构

**严格 BFS 遍历**：
- state 入队 → 测完所有 method（强制回退续测）→ 出队
- 转移到新 state → 入队
- 已测完 / 在队列中 → 不入队

**基于 (page_hash, task_history) 元组的去重**：
- 同一页面骨架不同测试场景（滚动/搜索/返回/输入）→ 视为不同 state，分别入队
- 同一 (hash, task_history) 第二次到达 → 跳过
- 跨页同组件（如 Drawer）→ task_history 不同 → 不漏测
- 优先保证 bug 覆盖率，接受一定 token 重复

**两阶段执行 test method**：
- 阶段 1：LLM 生成 NL 步骤序列（规划层）
- 阶段 2：循环把 NL 翻译成 action 并执行（执行层）

**Per-app session 隔离**：
- 启动时清空 state_queue / tested_methods / task_history
- KB 跨 app 共享（state_type 通过 LLM 语义统一）

## 2. 数据结构

```python
from collections import defaultdict, deque

class AutoExplorer:
    # BFS 队列
    _state_queue: deque                              # [((state_id, task_history), state), ...]
    
    # 状态管理
    _in_queue: set[tuple[str, str]]                  # 防止重复入队: {(state_id, task_history), ...}
    _state_method_count: dict[tuple[str, str], int]  # (state_id, task_history) → expected method 数
    
    # 任务级去重（唯一去重机制）
    _tested_methods: dict[tuple[str, str], set[str]]  # (state_id, task_history) → {method, ...}
    
    # 当前 task 路径（从根到当前 state 的任务序列）
    _task_history: list[str]                         # ["点列表第3项", "点收藏"] 等
    
    # 语义 cache
    _state_type_cache: dict[tuple[str, str], str]    # (state_id, task_history) → "LoginPage"
    
    # 知识库（跨 app 共享，per-session 不清空）
    _kb: dict[str, list[str]]                        # "LoginPage" → ["empty input", ...]
```

## 3. 核心算法

### 3.1 状态指纹（结构哈希 v2.1）

```python
import hashlib

def _state_fingerprint(self, state) -> str:
    """
    结构哈希 v2.1: 状态指纹
    - 忽略坐标、状态字段（checked/enabled/selected/focused）
    - 签"非装饰"节点（text/content_desc 非空, 或 clickable/checkable）
    - 多属性签名: class + package + resource_id + text + content_desc + is_clickable + is_checkable
    - v2.1 修复 v2 的 bug: 部分 app 把 clickable 放在父 ViewGroup,
      子节点 is_clickable=False, 仅靠 clickable 过滤会漏掉所有节点
    """
    sigs = []
    for el in state.ui_elements:
        # 过滤纯装饰节点
        if not (el.is_clickable or el.is_checkable
                or (el.text or "").strip()
                or (el.content_desc or "").strip()):
            continue
        sig = (
            el.class_name or "",
            el.package or "",
            el.resource_id or "",
            (el.text or "")[:30],
            el.content_desc or "",
            str(bool(el.is_clickable)),
            str(bool(el.is_checkable)),
        )
        sigs.append("|".join(sig))
    payload = "\n".join(sorted(sigs))
    return hashlib.md5(payload.encode()).hexdigest()[:16]
```

**使用时机**：仅在 method 边界（进入/完成时），方法内不依赖 hash 稳定性。

### 3.2 KB retrieve + LLM 语义命名

```python
def _get_state_type(self, state) -> str:
    """
    LLM 语义命名（首次遇到时调一次, 后续 cache）
    """
    key = self._get_visited_key(state)
    if key in self._state_type_cache:
        return self._state_type_cache[key]
    
    # 首次遇到 → 调 LLM
    state_type = self._llm.classify_state(state)  # "LoginPage"
    self._state_type_cache[key] = state_type
    return state_type

def _retrieve_test_methods(self, state) -> list[str]:
    """
    从 KB 检索 test methods
    合并具体 page type + 通用 widget type
    """
    state_type = self._get_state_type(state)
    methods = set(self._kb.get(state_type, []))
    
    # 加上 widget 通用 methods
    widget_types = self._extract_widget_types(state)  # ["TextInput", "Button"]
    for wt in widget_types:
        methods.update(self._kb.get(wt, []))
    
    return list(methods)

def _get_visited_key(self, state) -> tuple[str, str]:
    """
    生成 visited 集合的 key: (page_hash, task_history)
    
    同一个页面骨架, 不同 task 路径 → 不同 key → 不同测试场景
    例子:
      - 初始列表页        → ("a3f2e1", "[]")
      - 搜索'鸡'后的列表  → ("a3f2e1", "[搜索'鸡']")
      - 从详情返回的列表  → ("a3f2e1", "[点列表第3项, 点返回]")
    """
    state_id = self._state_fingerprint(state)
    return (state_id, str(self._task_history))
```

### 3.3 主循环

```python
def explore(self):
    """BFS 主循环"""
    state = self._env.get_state()
    self._task_history = []  # 启动时清空
    self._enqueue_if_new(state)
    
    while self._state_queue and not self._budget_exhausted():
        key, state = self._state_queue.popleft()
        self._in_queue.discard(key)
        
        # 1. 测完当前 state 所有 method（强制回退续测）
        final_state = self._test_state_completely(key, state)
        
        # 2. 转移到下一站
        self._transition(key, final_state)
```

### 3.4 严格测完一个 state

```python
def _test_state_completely(self, key, state):
    """
    严格测完所有 method 才能退出
    方法完成后强制回退到 entry state
    """
    methods = self._retrieve_test_methods(state)
    self._state_method_count[key] = len(methods)
    finished = self._tested_methods[key]
    current_state = state
    entry_hash = key[0]  # 只比较 hash 部分
    
    while True:
        candidates = [m for m in methods if m not in finished]
        if not candidates:
            return current_state  # 全部测完
        
        method = candidates[0]
        # 记录 task, 完成后移除
        self._task_history.append(method)
        # 两阶段执行
        current_state = self._execute_test_method(current_state, method)
        self._task_history.pop()  # 测完一个 method 弹栈
        finished.add(method)
        
        # 强制回退到 entry state（如果跳走了）
        if self._state_fingerprint(current_state) != entry_hash:
            current_state = self._revert_to_entry_state(current_state, entry_hash)
```

### 3.5 两阶段执行 test method

```python
def _execute_test_method(self, state, method):
    """
    阶段 1: LLM 生成 NL 步骤
    阶段 2: 循环把 NL 翻译成 action + 执行
    """
    # 阶段 1
    nl_steps = self._llm.generate_nl_steps(state, method)
    # 返回: ["点 username", "不输入", "点 Login", "观察"]
    
    # 阶段 2
    current_state = state
    for nl in nl_steps:
        action = self._llm.nl_to_action(current_state, nl)
        if action:  # 跳过"观察"类无 action 步骤
            current_state = self._env.execute(action)
    
    return current_state
```

### 3.6 强制回退

```python
def _revert_to_entry_state(self, current_state, target_state_id):
    """
    强制回到 entry state
    """
    # 方法 1: LLM 生成回退 actions
    target_type = self._state_type_cache.get(
        (target_state_id, str(self._task_history)),
        "UnknownPage"
    )
    revert_plan = self._llm.generate_revert_actions(
        current_state=current_state,
        target_state_type=target_type,
    )
    state = current_state
    for action in revert_plan:
        state = self._env.execute(action)
    
    # 验证回到目标
    if self._state_fingerprint(state) == target_state_id:
        return state
    
    # 方法 2: replay 路径兜底
    return self._replay_to(target_state_id)
```

### 3.7 转移到下一站

```python
def _transition(self, key, state):
    """
    从 LLM 候选 actions 中选 best
    执行 action 后, 把 action 名追加到 task_history 后入队
    """
    candidates = self._llm.suggest_exploration_actions(state)
    
    if not candidates:
        return  # dead end
    
    # Best-First 选 action
    action = self._pick_best(candidates)
    # 推 task_history, 使下一个 state 拥有正确的"如何到达"信息
    self._task_history.append(action.semantic_name)
    next_state = self._env.execute(action)
    self._enqueue_if_new(next_state)
```

### 3.8 入队决策

```python
def _enqueue_if_new(self, state):
    """
    已测完 / 在队列中 → 不入队; 否则入队
    key 是 (page_hash, task_history) 元组
    """
    key = self._get_visited_key(state)
    if key in self._in_queue:
        return
    if self._is_fully_tested(key):
        return
    self._state_queue.append((key, state))
    self._in_queue.add(key)

def _is_fully_tested(self, key):
    expected = self._state_method_count.get(key, 0)
    tested = len(self._tested_methods.get(key, set()))
    return expected > 0 and tested >= expected
```

### 3.9 状态去重策略（核心）

**核心原则**: bug 覆盖率 > 去重效率, 接受一定重复, 不接受漏测.

**visited key 公式**: `(page_hash, task_history)` 元组

| 字段 | 作用 | 特点 |
|------|------|------|
| `page_hash` | 区分"不同页面骨架" | 用 v2.1 结构 hash |
| `task_history` | 区分"同一页的不同测试场景" | 从根到当前的 task 序列 |

**示例**:

| 场景 | visited key | 说明 |
|------|------------|------|
| 初始列表页 | `("a3f2e1", "[]")` | 没做任何操作进入 |
| 搜索"鸡"后的列表 | `("a3f2e1", "[搜索'鸡']")` | task_history 不同 |
| 从详情返回的列表 | `("a3f2e1", "[点列表第3项, 点返回]")` | 任务路径不同 |
| 点列表第 3 项 → 详情 | `("b7c4d9", "[点列表第3项]")` | page_hash 不同 |

**解决的 bug**:

| 问题 | 解决方式 |
|------|----------|
| 滚动列表导致 hash 变 → 误判为新页 | task_history 区分场景, 不会和"未滚动"撞 |
| 搜索后清空 → 误判为新页 | task_history 区分, 不会和"初始列表"撞 |
| 跨页同组件（如 Drawer）漏测 | task_history 不同, 不会因 hash 相同而漏测 |
| 输入框输入文本 → 误判为新页 | 输入是 method 内部动作, 不影响 method 间的去重 |

**task_history 维护时机**:
- 进入新 state 前: 把触发跳转的 action 名 append 到 `_task_history`
- 完成一个 method 后: pop 栈顶 (回到原 state)
- session 启动: 清空 `_task_history` (= `[]`)

**注意事项**:
- `task_history` 不参与 hash 计算 (hash 只看 UI 树)
- 同一 `(hash, history)` 第二次到达 → 跳过 (避免无限循环)
- 不同 `(hash, history)` → 都入队测试 (接受 token 重复)

## 4. KB 结构

```python
_kb = {
    # 具体 page type
    "LoginPage": ["empty input", "invalid password", "boundary length", "session persistence"],
    "SearchPage": ["empty query", "special char", "long query", "sql injection"],
    "CartPage": ["modify quantity", "delete item", "restore item", "price consistency"],
    
    # 通用 widget type
    "TextInput": ["empty input", "boundary length", "special character", "sql injection"],
    "ListView": ["scroll to end", "tap first item", "search filter"],
    "Button": ["rapid tap", "long press", "tap during loading"],
}
```

## 5. LLM Prompt 类型

| Prompt | 输入 | 输出 | 调用时机 |
|---|---|---|---|
| `classify_state` | state (screenshot + UI tree) | "LoginPage" | 首次遇到新 state |
| `generate_nl_steps` | state + test_method | ["点 X", "输 Y", ...] | 测每个 method |
| `nl_to_action` | state + 单个 nl_step | action dict | method 内每步 |
| `suggest_exploration_actions` | state | [action, action, ...] | 当前 state 测完后 |
| `pick_best` | [actions] | 单个 action | Best-First 选 |
| `generate_revert_actions` | current_state + target_type | [action, ...] | 强制回退时 |

## 6. 数据流

```
START
  ↓
[1] initial state → _enqueue_if_new
  ↓
[2] _state_queue.popleft → (state_id, state)
  ↓
[3] _test_state_completely:
      while candidates:
        nl_steps = llm.generate_nl_steps        # 阶段 1
        for nl in nl_steps:
          action = llm.nl_to_action             # 阶段 2
          if action: state = env.execute(action)
        finished.add(method)
        if jumped: state = revert_to_entry_state
  ↓
[4] _transition:
      candidates = llm.suggest_exploration_actions
      action = pick_best(candidates)
      next_state = env.execute(action)
      _enqueue_if_new(next_state)
  ↓
回到 [2]
```

## 7. 关键设计原则

| 原则 | 体现 |
|---|---|
| 严格 BFS | state 入队 → 测完所有 method → 出队 |
| 强制回退 | 方法完成后立即回 entry state |
| 元组去重 | `(page_hash, task_history)` 唯一标识一个测试场景 |
| 覆盖率优先 | 接受一定 token 重复, 不接受漏测 |
| 双层 KB | 具体 page type + 通用 widget type |
| Per-app session 隔离 | 启动时清空 state_queue / tested_methods / task_history |
| KB 跨 app 共享 | state_type 通过 LLM 语义统一 |

## 8. 实施成本

| 模块 | 行数 |
|---|---|
| `_state_fingerprint` 结构哈希 v2 | 10 |
| `_enqueue_if_new` + `_is_fully_tested` | 10 |
| `_test_state_completely` 严格测完 | 15 |
| `_execute_test_method` 两阶段 | 15 |
| `_revert_to_entry_state` | 10 |
| `_transition` 转移到下一站 | 7 |
| `_get_state_type` + `_retrieve_test_methods` | 15 |
| **总计** | **~80 行** |

加上 KB 初始化和 prompt 模板约 50 行，**总计 ~130 行**。

## 9. Phase 1 验证

**目标**：跑 1-2 个 APK，验证完整链路。

**APK 选择**：
- broccoli（简单 app）
- AnkiDroid（中等复杂度）

**手动 KB 初始化**（Phase 1）：
```python
self._kb = {
    "LoginPage": ["empty input", "invalid password"],
    "SearchPage": ["empty query", "special characters"],
    "ListView": ["scroll to end", "tap first item"],
    "TextInput": ["empty input", "boundary length"],
    "Button": ["rapid tap"],
}
```

**成功标准**：
- 30 分钟内 State Coverage ≥ 15 个 state
- 无卡死（无 ping-pong 超过 5 次）
- 测过的 method 数 ≥ 30

## 10. 后续 Phase

| Phase | 内容 |
|---|---|
| 1 | 手动 KB + 完整链路验证 |
| 2 | 自动从 tester demo 提取 KB |
| 3 | BGE embedding + 向量检索 |
| 4 | 对照实验（vs Random/DFS/BFS） |

## 11. 跟 Proposal 的对应

| Proposal 概念 | 本方案 |
|---|---|
| Tester-Guided BFS §7 | BFS 队列 + KB retrieve |
| Best-First Testing §7 | `_pick_best` + LLM 评估 |
| State Type 抽象 §3 §8 | `_get_state_type` LLM 命名 |
| Reusable Knowledge §4 | KB 两层结构（具体+widget） |
| State Coverage §4 | `_in_queue` + `_tested_methods` |
| Bug Discovery §6 | BugDetector 旁路调用 |
| Knowledge Mining §5 | Phase 2 实现 |

## 12. 配置项

```python
EXPLORE_CONFIG = {
    "hash_method": "structural_v2",       # 状态指纹
    "search_strategy": "best_first",      # best_first / bfs / dfs
    "session_isolation": "per_app",       # 启动时清空
    "max_revert_attempts": 3,             # 强制回退最大尝试
    "dead_end_threshold": 5,              # 死循环阈值
}
```

## 13. 决策演化记录

| 方案 | 决策点 | 结论 |
|---|---|---|
| 去重粒度 | action vs 任务 | 任务级（method） |
| 去重层数 | 单层 vs 双层 | 单层任务级（简化） |
| Hash 方案 | phash vs 结构 vs LLM | 结构哈希 v2.1 + LLM cache |
| 执行方式 | 一次性 vs 逐步 vs 两阶段 | 两阶段（NL + action） |
| 遍历策略 | DFS vs BFS vs Best-First | 严格 BFS + Best-First action 选 |
| 跳转处理 | 强制回退 vs pending | 强制回退续测 |
| 入队决策 | 多条件 vs 简化为 2 种 | 已测完 / 在队列中 → 不入队 |
| Session 隔离 | 全局 vs per-app | per-app 启动清空 |
| KB 共享 | 全局 vs 跨 app | 跨 app 共享（LLM 语义统一） |
| 去重粒度 | 页面 vs 组件 vs 路径 | `(page_hash, task_history)` 元组 |
| 去重复杂度 | 单层 vs 双层 | 单层（hash 区分骨架 + task 区分场景） |

## 14. 开发阶段规划

总时长 **6.5 周**，分 4 个 Phase。

### Phase 1: 基础链路验证（2 周）

**目标**：手动 KB + 完整 BFS 链路跑通

| Day | 任务 | 产出 |
|---|---|---|
| 1-2 | 实现 `_state_fingerprint` 结构哈希 v2 | `state_fingerprint.py` + 单元测试 |
| 3-4 | 实现 BFS 队列 + `_test_state_completely` | `auto_explore.py` 主循环 |
| 5 | 实现 `_enqueue_if_new` + `_is_fully_tested` | 入队决策逻辑 |
| 5 | 手动 KB 初始化（5-10 个 state_type） | `kb_v1.json` |
| 6-7 | 实现 `_execute_test_method` 两阶段（generate_nl_steps + nl_to_action） | 2 个 LLM prompt 模板 |
| 8-9 | 实现 `_revert_to_entry_state` 强制回退 | 回退逻辑 |
| 10 | 跑 broccoli 验证 | State Coverage 报告 |

**成功标准**：
- 跑通 1 个 APK，30 分钟内访问 ≥ 10 个 state
- 测过 ≥ 20 个 method
- 无严重卡死

**工时**：~50 小时

### Phase 2: 稳健性 + 边界 case（1 周）

**目标**：处理崩溃、回退失败、超时等边界情况

| Day | 任务 | 产出 |
|---|---|---|
| 11 | 崩溃检测 + app 重启机制 | crash 恢复逻辑 |
| 12 | 回退失败处理（多次 retry + 上层兜底） | `max_revert_attempts=3` |
| 13 | Budget 控制（时间 / 步数） | 探索预算管理 |
| 14 | 跑 2-3 个 APK（broccoli / AnkiDroid / OpenTracks） | 多 app 验证报告 |

**工时**：~20 小时

### Phase 3: 知识库自动构建（2 周）

**目标**：从 tester demo 自动提取 KB

| Day | 任务 | 产出 |
|---|---|---|
| 15-16 | Tester demo 解析（截屏 + action 日志） | `demo_loader.py` |
| 17-19 | LLM 分析 demo 提取 (state_type, test_methods) | `extract_kb.py` + prompt |
| 20 | KB 入库 + 去重 | `build_kb.py` |
| 21-22 | 人工标注对照实验（mining vs manual） | F1 评估 |
| 23-24 | 跑多 app 验证 mining 质量 | 多 app State Coverage 对比 |
| 25-26 | KB 持续更新机制（在线 mining） | self-evolving KB |

**工时**：~50 小时

### Phase 4: 对照实验 + 论文准备（1.5 周）

**目标**：完成 proposal §4 evaluation

| Day | 任务 | 产出 |
|---|---|---|
| 27-28 | 实现 Random / DFS / BFS baseline | 3 个 baseline 策略 |
| 29-30 | 跑对照实验（5-10 个 APK） | 实验数据 |
| 31-32 | 计算指标（Bug Discovery / State Coverage / Time-to-Bug） | 评估报告 |
| 33-35 | 论文图表 + 写作 | 论文初稿 |

**工时**：~40 小时

### 总览

| Phase | 时长 | 主要交付 |
|---|---|---|
| 1 | 2 周 | 基础链路 + 1 APK 验证 |
| 2 | 1 周 | 稳健性 + 多 APK |
| 3 | 2 周 | 自动 KB 构建 |
| 4 | 1.5 周 | 对照实验 + 论文 |
| **总计** | **6.5 周** | **完整 framework + 论文初稿** |

### 关键里程碑

```
Week 2 末:  Phase 1 完成 → 决定是否继续
Week 3 末:  Phase 2 完成 → framework 稳定
Week 5 末:  Phase 3 完成 → KB 自动化
Week 6.5 末: 全部完成
```

### 风险点

| 风险 | 影响 | 缓解 |
|---|---|---|
| LLM 成本爆炸 | Phase 1 跑不起 | 减少 nl_to_action 调用，改用 planner 已有接口 |
| 强制回退失败率高 | 状态机死锁 | 加 fallback：完全重启 app |
| KB mining 质量差 | retrieve 失效 | Phase 1 用手动 KB 兜底 |
| APK 跑不通 | 验证延期 | 多准备 5-10 个 APK |

### 与现有 `auto_explore.py` 的关系

| 阶段 | 策略 |
|---|---|
| Phase 1 | 在现有 `auto_explore.py` 基础上加新模块（不重写） |
| Phase 2 | 改 `auto_explore.py` 主循环 |
| Phase 3 | 新建 `kb_builder/` 目录 |
| Phase 4 | 新建 `baselines/` 目录 |
