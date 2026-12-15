# 4. Experience Insertion Workflow

> 历史经验入库设计（2026-10-10 标记）：当前实现改为场景结束后通过 Explorer 模型总结，由 `memory.py` 入库，不新增总结 Agent。实际文件职责和验收步骤见 [人工验收指南](dual_agent_explore/FILES_AND_ACCEPTANCE_GUIDE.md)，能力要求见 [重构计划](docs/dual_agent_refactor_plan.md)。

When a new experience is generated:

```text
New Experience
    ↓
Embedding Generation
    ↓
Vector Retrieval
    ↓
Top-K Candidate States
    ↓
Similarity Filtering
    ↓
LLM Merge Decision
    ↓
Update JSON Database
```

---

## Step 1: Generate State Representation

Construct a textual representation of the GUI state.

Example:

```text
Settings page.
Contains preference options:
Preferred category, Theme, Region.
```

Generate an embedding from this representation.

---

## Step 2: Retrieve Candidate States

Perform vector similarity search.

Example:

```text
Top1:
state_001 similarity = 0.93

Top2:
state_014 similarity = 0.84

Top3:
state_008 similarity = 0.51

Top4:
state_012 similarity = 0.43

Top5:
state_027 similarity = 0.38
```

The vector database only provides candidate states.

It does not perform merging.

---

## Step 3: Similarity Threshold Optimization

To reduce unnecessary LLM calls, the Experience Manager first applies similarity thresholds.

### Case 1: High Similarity

If:

```text
similarity >= 0.95
```

the system directly merges the new experience into the matched state.

Example:

```text
state_001 similarity = 0.97
```

Result:

```text
MERGE → state_001
```

No LLM call is required.

---

### Case 2: Medium Similarity

If:

```text
0.75 <= similarity < 0.95
```

the system invokes the LLM for semantic verification.

This is the most common case.

---

### Case 3: Low Similarity

If:

```text
similarity < 0.75
```

the candidate state is discarded.

If all candidate states are discarded:

```text
CREATE_NEW_STATE
```

---

## Step 4: Single LLM Merge Decision

Instead of calling the LLM once for every candidate state, all candidate states are evaluated in a single request.

Example input:

```text
New Experience:

Preference configuration screen containing category and theme preferences.

Candidate States:

1.
Settings page containing preference options.

Strategies:
- verify_preference_selection

2.
Recipe detail page.

Strategies:
- verify_favorite_button

3.
Search result page.

Strategies:
- verify_sort_behavior

Determine:

1. Which state should this experience merge into?
2. If none are suitable, return CREATE_NEW_STATE.
```

Example output:

```json
{
    "decision": "MERGE",
    "state_id": "state_001",
    "confidence": 0.93
}
```

or

```json
{
    "decision": "CREATE_NEW_STATE"
}
```

Therefore:

```text
LLM Calls ≈ 0 ~ 1
```

rather than:

```text
LLM Calls = Top-K
```

---

## Step 5: Update Experience Database

If:

```text
decision == MERGE
```

update the corresponding state file.

Otherwise:

```text
Create new state file.
```

Example:

Before:

```json
{
    "state_id": "state_001",

    "experiences": [
        {
            "strategy": "verify_preference_selection"
        }
    ]
}
```

New experience:

```json
{
    "strategy": "verify_theme_selection"
}
```

After merge:

```json
{
    "state_id": "state_001",

    "experiences": [
        {
            "strategy": "verify_preference_selection"
        },

        {
            "strategy": "verify_theme_selection"
        }
    ]
}
```

---

# Updated Experience Manager Architecture

```text
New Experience
        ↓
Embedding Generation
        ↓
Vector Retrieval Top-K
        ↓
Similarity Threshold Filter
        ↓
Single LLM Merge Decision
        ↓
Merge Existing State
or
Create New State
        ↓
Update JSON Experience DB
```

This design combines:

* low storage complexity
* scalable retrieval
* low LLM cost
* semantic robustness
* automatic experience organization

and is suitable for long-term GUI testing knowledge accumulation.
