# 双 Agent 连续探索

文档同步日期：2026-10-19。

新增 [任务语义审核与局部反思](SEMANTIC_TASKS.md)：新配置启用 `task_memory.mode: semantic`，可用 `exact` 回退原身份查重。审核仅在新任务批次入队前调用，复用 Detector；反思复用原总结请求。任务向量索引仅本轮有效，收尾释放，完整审计产物保留。下述任务记忆规则继续生效，语义模式在其上增加审核，不保证全库语义唯一。

日常使用只需改 `config/config.yaml` 和 `config/api_keys.json`，然后运行一个入口。模型协议预设已内置，任务记忆预算有默认值。

## 启动

1. 启动项目已有安卓模拟器，在 YAML 中确认应用、ADB 路径和端口。
2. 在本地 `api_keys.json` 填入所用模型或中转站的 Key。
3. 在项目根目录运行：

```powershell
$pythonExe = 'D:/anaconda3/envs/android/python.exe'
& $pythonExe -X utf8 -m dual_agent_explore --check_config
& $pythonExe -X utf8 -m dual_agent_explore
```

`--check_config` 不调用设备或模型。正式启动会先检查图片／JSON 能力，再通过原环境准备应用并探索。

每次新实验（包括 `--check_environment`）启动前都会重新安装应用、重置数据，再注入配置的预置数据并校验结果，不复用旧快照。Broccoli 仅清空菜谱、分类和关联表中的记录，保留数据库表、搜索索引、触发器、Room 元数据及应用设置，不执行 `pm clear`；首次安装时最多等待 10 秒确认菜谱表已建立。其他应用仍通过 `pm clear` 清除私有数据。历史运行产物和共享经验库保留。安装、清理、权限或预置写入失败会停止启动。同一次实验运行期间仍保留新建和修改的数据。

一次性测试任务可用：

```powershell
& $pythonExe -X utf8 -m dual_agent_explore --max_actions 20 --task '创建一条食谱并保存，返回列表验证它存在'
```

## 选择模型

只修改 YAML 中的 `explorer_model` 和 `detector_model`，两个角色可独立选择：

| 配置名 | 用途 | 本地认证字段 |
| --- | --- | --- |
| `ds_v41_flash` | DS 官方／兼容服务，含 DS 推理参数 | `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL` |
| `qwen_38_max` | Qwen 官方／兼容服务，含 Qwen 推理参数 | 同上 |
| `relay_chat`／`relay_responses` | 通用 OpenAI Chat／Responses 服务 | 同上 |
| `relay_anthropic` | 第三方 Anthropic 中转 | 对应的 `CLAUDE_*` 字段 |

模型预设在 `config.py` 中定义。只有新增服务或覆盖高级参数时才需添加可选 `profiles`；原 JSON 配置、四类 API 协议、SSE 和自定义适配器继续支持。DS 与 Qwen 对照应统一初始条件和推理策略；默认预设不是公平排名。

官方和中转统一填写 `OPENAI_*` 三个字段。它们表示接口格式，实际服务由地址决定；切换 DS／Qwen 时同步更新服务 Key、地址和模型名，并选择相应角色预设。两个不同服务同时运行时，使用自定义 profile 的独立查找名称。现有自定义配置继续按其 `api_key_env` 读取凭据。

## 核心流程

```text
原安卓环境观察 → Explorer 决策 → 原环境执行一次动作
             → Detector 检测真实结果 → 更新图和轨迹
             → 继续场景；场景结束后验证、总结并入库
```

| 核心文件 | 职责 |
| --- | --- |
| `engine.py` | 连续场景、目标调度、反馈、预算、受阻处理和收尾。 |
| `agents.py` | Explorer 与 Detector；总结复用 Explorer，不增加 Agent。 |
| `observation.py` | 统一页面观察、元素编号和动作转换，复用原安卓连接。 |
| `graph.py` | 实际页面／跳转、任务去重、补测和状态。 |
| `memory.py` | 人类经验导入、召回、缓存、场景经验与 Chroma。 |
| `task_memory.py` | 本轮测试项身份、覆盖索引、重试限制和有限记忆选择，无向量检索。 |
| `input_projection.py` | 带字段名的完整快照去重，保留任务记忆与原始证据。 |
| `request_logging.py` | 可读请求视图、简短调用日志与实际输入审计。 |
| `legacy_input.py` | 只读解析旧数字协议产物，不用于新模型请求。 |
| `models.py` | 统一模型请求、协议、认证和有限重试。 |

