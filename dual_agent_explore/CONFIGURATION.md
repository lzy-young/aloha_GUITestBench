# 配置使用说明

文档同步日期：2026-10-16。快速启动见 [README](README.md)，完整人工操作步骤见 [验收指南](FILES_AND_ACCEPTANCE_GUIDE.md)。

新版本参照 `GUIAgent/Aloha_Act/config/` 的使用习惯：`config.yaml` 放参数，`api_keys.json` 放认证和可选服务地址。读取逻辑独立于旧 Planner／Actor。

## 1. 日常只需修改两个文件

| 文件 | 内容 |
| --- | --- |
| `config/config.yaml` | 角色模型、请求期限、预算、安卓连接、经验检索及任务记忆体积设置。其余参数已有默认值，需要时再添加。 |
| `config/api_keys.json` | 本地 API Key 和可选服务地址。已加入 `.gitignore`，不会保存到 `config.json` 或模型参数快照。 |
| `config/api_keys.example.json` | 可提交的空白模板，重新获取代码后用于创建本地密钥文件。 |

本机曾按空白模板创建 `api_keys.json`，实际凭据以你本地填写为准。若这个文件不存在，在项目根目录执行以下命令；已有文件会保留：

```powershell
if (-not (Test-Path -LiteralPath 'dual_agent_explore/config/api_keys.json')) {
    Copy-Item -LiteralPath 'dual_agent_explore/config/api_keys.example.json' -Destination 'dual_agent_explore/config/api_keys.json'
}
```

DS、Qwen 和 OpenAI 兼容中转统一在本地 `api_keys.json` 填写 `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL`，文件须保持合法 JSON。Key 由实际服务提供，不是必须使用 OpenAI 官网的 Key。

`OPENAI_BASE_URL` 和 `OPENAI_MODEL` 非空时覆盖所选预设的地址与模型名；为空时采用该预设默认值。切换服务时同时更改 Key、地址、模型名，并选择匹配的模型预设。旧 `DEEPSEEK_*`／`DASHSCOPE_*` 字段不再由内置预设读取；已有自定义 profile 仍按其指定名称读取，不自动覆盖或迁移你的本地密钥。

例如使用 Qwen 官方北京兼容地址时，修改这三个字段：

```json
{
  "OPENAI_API_KEY": "百炼提供的API Key",
  "OPENAI_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
  "OPENAI_MODEL": "qwen3.8-max"
}
```

也可将地址替换为百炼控制台提供的业务空间专属 OpenAI 兼容 Base URL。DS 使用 `https://api.deepseek.com/v1`、`deepseek-flash` 和 DS 官方 Key；中转使用其提供的地址、模型别名和 Key。官方预设地址填协议根路径，程序会追加 `/chat/completions`；通用 `relay_*` 预设另支持完整方法路径补全。

已有终端环境变量仍兼容：**环境变量优先于本地文件**。如果改了文件却仍用旧服务，检查终端是否残留对应 Key 或 BASE_URL 变量。程序不把本地密钥写入全局环境，也不自动读取旧 Aloha 的认证文件或 `.env`。

## 2. 切换模型

DS 两个角色：

```yaml
explorer_model: ds_v41_flash
detector_model: ds_v41_flash
```

Qwen 两个角色：

```yaml
explorer_model: qwen_38_max
detector_model: qwen_38_max
```

第三方中转可选择 `relay_chat`、`relay_responses` 或 `relay_anthropic`，使用与原 Aloha 一致的 `OPENAI_*`／`CLAUDE_*` 字段。模型名称可以由本地认证文件的 `OPENAI_MODEL`／`CLAUDE_MODEL` 提供。完整配置见 [中转接入指南](RELAY_API_GUIDE.md)。

混合模型可以分别填写两个名字。场景总结和 Markdown 经验提取复用 Explorer。五种预设已内置在 `config.py`，日常 YAML 不需要展开 `profiles`。这里填写的是预设／自定义配置名，实际 API 模型标识在其 `model` 字段。

