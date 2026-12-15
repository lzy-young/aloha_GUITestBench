
# 📘 GUI Testing Agent - Experience Retrieval & System Design (Final Spec)

> 历史经验检索设计（2026-10-10 标记）：本文中的旧任务生成及 Agent 划分不作为新链路要求。当前经验召回、场景总结和模型接入见 [人工验收指南](dual_agent_explore/FILES_AND_ACCEPTANCE_GUIDE.md) 与 [重构计划](docs/dual_agent_refactor_plan.md)。

---

# 0. System Overview

This system is a **task-driven GUI testing agent with auto-generated tasks**.

Core loop:

```
UI Tree
  ↓
Task Generator (UI-driven)
  ↓
Experience Retrieval (CORE MODULE)
  ↓
Planning (macro-policy)
  ↓
Execution
  ↓
Experience Update
```

---

# 1. Experience KB Design (Data Structure)

## 1.1 Purpose

Experience KB stores:

> reusable testing strategies (macro-policy) conditioned on UI structure

NOT raw logs, NOT tasks.

---

## 1.2 Experience Entry Schema

```json
{
  "experience_id": "exp_login_001",

  "task_type": "login",

  "ui_signature": {
    "screen_type": "auth_page",
    "key_elements": [
      "username_input",
      "password_input",
      "login_button"
    ],
    "layout_hint": "center_form"
  },

  "macro_policy": [
    {
      "step": "click username input",
      "target_type": "input",
      "expected_effect": "focus"
    },
    {
      "step": "type username"
    },
    {
      "step": "click password input"
    },
    {
      "step": "type password"
    },
    {
      "step": "click login button",
      "expected_effect": "navigate"
    }
  ],

  "preconditions": ["login page visible"],
  "postconditions": ["dashboard visible"],

  "failure_modes": [
    {
      "symptom": "button not responding",
      "fix": "scroll + retry click"
    }
  ],

  "reliability_score": 0.93,

  "usage_stats": {
    "hit_count": 42,
    "success_count": 39
  },

  "created_at": "2026-07-06",
  "last_updated": "2026-07-06"
}
```

---

## 1.3 Key Design Principles

### ✔ ui_signature（关键）

必须是**结构化 UI 表示**，不能是页面名。

例子：

```
[input, input, button]
```

❌ 错误：

```
LoginPage
```

---

### ✔ macro_policy

- 抽象动作序列
- 可复用策略
- 不是原始轨迹

---

### ✔ failure_modes

用于：

- bug detection
- recovery hint

---

### ✔ reliability_score

用于：

- retrieval ranking
- experience filtering

---

# 2. Experience Update Pipeline

---

## 2.1 Trigger

Experience 在每个 episode 完成后更新：

- success / failure
- trajectory + UI变化

---

## 2.2 Update Pipeline

```
Trajectory
  ↓
Result Evaluation
  ↓
Experience Extraction
  ↓
Filtering
  ↓
Merge / Insert / Update DB
```

---

## 2.3 Experience Extraction Input

```json
{
  "task_type": "login",
  "trajectory": [...],
  "ui_before": "...",
  "ui_after": "...",
  "success": true
}
```

---

## 2.4 Extracted Output

```json
{
  "ui_signature": {
    "key_elements": ["input", "input", "button"]
  },

  "macro_policy": [
    "click input",
    "type",
    "click input",
    "type",
    "click button"
  ],

  "failure_modes": []
}
```

---

## 2.5 Filtering Rules

### ✔ 保留条件
- task success
- UI transition consistent
- action-effect stable

### ❌ 丢弃条件
- partial success
- noisy trajectory
- inconsistent mapping

---

## 2.6 Update Operations

### Add
- 新 task_type

### Update
- 提升 reliability_score

### Merge
- 合并相似 experience

### Retire
- 删除过时 UI pattern

---

# 3. Experience Retrieval（核心模块）

---

## 3.1 Input

```json
{
  "ui_tree": "...",
  "ui_signature": ["input", "input", "button"],
  "ocr_text": "...",
  "hint": "optional"
}
```

---

## 3.2 Retrieval Pipeline

```
Stage 1: Candidate Filtering
Stage 2: Similarity Scoring
Stage 3: Reranking
```

---

# 4. Stage 1: Candidate Filtering

---

## 4.1 Task-type filtering

仅保留：

- task_type 与 UI 意图匹配的 experience

---

## 4.2 UI overlap filtering

```
|UI_current ∩ UI_exp| / |UI_current ∪ UI_exp|
```

---

## 4.3 Component constraint filtering

- 有 input → 只保留 input experience
- 有 list → 保留 list experience

---

# 5. Stage 2: Similarity Scoring

---

## 5.1 UI Structure Similarity（最重要）

Jaccard：

```
|A ∩ B| / |A ∪ B|
```

---

## 5.2 Task Similarity

embedding：

- login ≈ sign-in ≈ authentication

---

## 5.3 Macro-policy similarity（可选）

- step pattern matching

---

## 5.4 Reliability weighting

```
final_score *= reliability_score
```

---

## 5.5 Final Score

```
score =
  0.5 * ui_similarity +
  0.3 * task_similarity +
  0.2 * reliability
```

---

# 6. Stage 3: Reranking

---

## 6.1 LLM rerank

输入：

- current UI
- candidate experiences

输出：

- 最适合 experience

---

## 6.2 Macro-policy validation

检查：

- 是否可执行
- 是否 UI 匹配

---

# 7. Retrieval Output

```json
[
  {
    "experience_id": "exp_login_001",
    "score": 0.92
  },
  {
    "experience_id": "exp_login_003",
    "score": 0.85
  }
]
```

---

# 8. How Retrieved Experience is Used

---

## 8.1 Macro-policy extraction

选 top experience

---

## 8.2 UI adaptation

- node mapping
- step调整
- UI变化适配

---

## 8.3 Execution

macro-policy → actions → agent执行

---

# 9. Full System Loop

```
UI Tree
  ↓
Task Generator (UI-driven)
  ↓
Experience Retrieval
  ↓
Macro-policy Planning
  ↓
Execution
  ↓
Experience Update
  ↓
(loop)
```

---

# 10. Minimal Viable Product (MVP)

---

## Experience Entry

```json
{
  "task_type": "login",
  "ui_signature": ["input", "input", "button"],
  "macro_policy": ["fill", "fill", "click"],
  "reliability_score": 0.9
}
```

---

## MVP Retrieval

1. task_type filter
2. Jaccard UI similarity
3. reliability ranking

---

# 11. Key Insight

> Experience retrieval is NOT semantic search.  
> It is structured matching over UI topology + action patterns + reliability.

---

# 12. Final Summary

- UI Tree → 当前状态
- Experience KB → 可复用测试策略
- Retrieval → 选择最优策略
- Update → 持续优化系统