`cli.py` 与 `evaluation.py` 使用共同的模型、经验和观察逻辑。小工具合并在 `utils.py`；`streaming.py` 专门处理 SSE。完整文件说明见 [验收指南](FILES_AND_ACCEPTANCE_GUIDE.md)。

每个实际动作后检测，最后一步和场景检查在清理前完成。保留 ONR／UTR／NLE，操作错误与证据不足不会被计为成功。入口编号、截图和动作对应同一次观察，执行前验证状态。

默认预算仍为 30 分钟／200 动作／600 请求，单场景 20 动作、导航 10 动作。预设数据只在实验开始前由已有环境准备功能加载；探索期间保留所有数据变化，不恢复快照、不重置数据。目标受阻或执行失败时记录 blocked，无进展／重复动作／导航超限时记录 incomplete；离开测试 APK 时先关闭模拟器中的所有应用任务窗口（保留桌面/系统容器），再重新打开 APK，保留退出前证据，从队列、任务记忆或 pending_work 选取未测/未完成工作继续当前运行，不直接以 blocked 结束。重新打开失败最多重试 3 次，窗口关闭和重新打开的详细记录在 application_recoveries.json。每次上游请求尝试最多 60 秒，网络重试最多两次且每次重新计时，所有尝试仍受运行和收尾时限约束；JSON／字段格式异常额外重试最多三次，所有实际请求计入预算。停止新动作后最多额外 120 秒／8 次请求收尾。DS 和 Qwen 预设均启用 JSON mode，共用泛化解析与格式重试；格式重试不重复设备动作。`--max_steps` 保留为弃用别名。

生成候选遇到缺失闭合括号等纯语法错误时，会先尝试一次不含页面证据的局部格式修复；修复结果仍须通过完整字段和身份校验，失败后回退原整批重试。系统选择器等外部边界会把目标 App 已观察到的检查保存在 `boundary_result`，目标整体保持未完成，且不进入普通 GUI 重试。可恢复的 in-app 未完成任务会先于新目标进入一轮恢复规划。

运行时间到期单独返回 `runtime_exhausted`、退出码为 0。最后一次已发出的推理请求在请求超时／收尾期限内等待，输出保存为 `last_inference.json` 并打印到控制台，随后安全退出；时间到期后的推理结果不会触发新设备动作。等待与场景收尾共用同一收尾期限，请求未返回会明确说明。其他预算耗尽使用 `budget_exhausted`，真实故障使用 `error`。

## 本轮任务记忆

已替换旧版“每步注入全量已结束任务和待执行摘要”的实现。程序优先执行队列；当前有任务（包括跨页导航）时 `allow_new_targets=false`，不注入 `task_memory` 或 `pending_targets`，忽略模型违规生成的候选。只有没有当前任务和可执行队列时才允许生成新任务，并注入本轮相关测试项摘要。执行决策保留最近 8 步 `history`；生成专用投影只保留最近两个任务边界。

`task_memory` 分为 `facts` 与 `records`。`facts` 用稳定业务、条件、验证点键和状态保存所有能容纳的测试身份；`records` 只提供当前页面、同 Activity 和近期相关任务的最多三个完整摘要。默认总预算 18000 字符，其中身份事实 8000、完整详情 10000；未展示不代表未测试。完整记录不删除，也不定期调用模型压缩。

当前恢复 11:03 的模型自主选任务和广度探索策略，撤回后加的强制入口轮转与历史页面编号完成拦截。
新语义任务只要求原有 test_intent 字段，不再要求 entity/operation 或按 CRUD 类别调度。
明确允许通过正常 UI 修改、删除预置和本轮创建的实验数据，操作前记录基线、处理任务依赖，操作后检查真实结果。
不设置删除配额，也不恢复运行中快照。原版入口聚合问题按恢复范围保留；详见 [配置说明](CONFIGURATION.md)。

