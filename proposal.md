# Human Demonstration Guided GUI Testing

> 历史研究方案（2026-10-10 标记）：本文用于追溯原探索与经验方案，不作为当前启动说明。当前双 Agent 实现和保留能力见 [使用说明](dual_agent_explore/README.md) 与 [重构计划](docs/dual_agent_refactor_plan.md)。

## 1. Problem Re-definition

### Initial Idea

```text
Human Demonstration
↓
Transition Knowledge Mining
↓
State Graph Construction
↓
Scenario Generation
↓
Execution
↓
Bug Detection
```

Problem:

```text
Explore Once
↓
Build Graph
↓
Generate Scenario
↓
Execute Again
```

Equivalent to:

```text
Exploration
+
Testing
```

The system explores the application first and then re-executes many of the same paths during testing.

This introduces redundancy.

---

## 2. Insight from Existing Work

The NCFB paper follows:

```text
Input Generation
↓
Bug-Aware Exploration
↓
Bug Detection
```

Its actual loop is:

```text
Current State
↓
Retrieve Experience
↓
Generate Next Action
↓
Execute
↓
Detect Bug
↓
Current State
```

Therefore:

```text
Exploration = Testing
```

instead of

```text
Explore
↓
Test
```

This insight motivates an online testing framework.

---

# 3. Re-defining Human Demonstration Knowledge

## Previous View

Store transition knowledge:

```json
{
    "from": "ProductPage",
    "to": "CartPage"
}
```

Meaning:

```text
State
↓
Next State
```

However, transition knowledge alone does not directly help bug discovery.

---

## New View

Store testing knowledge:

```text
State
↓
Test Method
```

Example:

```json
{
    "state": "ShoppingCart",
    "test_methods": [
        "modify quantity",
        "delete item",
        "restore item",
        "price consistency check"
    ]
}
```

The goal is no longer:

```text
Learn how testers operate
```

but

```text
Learn how testers discover bugs
```

---

# 4. Core Hypothesis

Tester demonstrations contain reusable testing knowledge.

Specifically:

```text
State
↓
Tester Intent
↓
Test Method
```

Examples:

### Login Page

```text
Empty Input
Boundary Length
Invalid Password
Session Persistence
```

### Search Page

```text
Empty Query
Long Query
Special Characters
Repeated Search
```

### Shopping Cart

```text
Modify Quantity
Delete Item
Restore Item
Price Consistency
```

---

# 5. Proposed Framework

## Offline Phase

Mine testing knowledge from tester demonstrations.

```text
Tester Demonstration
↓
State Understanding
↓
Test Method Extraction
↓
Testing Knowledge Base
```

Example:

```json
{
    "state_type": "SearchPage",
    "test_methods": [
        "empty query",
        "special character query",
        "long query"
    ]
}
```

---

## Online Phase

```text
Current State
↓
Retrieve Test Methods
↓
Generate Concrete Actions
↓
Execute
↓
Verify
↓
Observe New State
↓
Repeat
```

Final loop:

```text
Current GUI State
↓
Retrieve Tester Knowledge
↓
Testing
↓
Exploration
↓
Bug Detection
```

where

```text
Testing = Exploration
```

---

# 6. Search Strategy Analysis

## DFS

```text
Home
↓
Search
↓
Result
↓
Product
↓
Review
```

Advantages:

```text
Deep exploration
```

Disadvantages:

```text
Gets stuck in one feature
```

Potentially misses:

```text
Cart
Payment
Settings
Profile
```

for a long time.

---

## BFS

```text
Home
├── Search
├── Cart
└── Settings
```

Advantages:

```text
Fast functional coverage
```

Disadvantages:

```text
Cannot distinguish important and unimportant states
```

---

# 7. Final Search Strategy

Not:

```text
DFS
```

Not:

```text
BFS
```

Instead:

```text
Tester-Guided BFS
```

or

```text
Experience-Guided Best-First Search
```

---

Example retrieval result:

```json
{
    "state": "Cart",
    "test_methods": [
        {
            "method": "modify quantity",
            "priority": 0.95
        },
        {
            "method": "delete item",
            "priority": 0.85
        }
    ]
}
```

The system maintains:

```text
Priority Queue
```

instead of:

```text
DFS Stack
```

or

```text
FIFO Queue
```

Execution flow:

```text
Current State
↓
Retrieve Tester Knowledge
↓
Estimate Testing Value
↓
Priority Queue
↓
Explore & Test
```

Essentially:

```text
Best-First Testing
```

---

# 8. Knowledge Representation

Do NOT store:

```text
Click(100,200)
Input("abc")
```

These are application-specific and difficult to generalize.

---

Store:

```text
State Semantic
↓
Tester Intent
↓
Test Method
```

Example:

```json
{
    "state_type": "TextInput",
    "test_methods": [
        "empty input",
        "boundary input",
        "special character input"
    ]
}
```

This allows transfer across:

```text
Search Box
Comment Box
Nickname Box
Address Box
```

---

# 9. Research Question

Old Question:

```text
Can human demonstrations generate test scenarios?
```

New Question:

```text
Can tester demonstrations be mined into reusable testing knowledge
and guide online GUI exploration for bug discovery?
```

---

# Expected Contribution

## Traditional GUI Testing

```text
State
↓
Explore
↓
Coverage
```

---

## Existing Bug-Retrieval Methods

```text
Historical Bugs
↓
Retrieve
↓
Guide Exploration
```

---

## Proposed Method

```text
Tester Demonstration
↓
Testing Knowledge Mining
↓
Online Retrieval
↓
Experience-Guided Exploration
↓
Bug Discovery
```

The key contribution is:

```text
Learning bug-hunting strategies from tester demonstrations.
```

---

# Next 2-3 Week Plan

## Phase 1: Feasibility Validation

Goal:

Verify that

```text
State
↓
Retrieve Test Method
↓
Execute Test
```

is feasible.

### Tasks

Manually construct a small testing knowledge base:

```json
{
    "LoginPage": [
        "empty input",
        "invalid password"
    ],

    "SearchPage": [
        "empty query",
        "special characters"
    ],

    "CartPage": [
        "modify quantity",
        "delete item"
    ]
}
```

Run on a real APK and verify:

```text
Enter Page
↓
Retrieve Testing Method
↓
Execute Test
↓
Discover New State
↓
Repeat
```

---

## Phase 2: Automatic Knowledge Mining

Goal:

Automatically extract:

```text
State
↓
Test Method
```

from tester demonstrations.

Research pipeline:

```text
Tester Trajectory
↓
LLM Analysis
↓
Tester Intent
↓
Test Method
```

---

## Phase 3: Retrieval System

Build:

```text
Current GUI State
↓
Embedding
↓
Retrieve Similar State
↓
Testing Knowledge
```

Suggested stack:

```text
Chroma
+
BGE Embedding
```

---

## Phase 4: Evaluation

Compare against:

```text
Random
DFS
BFS
Tester-Guided Search (Ours)
```

Metrics:

```text
Bug Discovery Rate
Unique Bugs
State Coverage
Time-to-Bug
```

Success Criterion:

```text
Tester-Guided Search
>
DFS/BFS
```

If validated, the framework forms a complete GUI Testing research prototype.