内置 OpenAI 兼容预设共享这三个认证字段，只切换角色名字不会清除已有的地址／模型覆盖。DS 与 Qwen 预设仍分别保留供应商推理参数，协议兼容不代表扩展参数相同。两个角色连接不同服务，或同站使用不同模型时，添加独立自定义 profile：分别指定 `api_key_env`／`base_url_env`，模型写在各自 `model`，避免共享 `model_env` 覆盖它们。

只有新增服务或更改高级参数时，才在 YAML 追加可选 `profiles`。覆盖内置预设可以只写变更字段，例如：

```yaml
profiles:
  ds_v41_flash:
    thinking: false
    reasoning_effort: null
```

原有完整 JSON／YAML profile 仍按原定义加载，不会隐式继承内置预设的地址查找或推理参数。运行快照只记录当前两个角色使用的 profile。

重复的 DS／Qwen JSON 示例文件已删除；模型切换统一修改默认 YAML。已有自定义 JSON 文件仍可通过 `--config` 加载，读取能力没有移除。

新增同协议的服务时，在 `profiles` 新增一项，然后修改角色字段：

```yaml
profiles:
  my_model:
    adapter: openai_chat
    model: your-vision-model
    base_url: https://your-service.example/v1
    api_key_env: MY_MODEL_API_KEY
    vision: true
    max_output_tokens: 8192
```

同时在 `api_keys.json` 添加 `"MY_MODEL_API_KEY": "你的本地密钥"`，或配置同名环境变量。`api_key_env` 是凭据的查找名称，并不限于环境变量。

现有协议为 `openai_chat`、`openai_responses`、`anthropic`、`gemini`。供应商扩展参数仍放在 `options`；新协议通过 `adapter_modules` 注册适配器。协议支持不等于模型具备图片输入和可靠 JSON 输出能力，实际启动前仍进行图片烟测。

## 3. 默认配置字段

| 参数 | 用途／默认值 |
| --- | --- |
| `explorer_model`／`detector_model` | 两个角色各自引用的 profile。 |
| `llm_timeout`／`llm_max_retry` | 每次上游请求尝试的期限及网络重试次数，默认 60 秒／2 次；每次重试重新计时但仍受运行与收尾时限约束。JSON 格式重试单独计数，每次调用也重新计时。 |
| `profiles.ds_v41_flash.json_mode`／`profiles.qwen_38_max.json_mode` | 两个预设均默认 true，YAML 也显式启用；请求携带 `response_format: {type: json_object}`。 |
| `app`／`task` | 单应用入口测试哪个应用；`task: null` 表示自主探索，字符串表示固定目标。 |
| `adb_path`／`console_port`／`grpc_port` | 复用原安卓环境的连接参数。默认使用当前机器 SDK 路径、5556／8557。 |
| `output` | 单应用入口产物根目录，默认 `experiments-dual-agent`。 |
| `max_actions`／`max_requests`／`max_runtime_minutes` | 单次预算，默认 200 动作／600 请求／30 分钟。 |
| `experience_retrieve_min_sim`／`experience_retrieve_top_k` | 经验召回阈值和数量，默认 0.75／3。 |
| `task_memory.prompt_max_chars` | 仅生成任务时注入的任务记忆总字符预算，默认 18000。`facts_max_chars`（8000）保存所有可容纳测试的紧凑身份，`detail_max_chars`（10000）和 `detail_max_records`（3）限制完整相关记录。 |
| `task_memory.mode` | `exact`／`semantic`；旧配置未指定时为 exact，新 YAML 为 semantic。后者在候选入队前复用 Detector 审核。 |
| `task_memory.review_max_chars` | 审核上下文硬上限，默认 24000 字符。必要候选或引用放不下时停止审核，不截断条件和验证点。 |
| `task_memory.local_reflection` | 默认 true，仅 semantic 下生效；false 用于关闭新增反思，原经验总结仍保留。 |
| `task_memory.recovery_enabled` | 默认 true；任务边界先评估一次可恢复的 incomplete/blocked 测试，再生成新目标。外部边界不会进入普通重试队列。false 关闭边界恢复；退出 APK 后恢复剩余工作不受此开关影响。固定验收任务始终保留指定目标。 |
| `input.mode` | `readable`（默认）或 `original`；前者以完整可读快照去重，后者用于对照或回退。旧值 `compact` 自动映射到 `readable`。截图不变。 |
| `input.decision_max_chars` | Explorer 执行阶段决策文本软预算，默认 40000。 |
| `input.generation_max_chars` | 允许生成新任务时的硬预算，默认 40000。使用生成专用历史与入口投影；必要内容仍超限则停止该次生成，不静默删除任务身份。 |
| `input.step_detection_max_chars` | Detector 单步文本软预算，默认 40000。 |
| `input.scenario_detection_max_chars` | Detector 场景验证文本软预算，默认 60000。 |
| `input.summary_max_chars` | 经验总结文本软预算，默认 40000。 |
| `input.task_recovery_max_chars` | 恢复规划文本硬上限，默认 12000。超限时记录 context_over_budget 并跳过候选，保留原记录，不截断条件和验证点。 |