候选任务新增 `task_identity: {business_key, condition_keys, verification_keys}`，两个键列表分别与 `preconditions`／`verification_points` 对应。Explorer 在现有请求中复用已登记的标识与定义；程序规范化键、排序去重后按完整身份查重，不依赖页面、入口、策略或目标措辞。相同键禁止更改条件／验证点定义。关键条件或验证点不同允许补测，在 `reason` 中说明差异；暂不判断验证点集合之间的包含关系。

入队与启动前都检查完整覆盖索引：已排队、执行中、已通过或发现缺陷的相同测试项不重复执行。受阻／未完成只有提供 `retry_of`（最近一次实际执行 ID）和 `retry_reason`（条件变化或补测新依据）才可重试，每项最多两次实际尝试。依据是否充分由正常 Explorer 请求判断，程序只校验关联、非空依据和次数；不空的文字不证明条件已改变。跳过任务和未启动任务不算已测／通过。第一个候选被拒绝时丢弃其动作，不转绑给其他候选；连续三次生成无有效工作则以 `task_generation_stalled` 停止，不宣称覆盖完成。

`graph.json` 为 version 4，保存 `task_ledger`（测试项、定义、执行记录关联和更新顺序），原完整任务／证据保留。新实验初始化空索引，不迁移旧运行；共享经验库继续独立提供操作经验。固定评测任务由程序生成身份，不允许生成无关任务。默认和自定义系统提示词统一追加规则。`exact` 不新增检索或审核请求；`semantic` 新增候选级召回与审核，依然可能漏判不同标识的同义任务，详见 [语义审核说明](SEMANTIC_TASKS.md)。

`explorer.log` 按决策编号记录实际注入的 `task_memory`（执行阶段未注入时为 null）、`allow_new_targets`、序列化字符数、查重／重试事件和本地处理耗时。字符数按 `json.dumps(..., ensure_ascii=False)` 计算，**不是 token 数**；实际 token 使用服务端返回的 usage，缺失为不可用。格式重试复用同一记忆快照。候选被拒后的重新决策仍计入正常请求预算，不承诺总请求数必然下降。

## 模型输入精简

默认 `input.mode: readable`。Explorer 仍接收当前截图，Detector 仍接收动作前后或场景首尾截图；图片数量和清晰度不变。`input_projection.py` 在请求边界保留带字段名的完整控件对象，仅复用内容相同的完整快照，不使用数字类型字典、按列控件数组或字段补丁。当前 UI 在 `observation` 中直接提供并带 `snapshot_id`；其他不同 UI 在 `snapshots` 中，步骤通过 `before/after.snapshot_ref` 引用。所有引用在本次请求内闭合，历史元素编号不能用于当前动作。

快照相等依据页面、Activity、屏幕几何和所有投影控件内容；控件顺序、输入文字、真假／未知状态及未知扩展属性都保留。截图路径或采集时间不同不妨碍相同 UI 复用，但不代表截图相同；图片仍独立发送。仅移除内部元数据和与非空 resource_id 相同的 resource_name。原始 Snapshot、轨迹与截图不修改。

执行阶段不发送生成规则、未覆盖入口；导航参考仅在导航时提供。经验原文记录在 `experience_recall.log`，投影后的实际内容在请求日志。执行决策／单步／总结仍使用 40,000 字符软预算，场景验证为 60,000；新任务生成使用独立的 `generation_max_chars=40000` 硬预算，只带最近两个任务边界。字符不是 token。

Detector 可以通过 `evidence_request: {step_ids: [...], reason: ...}` 补看最多两个当前场景步骤的原始观察和最多四张截图；每次检测最多补看一轮，不操作设备，计入请求和时间预算。证据缺失或预算不足保持 inconclusive。场景通过／缺陷结论必须原样返回各验证点，不能改写成无法绑定的文字。

