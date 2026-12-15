# Aloha-Act → GUITestBench 集成方案

> 历史集成方案。后续双 Agent 重构以 [基于现有安卓在线环境的重构计划](dual_agent_refactor_plan.md) 为准，包含 DeepSeek V4.1 Flash／Qwen3.8-Max 选型和可扩展的通用 API 接入层；本文旧 Observer／Planner／Actor 架构不作为新链路要求。

当前操作入口见 [双 Agent 使用说明](../dual_agent_explore/README.md) 与 [人工验收指南](../dual_agent_explore/FILES_AND_ACCEPTANCE_GUIDE.md)；在线完成情况见 [验证记录](../dual_agent_explore/VALIDATION.md)。

## 一、项目目标

将 Aloha-Act 框架接入 GUITestBench 测试基准，使其在执行用户任务的过程中，**顺带检测所交互的 UI 元素是否存在缺陷**，实现"任务驱动 + 被动测试"的能力。

---

## 二、整体架构

```
GUITestBench 环境层 (environment.py)
  │
  ├── run() 循环
  │     │
  │     ├── get_observation()        ← 从模拟器截图 + 获取 UI 元素
  │     │
  │     ├── agent.call(observation)  ← 适配器入口
  │     │     │
  │     │     ├── TestModule.active ? → 返回测试动作（不走 Planner，走 Observer→Actor→Verify）
  │     │     │
  │     │     └── Aloha-Act 正常推理 → 返回任务动作
  │     │           │
  │     │           ├── Observer → Planner → Actor (Aloha-Act 框架不变)
  │     │           │
  │     │           └── 返回动作给适配器
  │     │
  │     └── 执行动作 + 截图 → 回到循环
  │
  └── 最终保存 trace_storage.json
```

### 核心原则

| 原则 | 说明 |
|------|------|
| **不改 Aloha-Act 一行代码** | Observer/Planner/Actor 流水线完全不动 |
| **不改 GUITestBench 环境代码** | environment.py 只加一个 `case` 注册 |
| **适配器 + TestModule 承担所有"测试"逻辑** | 全部在 GUIAgent/ 下新增文件 |
| **测试动作也是动作** | TestModule 返回的和 Agent 返回的格式完全一样，环境无感 |

---

## 三、组件设计

### 3.1 适配器 (Adapter)

**位置**: `GUIAgent/aloha_adapter.py`

**职责**: 作为 Aloha-Act 和 GUITestBench 之间的桥接层

**关键接口**:

| 方法 | 说明 |
|------|------|
| `__init__(task, app_name, config_path)` | 初始化 Aloha-Act 组件 + TestModule |
| `call(observation) → list[str]` | 核心方法。返回 Android JSON 动作列表 |
| `extract_steps() → list` | 返回完整轨迹（含 bug 报告） |
| `name` | 固定 `"Aloha-Act"` |

**call() 核心流程**:

```python
def call(self, observation):
    # 1. 有进行中的测试任务吗？
    if self.test_module.active():
        return self.test_module.next_action(observation)

    # 2. 正常调用 Aloha-Act
    query = self._build_query(observation)
    actions = self._run_aloha(screenshot, query)

    # 3. 前一步动作的检测（操作后验证）
    self._verify_last_action(observation)

    # 4. 检查是否需要启动测试
    test = self.test_module.should_test(actions, observation)
    if test:
        self.test_module.start(test)
        return self.test_module.next_action(observation)

    return actions
```

### 3.2 测试引擎 (TestModule)

**位置**: `GUIAgent/test_module.py`

**职责**: 不走 Planner 流程（不经过规划-推理-拆解），直接控制 Aloha-Act 的 Observer 和 Actor 组件，跳过漫长的规划链，快速执行测试动作并验证结果。

**测试流程**: `Observer → Actor → Verify`，跳过 `Planner`

| 组件 | 是否使用 |
|------|---------|
| Observer | ✅ 用于分析当前 UI 状态、检测变化 |
| Planner | ❌ 跳过（不走规划-推理链路） |
| Actor | ✅ 直接使用，生成具体动作 |
| TestModule 逻辑 | 控制测试流程、管理测试状态、记录 bug |

#### 3.2.1 ONR 检测器

| 项目 | 说明 |
|------|------|
| 触发条件 | 上一步 Agent 执行了 `click` / `long_press` |
| 检测方法 | 对比操作前后的 `text_desc` / 截图特征 |
| 判断逻辑 | 操作后页面无任何变化 → 潜在 ONR |
| 输出 | 记录到 `self.bugs_found` |

#### 3.2.2 导航验证器

| 项目 | 说明 |
|------|------|
| 触发条件 | Agent 点击了菜单项/导航元素 |
| 检测方法 | 记录"菜单名称 → 跳转后的页面标题" |
| 判断逻辑 | 页面标题与菜单名称语义不匹配 → 潜在 NLE |
| 输出 | 记录到 `self.bugs_found` |

#### 3.2.3 边界值测试器