`input` 字符预算必须为至少 256 的整数，不含系统提示词和图片，不是 token 上限。恢复规划和任务生成使用硬上限；其他必要观察、动作、条件与验证点超过软预算时保留并记录 `overflow=true`，不会截断关键证据。投影和补看明细位于请求的 `input.metadata`；补看最多一次，仍受原请求数和运行时间预算约束。

`readable` 使用普通控件 JSON 和 `snapshot_ref` 引用完整快照；同一请求内的引用均有定义。当前 UI 直接提供，不需要解码。旧 `compact` 仅作为配置兼容别名，加载后快照中显示 `readable`，不会继续发送旧数字协议。任务记忆预算和选择逻辑独立于上述软预算；不会因为请求超限删除 `task_memory`。读取输入优先打开 `requests/*.json`，日常执行查看 `execution.log`，逐字请求查看 `*.inputs.log` 或 `model_requests.json`。
| `api_keys_file` | 认证文件，相对路径以当前配置文件所在目录为基准。 |

常用参数改 YAML 顶层即可。原 JSON 的 `roles`／`limits`／`memory` 和新增的 `run` 分组也可使用；同名顶层设置优先于分组，显式命令行覆盖运行参数和预算。配置字段拼写错误会报错。

每轮实验开始前，环境准备默认重新安装应用、重置数据，再加载预置数据；不信任旧实验快照。Broccoli 不执行 `pm clear`，仅在同一事务中删除菜谱、分类和关联记录并写入预置菜谱，保留表结构、索引、触发器、Room 元数据和应用设置；首次安装时最多等待 10 秒确认菜谱表已建立。其他应用仍通过 `pm clear` 清除私有数据。Broccoli 写入后比对菜谱标题及数量；进程停止后才保存新基线，安装／清理／权限／写入／基线保存失败均停止启动。此规则同时覆盖单应用、环境检查和基准评测入口；历史日志、轨迹及共享经验库不清除。底层 Python API 仅在显式指定 `clean_start=False` 时保留旧快照复用行为，实验命令行不暴露该选项。

探索运行过程中不会恢复快照或重置数据，跨目标保留本轮创建和修改的已保存数据。Explorer 输出中已删除 `needs_clean_data`，旧提示词或历史经验带来的同名额外字段也不会触发恢复。目标受阻／执行失败记录 blocked，重复动作／无进展／导航超限记录 incomplete。离开目标 APK 时，取消尚未执行的旧动作，先关闭测试模拟器上的所有普通应用任务窗口，再停止目标 APK 进程并通过 open_app(clear_task=True) 重新打开，验证回到目标应用后继续当前运行，不因包名变化直接设置全局 blocked。

关闭窗口通过 am stack list 枚举 RootTask/Stack，仅移除 mActivityType=standard 的应用任务，因此也会关闭其他应用及系统选择器的应用窗口；home/recents/undefined 系统容器保留。每轮关闭后重新枚举确认，最多清理 3 轮，不会无限追逐重新出现的窗口。该操作关闭的是界面任务，不清应用数据库、设置或预置数据。application_recoveries.json 的每次尝试新增 window_cleanup，记录关闭的 root task ID 和关闭确认结果。

