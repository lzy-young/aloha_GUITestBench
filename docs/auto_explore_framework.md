# 自动探索框架总结与流程图（论文级）

> 历史框架说明（2026-10-10 标记）：本文描述旧 BFS 探索实现，供对照与回退。新默认链路使用双 Agent 连续场景探索，启动与文件职责见 [使用说明](../dual_agent_explore/README.md) 和 [人工验收指南](../dual_agent_explore/FILES_AND_ACCEPTANCE_GUIDE.md)，设计要求见 [重构计划](dual_agent_refactor_plan.md)。

> 对应代码：`auto_explore_v1/`（核心 `core.py`），配套设计文档 `design.md`、`proposal.md`、`experience_manager.md`、`experience_db.md`。

---

## 一、一句话定位

这是一个 **经验引导（Experience-Guided）的 LLM 驱动 Android GUI 自动测试探索框架**：把「探索」与「测试」合一（*Testing = Exploration*），以 BFS 状态队列为骨架，用 LLM 完成「状态观察 → 测试任务生成 → 逐步决策执行 → 经验总结」，并通过一个**向量化的可自演进经验库**跨状态、跨 App 复用「如何在这个界面上发现 bug」的知识。

---

## 二、核心思想（Insight）

传统 GUI 测试是「先探索建图 → 再生成场景重放」，存在大量路径重复。本框架吸收 NCFB 的闭环思路，将两阶段压缩为一个在线闭环：

```
Exploration + Testing  →  Exploration = Testing（在线一次完成）
```

知识表达从「状态迁移」（`State → Next State`）升级为「测试方法」（`State → Test Method`），目标是学习「测试人员如何发现 bug」，而非「测试人员如何操作」。

---

## 三、总体架构（三层 + 一库）

| 层次 | 模块 | 职责 |
|---|---|---|
| **探索调度层** | `core.py` / `enqueue.py` / `replay.py` / `chain.py` | BFS 主循环、入队去重、卡死防护、chain 重放还原 |
| **LLM 决策层** | `task_generator.py` / `planner.py` / `prompts.py` | 观察、生成测试任务、逐步决策执行 |
| **经验闭环层** | `experience_manager.py` / `experience_extractor.py` | 经验提取、向量检索、LLM 合并决策、入库 |
| **经验库** | ChromaDB（向量）+ `state_XXX.json`（全文） | 可自演进、跨状态跨 App 复用的测试知识 |
| **环境层** | `env.py` / `actions.py` / `filter.py` / `dump.py` | 模拟器连接、App 准备、adb 动作执行、候选元素过滤、死路 dump |

---

## 四、核心数据结构（BFS 两态去重）

```
_state_queue     : deque[(hash, chain)]    # 待测状态队列（不存 state，出队时 replay 现取）
_in_queue        : set[hash]               # 队列中（中间态）
_tested_states   : set[hash]               # 已测完（永久，永不重入队）
_revert_chains   : dict[hash -> chain]     # 从初始态到达该 hash 的操作序列
_test_methods    : dict[hash -> [task]]    # 每个 hash 的待测任务队列
_tested_methods  : dict[hash -> [task]]    # 每个 hash 的已测任务历史
_replay_failures : dict[hash -> [task]]    # replay 失败跳过的任务
```

**BFS 推进的唯一来源**：测某个 task 后跳到新 hash（`post_h != h` 且未见过）→ 入队，chain 随之增长。

**状态指纹**（`state_fingerprint.py` v2.4）：结构化 MD5 哈希，忽略坐标/状态字段，列表项子树归一化、输入框内容忽略，从而对滚动/输入内容鲁棒。

---

## 五、核心算法流程

### 5.1 主循环（BFS）

```
初始 state 入队
   ↓
while 队列非空 and 未到步数上限:
    h, chain = 队列出队
    测 state 完全(h)：observe→retrieve→generate → 逐个测 task
        - 测 task 跳出到新 hash → 入队（chain 增长）
    state 测完 → 总结经验入经验库
```

### 5.2 测一个 state（`_test_state_completely`）

```
observe   : LLM 观察 → state_summary {page_pattern, description}
retrieve  : state_summary → 经验库向量检索相似 state 经验（过滤 < 阈值）
generate  : LLM 生成 test_tasks [{method, target_widget, description, procedure}]
   ↓
replay 还原到 h（重启 app + 走 chain）
   ↓
while 有待测 task:
    replay 还原到 h
    测 task（LLM 子循环，逐步决策执行直到 stop sentinel）
    测完 pop；跳出新 hash → 入队
```

### 5.3 测一个 task（`_test_method_llm` 子循环）

```
sub_step = 0..sub_step_cap:
    截图 → planner.step(state, screenshot, test_task, procedure, prev...) → action
    stop / NOOP → task 测完，break
    执行 action（adb）
    检查是否跳出 app → out_of_app 强制终止
    抓 BugDetector 报告
判 pass/fail：抓到新 bug → fail
存 trace_storage（经验提取原料）
```

### 5.4 经验闭环（`ExperienceManager.ingest_state`）

```
state 测完的多个 trace_*.json
   ↓
extract : LLM 逐 trace 提取 delta experience（1~2 条）
   ↓
merge   : 多 delta 按界面归并（同 state）
   ↓
retrieve: state_summary → ChromaDB 向量 Top-K
   ↓
decide  : 相似度阈值 + 单次 LLM 决策 MERGE / CREATE_NEW_STATE
   ↓
update  : 合并写 state_XXX.json（MERGE 时同步更新向量）
```