| 项目 | 说明 |
|------|------|
| 触发条件 | Agent 即将向输入框输入内容 |
| 测试动作 | 调用 Observer 识别输入框 → 调用 Actor 执行输入 → 用 Observer/ROIDiff 验证结果 → 清除 → 下一组测试值 |
| 恢复机制 | 测试完成后恢复到原始状态，恢复 Agent 控制 |
| 输出 | 记录输入异常到 `self.bugs_found` |

#### 3.2.4 创建验证测试器

| 项目 | 说明 |
|------|------|
| 触发条件 | Agent 执行了创建/保存操作 |
| 测试动作 | 标记一个验证点，等后续返回列表页时检查数据是否存在 |
| 输出 | 记录数据丢失到 `self.bugs_found` |

### 3.3 测试知识库 + 检索器

**知识库位置**: `skills/testing_guidelines.json`

**内容**: 7 条通用测试指南（不针对特定 App 或 bug）

| ID | 触发关键词 | 指南内容 |
|----|-----------|---------|
| `clear_btn` | clear, 清除, search, goto + input | 清除/搜索按钮需先输入文字再测试 |
| `clear_completed` | clear completed, 清除已完成 + task, list | 先创建并完成任务，再测清除 |
| `nav_back` | navigate up, back, 返回 + settings, detail | 先进入二级页面再测返回 |
| `cancel_retry` | cancel, 取消 + dialog, modal | 先取消再重试，检查第二次是否正常 |
| `search_result` | search result, 搜索结果 + folder, file | 搜索结果中的条目行为可能不同 |
| `create_verify` | create, add, save + note, file, task | 创建后返回验证数据是否真正保存 |
| `input_boundary` | latitude, longitude, number + input | 输入框需测试边界值（负数/空格/特殊字符） |

**检索器位置**: `skills/retriever.py`

**检索方式**: 关键词匹配（先），向量匹配（后）

**注入方式**: 适配器层的 `_build_query()` 将检索到的指南拼接到 Aloha-Act 的 `query` 参数中

---

## 三-b、需要录制的组件测试操作

以下测试操作无法通过文本指南教会 Agent，需要录制人类演示来补充。

### 3-b.1 是否需要演示的判断标准

| 类型 | LLM 天生知道吗 | 需要演示吗 |
|------|---------------|-----------|
| 点按钮 → 检查反映 (ONR) | ✅ 知道 | ❌ 不需要 |
| 输入内容 → 验证结果 | ✅ 知道 | ❌ 不需要 |
| 导航到预期页面 | ✅ 知道 | ❌ 不需要 |
| "先输入文字 → 再测清除按钮" | ⚠ 可能不会主动做 | **需要演示来提升覆盖率** |
| "先创建数据 → 再测清除已完成" | ⚠ 可能不会主动做 | **需要演示来提升覆盖率** |
| "先取消一次 → 再试第二次" | ❌ 不会主动测 | **需要演示** |
| 多步骤操作链（拍照→确认→裁剪） | ❌ 不会主动测 | **需要演示** |
| 获取用户自身难以推理的边界值 | ❌ 不知道 | **需要演示** |

### 3-b.2 需要录制的 4 类演示

#### ① 前置条件依赖型

| 组件 | 演示内容 | 目的 |
|------|---------|------|
| 清除按钮 (newpipe_3) | 聚焦搜索框 → 输入文字 → 点清除 | 教给需要先激活输入框并输入文本才可操作清除按钮 |
| 搜索按钮 (tasks_2) | 聚焦搜索框 → 输入文本 → 点键盘搜索键 | 教给虚拟键盘搜索图标/ goto 图标的使用方式 |
| Goto 按钮 (faketraveler) | 在地图搜索框输入地点 → 点键盘 goto 键 | 教给虚拟键盘上 goto 按钮的位置和行为 |
| 清除已完成 (tasks_1) | 创建任务 → 勾选完成任务 → 点清除已完成 | 教给需要先准备好数据状态再测试功能按钮 |

#### ② 操作序列/复杂链路型

| 组件 | 演示内容 | 目的 |
|------|---------|------|
| 取消后重试 (ankidroid-2_15) | 点发送报告 → 取消弹窗 → 再次点发送报告 | 教给同一按钮在不同操作历史下的行为差异测试 |
| 拍照后裁剪 (ankidroid-2_14) | 创建卡片 → 拍照 → 确认照片 → 裁剪 | 教给完整的多步操作链路，任何一步失败就是 bug |
| 创建后验证 (markor) | 创建笔记 → 写内容 → 保存 → 返回 → 重新打开检查 | 教给创建类功能的验证方法（退出后重新进入检查） |

#### ③ 搜索功能型

| 组件 | 演示内容 | 目的 |
|------|---------|------|
| 搜索框输入 (owntracks) | 点搜索框 → 输入带负号的数字 → 确认输入生效 | 教给输入数字类型边界值的测试方法 |
| 搜索框 + 文件夹 (amaze-3_4_3) | 点搜索框 → 输入文件夹名 → 点搜索结果中的文件夹 | 教给搜索结果中的条目可能需要特殊验证 |

#### ④ 返回导航型