重新打开使用 NEW_TASK | CLEAR_TASK（am start -f 0x10008000）重建界面任务栈；单纯启动 Activity 或只停止目标进程，系统分享面板仍可能压在前台。此过程保留数据库和设置，普通 open_app 调用默认不改变启动行为。可用 python -X utf8 -m dual_agent_explore.validation.application_reopen 执行不调用模型的设备检查，验证所有应用窗口清理、回到 APK，以及 Broccoli 菜谱/分类记录数未改变。

重新打开后优先执行已有 pending 队列，再恢复任务记忆及 pending_work 引用中未开始的测试、尚未完成准入的结构化候选；没有未测任务时，对引用的未完成任务进行独立补验规划，最后才生成新任务。纯经验摘要失败但业务已经验证的待办不会被当成未测 GUI 任务重复执行。已进行过的补验仍受尝试次数和一次性候选评估限制。固定验收任务保留原目标，不换成无关测试。

被打断任务的判定继续使用退出前的真实轨迹和截图：证据足够则完成，不足则 incomplete 并登记 application_boundary 待办。重新打开本身不算业务通过证据，也不覆盖旧轨迹。动作准备前和执行后检测到退出，都使用同一恢复路径；评估适配器返回 REOBSERVE，让宿主重新获取界面后再执行新动作。重新打开不会调用环境初始化、重装、预置数据加载或快照恢复。

每次退出最多尝试重新打开 3 次，成功后继续测试；只有确实无法回到 APK 才记录 application_reopen 错误，时间/请求/动作预算耗尽仍按原规则停止。过程见 application_recoveries.json 和 execution.log；结果新增 application_recovery_statistics，记录重新打开成功/失败次数。

### 按需添加的高级字段

以下字段按需添加；`profiles` 已包含当前 Qwen 的 JSON mode 覆盖，可继续扩展。

| 参数 | 用途／默认值 |
| --- | --- |
| `explorer_max_tokens`／`detector_max_tokens` | 覆盖对应角色 profile 的输出上限。五个内置预设均为 8192；自定义完整 profile 以其实际定义为准。审核 JSON 较长时较高的上限可减少 `finish_reason=length` 截断。 |
| `force_reinstall` | 保留的兼容参数，默认 false；新实验无论该值如何都执行干净初始化。 |
| `scenario_actions`／`navigation_actions` | 单场景／单次导航动作上限，默认 20／10。 |
| `finish_seconds` | 停止新动作后的收尾上限，默认 120 秒。 |
| `experience_db_dir`／`experience_chroma_dir` | 经验与索引目录；默认 `experience_db`／`.chroma`，相对路径放在实际 `output` 下。 |
| `profiles`／`adapter_modules` | 覆盖或新增模型 profile；载入自定义协议适配器。 |

日常 YAML 未列出的高级参数仍可添加，默认值与此前一致。提示词默认在 `agents.py`，需要实验覆盖时设置 `DUAL_AGENT_PROMPT_DIR` 并提供 `explorer.txt`、`detector.txt`、`summary.txt`；加载统一由 `utils.py` 处理，不增加 Agent。

YAML 需要 PyYAML，已加入项目依赖；本机 `android` Python 环境已可用。不同机器需调整 `adb_path`，模拟器仍需预先启动。

### JSON 解析与格式重试

DS 与 Qwen 的 Explorer 决策、Detector 检测和经验总结共用同一结构化输出处理。JSON 解析、字段校验、动作类型字段、空回复、输出截断或 API 响应结构异常时，最多额外重试 **3 次**（首次加重试共 4 轮）；每次仍使用原始证据，并要求模型只给一个最终 JSON。格式重试不重复设备动作；认证错误不进入格式重试。网络重试继续由 `llm_max_retry` 控制。

解析支持纯 JSON、BOM、说明文字、反引号／波浪线代码块、闭合的思考标签，以及明确标注 `Final answer`／`Final JSON construction`／`最终结果` 的最终修订。多个相同对象可合并；多个冲突且无最终标记的对象、截断或无效的最终版本、重复键、非对象不会被猜测或修补，而是触发重试。选出的 JSON 仍经过角色字段和证据校验。