---

## 六、论文级流程图

### 6.1 总体闭环图（Mermaid）

```mermaid
flowchart TB
    subgraph ENV["环境层 Environment"]
        EMU["Android 模拟器<br/>AppEnvironmentManager"]
        ADB["adb 动作执行<br/>execute_adb_action"]
        FILTER["候选元素过滤<br/>candidates()"]
    end

    subgraph SCHED["探索调度层 Scheduler"]
        BFS["BFS 状态队列<br/>(hash, chain)"]
        DEDUP["两态去重<br/>in_queue / tested_states"]
        STUCK["卡死防护 / 时间预算"]
        REPLAY["chain 重放还原<br/>replay_chain_to_state"]
        FINGER["状态指纹 v2.4<br/>state_fingerprint"]
    end

    subgraph LLM["LLM 决策层 Decision"]
        OBS["observe<br/>观察生成 state_summary"]
        RETR["retrieve<br/>检索相似经验"]
        GEN["generate<br/>生成 test_tasks"]
        PLAN["planner 逐步决策<br/>(reflect + decide + act)"]
        BUG["BugDetector<br/>缺陷检测"]
    end

    subgraph EXP["经验闭环层 Experience Loop"]
        EXTRACT["extract<br/>trace → delta 经验"]
        MERGE["merge<br/>同界面归并"]
        DECIDE["LLM 合并决策<br/>MERGE / CREATE"]
        DB[("经验库<br/>ChromaDB 向量 +<br/>state_XXX.json 全文")]
    end

    EMU --> BFS
    BFS --> DEDUP --> FINGER
    BFS --> OBS
    OBS --> RETR --> DB
    RETR --> GEN --> PLAN
    PLAN --> ADB --> EMU
    PLAN --> BUG
    BUG -->|新 bug| REPLAY
    REPLAY --> BFS
    BFS -->|state 测完| EXTRACT
    EXTRACT --> MERGE --> DECIDE --> DB
    DB -.->|跨状态/跨 App 复用| RETR
```

### 6.2 主循环 + 任务子循环图（Mermaid）

```mermaid
flowchart TB
    START(["开始"]) --> INIT["初始 state 入队"]
    INIT --> POP{"队列非空<br/>且未到上限?"}
    POP -- 否 --> SUM["输出总结<br/>(states/methods/bugs)"]
    POP -- 是 --> DEQ["出队 (h, chain)"]
    DEQ --> OBS["observe → state_summary"]
    OBS --> RETR["retrieve 相似经验"]
    RETR --> GEN["generate test_tasks"]
    GEN --> REPLAY["replay 还原到 h"]
    REPLAY --> TASK{"有待测 task?"}
    TASK -- 否 --> INGEST["总结经验入经验库"]
    INGEST --> POP
    TASK -- 是 --> TEST["测 task：LLM 子循环"]
    TEST --> NEW{"跳出新 hash?"}
    NEW -- 是 --> ENQ["入队 (chain 增长)"]
    ENQ --> TASK
    NEW -- 否 --> TASK
```

### 6.3 经验闭环图（Mermaid）

```mermaid
flowchart LR
    TRACE["trace_*.json<br/>(一个 state 的多个 trace)"] --> EX["extract<br/>LLM 提取 delta 经验"]
    EX --> MG["merge 同界面归并"]
    MG --> RT["retrieve<br/>ChromaDB Top-K"]
    RT --> TH{"相似度阈值"}
    TH -- "< 0.75" --> CR["CREATE_NEW_STATE"]
    TH -- "≥ 0.75" --> DCD["单次 LLM 决策"]
    DCD -- MERGE --> MRG["合并写 state_XXX.json<br/>同步向量"]
    DCD -- CREATE --> CR
    CR --> DB[("经验库")]
    MRG --> DB
```

---

## 七、关键设计原则

| 原则 | 体现 |
|---|---|
| 探索=测试 | 单次在线闭环，无「先建图再重放」冗余 |
| 严格 BFS | state 入队 → 测完所有 task → 出队 |
| 两态去重 | `in_queue` / `tested_states` 二选一，永不复测 |
| 强制还原 | 每 task 前 replay chain 还原，保证在目标 state 上测 |
| 覆盖率优先 | 接受一定 token 重复，不接受漏测 |
| 经验自演进 | 每 state 测完即提取经验入库，后续 state 检索复用 |
| 阈值+LLM 合并 | 向量相似度粗筛 + 单次 LLM 语义合并，省 token 且鲁棒 |
| App 边界防护 | `_is_out_of_app` 跳出即终止，避免污染经验 |
| 预算控制 | 步数/时间/LLM 调用上限 + 卡死防护 |

---

## 八、产出物

| 产出 | 位置 |
|---|---|
| 探索结果 | `experiments-explore-v1/<app>_v1_result.json` |
| 状态截图 | `experiments-explore-v1/llm_screenshots/` |
| 任务生成日志 | `experiments-explore-v1/task_generator_logs/` |
| 每 task trace | `experiments-explore-v1/<app>/<hash>/trace_storage/trace_*.json` |
| 经验库 | `experiments-explore-v1/experience_db/state_*.json` + `.chroma/` |
| 死路 dump | `experiments-explore-v1/dead_end_dumps/` |