| 组件 | 演示内容 | 目的 |
|------|---------|------|
| 多级返回 (ankidroid-2_8_2) | 进入设置 → 进入二级菜单 → 点返回箭头 | 教给返回按钮的行为取决于导航深度 |
| 搜索后返回 (catima) | 搜索关键词 → 点搜索结果 → 点返回箭头 | 教给搜索场景下返回行为与普通导航不同 |

### 3-b.3 演示录制格式

```json
{
  "demo_id": "demo_clear_button",
  "app": "newpipe",
  "test_target": "Settings 页面的清除按钮",
  "trigger_condition": "页面出现搜索框 + 清除按钮",
  "steps": [
    {"action": "click", "target": "搜索框", "purpose": "激活输入框"},
    {"action": "input", "text": "App language", "purpose": "输入文字使清除按钮可用"},
    {"action": "click", "target": "清除按钮", "purpose": "测试清除功能"},
    {"action": "verify", "method": "检查搜索框内容", "expect": "内容已清除"}
  ],
  "related_bugs": ["newpipe_3"],
  "测试方法归类": "前置条件依赖型 - 清除按钮"
}
```

### 3-b.4 什么时候需要录演示

| 阶段 | 做法 |
|------|------|
| 初期（Phase 1-3） | 不录演示，只用 6 条文本指南 |
| 中期（Phase 4 调优） | 跑一轮看覆盖率，哪些 bug 漏了 |
| 后期 | 针对漏掉的 bug 录对应组件的演示，补到知识库 |

---

```
步骤  | 谁控制 | 动作 | 返回格式
──────┼────────┼──────┼────────────────────────
1     | Agent  | 点侧边栏 | {"action_type":"click","x":100,"y":200}
2     | 适配器 | 验证: 侧边栏弹出了吗？ | (内部记录)
3     | Agent  | 点 Settings | {"action_type":"click","x":300,"y":500}
4     | 适配器 | 验证: 跳转到 Settings 了吗？ | (内部记录)
5     | Agent  | 点搜索框 | {"action_type":"click","x":400,"y":300}
6     | 测试器 | 测试: 输入文本 → 清除 →... | ["input_text", "click", "input_text", ...]
7     | 适配器 | 验证: 清除有效吗？ | (内部记录 bug)
8     | Agent  | NOOP | ["NOOP"]

注: Agent 不知道第 6 步被接管了，环境不知道哪些是"测试动作"
```

---

## 五、注册与运行

### 注册到环境

在 `environment.py` 的 `_init_task()` 中添加：

```python
case 'aloha_act':
    from GUIAgent.aloha_adapter import AlohaActAdapter
    self.agent = AlohaActAdapter(task=task_str, app_name=app_name)
```

### 运行命令

```bash
# 先启动 Aloha-Act 服务（如果走 Flask 方案）
cd d:/aloha/aloha_GUITestBench
python GUIAgent/Aloha_Act/app_server.py &

# 运行测试
python eval.py --llm=aloha_act --test_start_idx=0 --test_end_idx=10
```

---

## 六、实施路线

### Phase 1: 基础适配器（1-2 天）
- [ ] 创建 `GUIAgent/aloha_adapter.py`，实现 `call()` 和 `extract_steps()`
- [ ] 实现 Aloha-Act 动作 → Android JSON 的坐标/类型转换
- [ ] 在 `environment.py` 注册 `case 'aloha_act'`
- [ ] 跑通 1 个任务端到端

### Phase 2: TestModule 测试引擎（3-5 天）
- [ ] 创建 `GUIAgent/test_module.py`
- [ ] 实现 ONR 检测器（操作前后 text_desc 对比）
- [ ] 实现导航验证器（菜单名 vs 页面标题匹配）
- [ ] 实现边界值测试器（输入接管 + 恢复）
- [ ] 实现创建验证器（标记验证点）
- [ ] 集成到适配器

### Phase 3: 知识库注入（1-2 天）
- [ ] 编写 `skills/testing_guidelines.json`
- [ ] 创建 `skills/retriever.py`（关键词匹配）
- [ ] 在适配器中注入到 query

### Phase 4: 调优与评估（迭代）
- [ ] 前 10 个任务调试 TestModule 参数
- [ ] 评估 ONR/NLE/UTR 检测准确率
- [ ] 跑全量 143 个任务
- [ ] 对比基准评估结果

---

## 七、关键设计决策记录

| # | 决策 | 选择 | 理由 |
|---|------|------|------|
| 1 | Aloha-Act 调用方式 | Flask 服务调用 / 直接调用 loop | 适配器实现细节，可互换 |
| 2 | 测试引擎 | 不走 Planner，走 Observer → Actor → Verify | 跳过规划推理链，直接观察并执行，更快更可控 |
| 3 | 知识库注入点 | 适配器层拼接到 query | 不改 Aloha-Act 一行代码 |
| 4 | 测试指南来源 | 纯文本（先不录演示） | 6 条通用指南可覆盖 80% bug |
| 5 | 动作执行控制 | 适配器返回多步动作给环境 | 环境自然分步执行，适配器无感 |
| 6 | bug 记录方式 | 存到适配器内部 bug_found | 不干扰原有的 trace 机制 |