允许生成任务时，Explorer 的 `new_targets[].entry` 在响应校验阶段检查：只能是当前 `observation.elements` 的整数编号或 `null`；历史页面的编号、越界编号、布尔值、字符串和小数会触发上述格式重试，错误反馈包含当前有效编号范围。入口当前不可见的业务目标可使用 `entry: null`。整批候选及结构化身份通过格式校验后才写入探索图，重试期间不会添加部分候选或操作设备。执行当前任务期间 `allow_new_targets=false`，违规候选直接忽略并记录日志，不为这些候选额外重试。

### 本轮任务记忆与查重

以下描述共有身份约束及 `exact` 模式；`semantic` 在其上增加候选级召回、审核和局部反思，详见 [完整说明](SEMANTIC_TASKS.md)。任务索引只在本轮内存中存在，结束回收；磁盘审计账本与跨运行经验库不自动删除。

```yaml
task_memory:
  prompt_max_chars: 18000
  facts_max_chars: 8000
  detail_max_chars: 10000
  detail_max_records: 3
```

任务队列优先于生成；执行或导航期间不发送全量历史／待执行摘要。生成时 `task_memory.facts` 用稳定业务、条件、验证点键和状态覆盖所有能容纳的测试；`task_memory.records` 只提供当前页面、同 Activity 和最近相关任务的完整细节。完整台账仍保存在 version 4 的 `graph.json.task_ledger`，未展示不等于未测试。

生成失败后的恢复调度直接读取完整台账，不受普通记忆摘要预算限制。优先选择有明确补验建议、未完成且导航成本较低的任务；已验证、已有排队/运行实例、累计两次尝试的测试不会被恢复。同一来源执行在本轮只规划一次，候选未评估完时暂缓生成停滞和范围耗尽判断。独立 `task_recovery` 请求只返回补验/跳过及失败类型，不执行 GUI 动作；输入包含原条件、全部验证点、场景检测和反思，以及当前界面文字摘要和截图。假设不成立或证据不足以设计有效补验时应跳过；受阻任务需要当前可观察的条件变化。

程序保留原任务身份和验证范围，经过原准入检查后创建独立执行记录，下一轮重新观察并规划动作。semantic 模式要求审查确认其为原执行的 retry，不能改成其他业务或新增验证点。旧记录和轨迹不覆盖；补验成功会给原先“Business result remains unverified”摘要待办添加 resolved_by。选择、跳过、超限、准入结果见 `task_recoveries.json` 和 `explorer.log`；请求原文使用现有归档。结果增加 task_recovery_statistics（评估数、准入数、验证成功数），恢复请求沿用总请求和运行时间预算。

### 11:03 广度探索策略与数据操作许可

当前策略按 20261022-110315-000457-541c8f30 的保存请求重建：Explorer 自主选择业务任务，
优先探索不同页面和独立能力的代表流程，再考虑有依据的深入检查。已有队列、任务记忆、语义查重及合法补验仍复用，
程序不指定 coverage_focus，不要求 focus_disposition，不设置 CRUD 顺序、配额或强制删除。
生成上下文保留业务覆盖提示，移除后加的实体操作调度提示；新任务不必提供 entity、operation。
历史产物若含这些字段，允许读取；被动统计不作为生成、准入或执行条件。

唯一有意新增的策略是明确数据操作许可：每轮重新初始化的实验环境中，预置数据和本轮创建的数据都可
通过普通 UI 修改或删除。删除前明确对象、记录可见基线和预期变化；若其他待测任务依赖该对象，
先完成依赖或通过 UI 创建替代数据。使用实际观察到的操作入口，之后检查真实结果，失败也保留证据并遵守原重试限制。
保留运行数据禁止运行中重置和快照恢复，不禁止上述普通 UI 操作。这不保证模型一定生成或执行删除任务。

入口登记恢复 locator_key 聚合，候选提示恢复同类控件去重及已操作控件筛选；没有保留后加的子文字标签和独立实例修复。
这是为了尽量复原历史策略；空白容器对应的不同功能行仍可能合并，不保证每个入口轮流获得机会。
导航参考恢复最近 20 条实际转移，历史信息仅作参考，动作仍使用当前元素编号。
不再因未重访某个历史页面状态编号而单独否定任务；完成仍需 Detector 依据实际步骤验证全部业务检查点。
无进展、重复动作、导航和场景预算继续有效，模型声明完成不能代替业务证据。