`requests/*.json` 是按请求／格式重试编号保存的可读视图，包含系统提示词、解析后的完整 context、截图引用和统计，模型调用前即保存首轮视图。`explorer.log`、`detector.log` 保留短摘要和视图位置；`execution.log` 记录设备实际执行的任务、控件、动作、预期、检测结论和证据位置。模型建议不标为已执行。

`model_requests.json` 每个网络尝试的 `input` 保存实际 system、text、images 和统计；`explorer.inputs.log`、`detector.inputs.log` 保存完整发送文本、原始输出及格式尝试。可读视图是同一输入的展示形式，不是逐字 HTTP 报文。`prompts.json` 是基础提示词快照，最终阶段提示词以实际请求为准。服务端 usage 缺失为未知。日志不调用模型。

设置 `input.mode: original` 可回退原文本输入和默认提示词；旧配置 `compact` 自动映射到 `readable`，配置快照记录实际模式。任务记忆原样复制，仍仅生成阶段提供且预算独立，不因输入超限裁剪；任务索引、查重、重试和队列逻辑不变。旧数字输入仅可用 `legacy_input.py` 离线阅读，不进入新请求。

运行 `python -X utf8 dual_agent_explore/validation/replay_inputs.py` 进行离线快照保真检查；加 `--online` 使用配置中的模型进行 `original`／`readable` 同输入对比，无设备动作。回放产物写入 `experiments-dual-agent/validation/input-compaction/`，真实历史与合成边界案例分别标识。约 50% token 节省是目标，需以含重试／补看的服务端 usage 验证，旧数字协议的约 85% 结果不代表当前收益。

## 产物与其他入口

运行保存在 `output/runs/<app>/<run_id>/`，包含配置、图、轨迹、截图、缺陷、请求、待处理工作和结果。逐步原子保存，不清空历史；`output/<app>_v1_result.json` 是最近一次结果的兼容入口。只有明确验证的场景计入 `total_methods_tested`。

运行中可打开本轮 `explorer.log` 和 `experience_recall.log`，按共同的决策编号（如 `D000001`）对照“当前任务 → 召回经验 → Explorer 输出”。前者保留原始输出、格式重试、决策前当前任务（ID／描述／状态／验证点／导航）、程序实际绑定的任务及场景总结任务；候选目标只标为新提出任务，动作校验通过后才标记“已准备执行”。后者记录查询文本、top-k、阈值、缓存命中、耗时、实际返回的完整经验及来源，也记录空库、无匹配和检索错误。经验提供给模型不证明模型已采用，实际动作执行以 `trajectory.json` 为准。

两份 UTF-8 文本日志每次事件后立即追加，默认启用；路径列入 `result.json.artifacts` 的 `explorer_log` 和 `experience_recall_log`。自主探索和基准评测共享这套逻辑，不增加模型或检索调用，不改变任务调度。

- 单应用兼容入口：`python auto_explore_v1.py --engine dual ...`。
- 批量入口：`python run_dataset.py broccoli --engine dual ...`。
- 经验预训练入口：`python pretrain_experience.py --run --engine dual ...`。
- 原基准入口：`python eval.py --llm dual_agent ...`，由评测环境执行动作并显式反馈、收尾。

## 文档与验证

- [人工验收指南](FILES_AND_ACCEPTANCE_GUIDE.md)：每个文件、可复制命令、结果检查和各入口。
- [配置说明](CONFIGURATION.md)：可选参数、旧格式兼容和扩展模型。
- [中转指南](RELAY_API_GUIDE.md)：第三方地址、模型别名及认证。
- [验证记录](VALIDATION.md)：已验证内容与未完成验收。

```powershell
& $pythonExe -X utf8 -m unittest discover -s dual_agent_explore/tests -v
```

状态：2026-10-20 修复 semantic `test_intent` 顶层误放和动作字段校验导致的整轮终止，新增
`covered_subset` 子集重测拦截、紧凑覆盖索引及单步/场景缺陷事件合并；199 项本地测试通过，
详见 [验证记录](VALIDATION.md)。设备对照仍需在修复后的版本上重跑，长期重复率、有效覆盖与
费用／延迟收益尚未验收。旧实现暂留供对照，新主链路不使用 BFS、旧 Planner 或小模型 Actor。