生成专用投影只带最近两个任务边界，历史入口不包含旧 element ID 和 bounds，生成文本受 generation_max_chars 硬预算限制。
图版本仍为 4，原实验文件不修改。当前实现是依据历史记录重建，并非完整历史源码恢复；模型、实验预算及输出配置未调整。
验证和备份见 [恢复记录](../experiments-baseline/validation/restore-1103-20261023/result.json)。

每个新生成任务必须提供 `test_design`：`method`、非空 `rationale`、非空字符串列表 `coverage_items`、非空 `oracle_basis`，以及 `evidence_contract={baseline,observable_delta,boundary}`。状态迁移和持久化必须有修改前基线；`boundary=external` 只验证目标 App 可观察的部分。支持 `use_case`（主流程）、`equivalence_partitioning`（等价类）、`boundary_value`（边界值）、`state_transition`（状态迁移）、`decision_table`（决策表）、`error_guessing`（错误推测）、`exploratory`（有边界的探索）。等价类、边界、状态迁移、决策表等方法参考 [ISTQB CTFL syllabus](https://istqb.org/wp-content/uploads/2024/11/ISTQB_CTFL_Syllabus_v4.0.1.pdf)；按功能适用性选择，不要求每个功能遍历所有方法。

`coverage_items` 应具体说明代表性输入、真实边界、源状态/事件/目的状态、条件组合或探索目标；`oracle_basis` 说明预期行为的界面、产品规则或一致性依据。不得虚构长度限制、搜索范围或业务规则。Detector 独立判断该依据是否成立，不能仅因不符合模型提出的预期就确认缺陷。方法名称不参与任务身份，换一种方法标签不会绕过去重。历史记录缺少 `test_design` 仍可读取和恢复，新生成回复缺少该字段会触发既有格式重试。

`result.json.exploration_coverage` 报告已观察页面状态和业务验证。保留兼容的 `workflow_coverage` 报告字段；
没有可选实体/操作元数据时该部分为空，不代表操作已测或未测。只有 completed/pass 或 completed/bug 才算业务 verified；
排队或访问页面不算。应用全部页面/功能的分母未知，这些数字不表示整个应用的覆盖百分比。

自主探索候选沿用原字段并新增：

```json
{
  "task_identity": {
    "business_key": "recipe.create",
    "condition_keys": ["valid_required_fields"],
    "verification_keys": ["saved_recipe_visible"]
  },
  "retry_of": null,
  "retry_reason": null
}
```

键列表分别与 `preconditions`／`verification_points` 逐项对应。复用已有键及定义；程序对键做 NFKC、去首尾空白、casefold，按键集合形成身份，禁止覆盖旧定义（定义内容保留大小写）。同一身份的排队／执行中／已验证任务在入队和启动前拦截。受阻或未完成仅可关联最近一次实际执行 ID，并提供条件变化或补测新依据后重试，每项最多两次实际尝试。原因非空并不证明条件已变化，依据判断复用 Explorer；不增加模型审核。

首个候选被拒则丢弃对应动作，其他接收候选留待重新决策。连续三次生成无有效工作以 `task_generation_stalled` 停止，不记作覆盖完成。固定评测任务使用程序生成身份；自定义 Explorer 系统提示词也会追加统一规则。`exact` 无新增 RAG、embedding 或记忆模型请求；不同标识的同义任务仍可能漏判。`semantic` 召回后批量审核，局部反思复用原总结，见 [语义审核说明](SEMANTIC_TASKS.md)。

Detector 的单步检测保留当前场景全部步骤的证据：最近 8 步提供完整记录，更早的步骤提供动作、页面及 UI 观测的精简记录，原始轨迹文件保持完整。`evidence_steps` 使用这些记录的实际 `id`，不能使用数组下标、其他场景、经验库或历史回复中提到但未提供的步骤编号。无效引用会在重试反馈中列出本次可用的步骤编号；不会自动删除无效引用或把缺少证据的结论判为通过。

全部实际请求计入预算；预算或时限到达可提前停止重试。收尾维持 120 秒上限，请求额度从 2 次调整为最多 8 次以容纳格式重试。`model_requests.json` 的 `attempt` 表示网络重试序号、`format_attempt` 表示格式重试序号（均从 0 开始）；格式失败记录 `status: error` 和 `error_kind: output_format`。结果统计分别包含 `transport_retries` 和 `format_retries`。

### 运行时间到期与最后一次输出

达到 `max_runtime_minutes` 后使用独立停止原因 `runtime_exhausted`，正常退出码为 0。动作／请求预算耗尽使用 `budget_exhausted`；HTTP 拒绝、预算到期前的请求超时等真实故障使用 `error`。

已在时限前发出的最后一次请求可继续等待，直到该次请求尝试超时或运行时限加 `finish_seconds` 的收尾期限，以较早者为准。返回内容仍被保存与校验，时间到期后不再执行其中的新动作。等待占用同一段收尾时间，后续场景检测不会重新获得完整收尾额度。请求一直未返回时，明确记录 `status: incomplete`／`error_kind: shutdown_timeout`，控制台说明未收到输出并安全退出。

退出触发时的最后一次请求保存在 `last_inference.json` 和结果的 `last_inference` 字段，包含原始输出、用途、模型及返回状态；场景收尾请求仍写入 `model_requests.json`。运行时间到期时控制台打印该输出及正常收尾提示，评测入口同样停止后续设备操作。

## 4. 启动与检查

在项目根目录运行：

```powershell
$pythonExe = 'D:/anaconda3/envs/android/python.exe'

# 打印生效参数、文件路径和凭据是否存在；不打印密钥、不调用模型或设备
& $pythonExe -X utf8 -m dual_agent_explore --check_config

# 按 YAML 的应用和连接参数检查真实环境
& $pythonExe -X utf8 -m dual_agent_explore --check_environment

# 按当前两个角色检查真实模型的图片和 JSON 输出
& $pythonExe -X utf8 -m dual_agent_explore --check_models

# 按配置启动连续探索
& $pythonExe -X utf8 -m dual_agent_explore

# 一次性覆盖动作预算与测试目标，不修改文件
& $pythonExe -X utf8 -m dual_agent_explore --max_actions 20 --task '创建一条食谱并保存，返回列表验证它存在'
```

`--check_config` 显示 `credentials_present`；false 表示该角色缺少凭据，命令成功退出仅表示配置可解析。模型烟测、真实环境检查和完整在线验收是不同检查，操作步骤见 [验收指南](FILES_AND_ACCEPTANCE_GUIDE.md)。

内置协议还会显示 `request_endpoints`，便于检查中转地址。`normalize_base_url`、`endpoint_url`／`endpoint_url_env`、`model_env`、`auth_type` 是中转 profile 的可选字段；默认官方配置的请求路径约定保持兼容。

指定其他配置仍使用 `--config path/to/config.yaml` 或 `--config path/to/config.json`。未显式指定时使用 `DUAL_AGENT_CONFIG`，再回落至新版本默认 YAML；因此若终端已设置该变量，应先确认它指向预期文件。

| 选择项 | 优先级，从高到低 |
| --- | --- |
| 配置文件路径 | `--config` → `DUAL_AGENT_CONFIG` → 默认 `config/config.yaml`。 |
| 应用、连接、输出与预算 | 显式 CLI 参数 → YAML／JSON 顶层 → 对应分组 → 内置默认值。 |
| Key、可选地址及模型别名 | profile 指定名称的环境变量 → 本地 `api_keys.json` 对应项 → profile 内地址／模型默认值；Key 无硬编码默认值。 |

原入口 `python auto_explore_v1.py --engine dual` 也使用默认 YAML。批量与预训练子进程读取同一套模型／经验配置，可以通过 `--model_config` 指定配置；它们明确传入的应用、端口、预算、输出等参数仍覆盖 YAML。原基准评测入口通过 `DUAL_AGENT_CONFIG` 选择配置，应用、任务、连接和输出由评测环境及其 YAML 控制，不使用这里的单应用运行设置。

运行目录的 `config.json` 保存生效的非认证参数，CLI 覆盖也会反映在单应用快照中。API Key 始终单独加载，不放入 profile。更换配置以一次运行为界，运行中的两个角色不会自动热切换。
