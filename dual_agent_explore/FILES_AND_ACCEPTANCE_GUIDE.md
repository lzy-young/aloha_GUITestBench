# 文件说明、启动方法与人工验收指南

文档同步日期：2026-10-17。快速启动见 [README](README.md)，日常配置见 [配置说明](CONFIGURATION.md)，使用第三方服务时再看 [中转指南](RELAY_API_GUIDE.md)。

本文按当前代码介绍新版本，供你自己启动和验收。所有命令从项目根目录 `D:\aloha\aloha_GUITestBench` 执行，使用项目已有的安卓环境。

当前状态：双 Agent 主链路已实现；2026-10-17 可读输入版 158 项本地测试通过，并已进行真实模型同证据回放。当前使用完整可读快照去重，保留截图和任务记忆；历史回放不代表长期设备探索效果不变。最新在线复测及分阶段证据见 [VALIDATION.md](VALIDATION.md)。

## 1. 先了解程序结构

```text
单应用启动：python -m dual_agent_explore
                │
                ▼
        cli.py：参数、配置、模型烟测、环境准备
                │
                ▼
        engine.py：连续探索与场景生命周期
                │
     ┌──────────┼───────────────┐
     ▼          ▼               ▼
 agents.py   graph.py        memory.py
 两个 Agent  页面图与任务     经验召回与总结入库
     │
     ▼
 models.py / streaming.py：统一远程模型调用

真实观察和动作：
 observation.py：AndroidAdapter、Snapshot、动作校验
                │
                ▼
  AppEnvironmentManager → MobileBaseEnv → SimpleAdbEnv
                │
                ▼
          项目现有 Android 模拟器
```

Explorer 把“观察、生成测试目标、规划、输出动作”合在一次决策中；Detector 分析实际执行证据并给出缺陷或补充验证建议。环境负责执行动作，Detector 不操作设备。经验总结复用 Explorer 的模型，不是第三个 Agent。

## 2. 新文件夹内每个文件的作用

以下覆盖新版本的源码、配置、测试和文档。`__pycache__/` 与 `.pyc` 是 Python 自动生成的缓存，不是需要修改或单独启动的模块。

| 文件 | 大致功能 | 你通常什么时候查看／修改 |
| --- | --- | --- |
| `__init__.py` | 声明新包和版本；导入包不会启动模型或连接设备。 | 查看版本。 |
| `__main__.py` | 支持 `python -m dual_agent_explore`，转到 CLI。 | 常规启动无需修改。 |
| `cli.py` | 解析参数、读取配置、检查凭据、执行图片烟测；创建现有环境、准备应用并启动探索；也处理经验导入与索引重建。 | 查看启动参数、初始化错误。 |
| `config.py` | 定义五种内置模型／中转预设、预算和运行参数；加载 YAML／JSON 与独立认证文件，可选扩展 profile，生成仅包含使用模型且不含密钥的快照。 | 增加配置字段或排查配置错误。 |
| `config/config.yaml` | 默认配置，与原 Aloha 的使用习惯一致；顶层设置角色模型、预算、安卓连接和经验参数。 | 日常修改参数。 |
| `config/api_keys.json` | 本地密钥和可选服务地址，被 Git 忽略；初次创建时使用空白模板。 | 填入本次所用模型的 API Key。 |
| `config/api_keys.example.json` | 可提交的空白认证模板。 | 重新获取代码后创建本地密钥文件。 |
| `agents.py` | 实现 `ExplorerAgent` 与 `DetectorAgent`；约定 JSON 输出并校验目标、动作意图、验证结果和缺陷证据；提供场景总结。 | 调整探索／检测策略和输出契约。 |
| `input_projection.py` | 当前界面直接提供，历史引用本请求内的完整快照，保留语义字段与任务记忆，不使用数字编码或补丁。 | 查看模型实际获得哪些观察证据。 |
| `request_logging.py` | 保存 `requests/*.json` 可读请求视图和简短调用日志，完整发送文本另存审计日志。 | 阅读实际输入及定位重试。 |
| `legacy_input.py` | 仅离线阅读早期数字协议产物。 | 核查旧实验，不用于新请求。 |
| `models.py` | 统一请求／响应、HTTP 客户端、四类协议适配器、适配器注册；`ModelClient.for_role()` 统一角色模型与认证初始化，控制预算、累计超时及重试并记录实际用量。 | 换模型服务、接入新协议、排查模型请求失败。 |
| `streaming.py` | 读取 SSE，累计最终输出；区分普通文本与思考内容，检查终止事件。 | 排查流式响应，新增流式协议映射。 |
| `observation.py` | 定义 `Snapshot` 和 `AndroidAdapter`；`Snapshot.from_image()` 统一自主／评测入口的元素编号、指纹和上下文；采集截图／UI 树，检查应用边界并转换动作。 | 排查“点错位置”、状态变化或设备接入问题。 |
| `graph.py` | 使用字典和有向邻接表记录页面、真实边、入口、目标及当前进度；目标去重、调度与 JSON 保存。 | 查看图结构、目标排队和导航参考。 |
| `engine.py` | 主流程 `ExplorationSession`；连续执行场景，组织召回、决策、执行后检测、场景验证、总结、受阻处理、预算和收尾。 | 查看整个探索过程、停止原因及统计。 |
| `memory.py` | `ExperienceStore.from_config()` 统一经验银行路径；兼容经验 JSON 和 Chroma，提供导入、top-3 召回、查询缓存、场景经验入库与索引重建。`last_recall` 保存最近一次查询／缓存／匹配来源／错误诊断，`recall(summary)` 返回结构不变。 | 检查人类经验是否被召回、新经验是否入库。 |
| `utils.py` | 合并原子 JSON 保存、UTF-8 事件追加日志、可选提示词加载与服务地址处理；不初始化 Agent 或设备。 | 排查保存、提示词覆盖或中转路径。 |
| `evaluation.py` | `DualAgentAdapter`，把新框架接到原 `MobileAgentEnv`；提供 `call`、`before_action`、`after_action`、`finalize` 和旧轨迹格式。 | 验收基准评测入口、动作只执行一次。 |
| `environment_probe.py` | 不调用远程模型的真实动作探针；默认进入 broccoli 的“新建食谱”页面，再返回列表，保存截图、轨迹和跳转图。 | 单独验证安卓环境能采集和执行动作。 |
| `tests/__init__.py` | 测试包标识。 | 无需单独启动。 |
| `tests/test_framework.py` | 主框架测试：多步连续场景、图／任务、动作定位、最后一步检测、预算、模型／环境失败、经验与协议契约。 | 运行自动化验证。 |
| `tests/test_recall_logging.py` | 验证召回日志和实际请求内容一致、缓存／空结果／错误诊断、去重后任务绑定、导航、动作未采用以及评测共享日志；检查调用次数保持不变。 | 验证日志准确性。 |
| `tests/test_regressions.py` | 回归测试：评测反馈／清理顺序、状态过期、操作错误、场景预算、经验失败保存、UI 属性、键码、ADB 错误、SSE 和累计期限。 | 验证具体兼容问题不会再次出现。 |
| `tests/test_config.py` | 配置测试：YAML、旧 JSON、角色参数、CLI／环境变量优先级、本地密钥加载及输出隔离。 | 验证配置调整和认证接入。 |
| `tests/test_relay.py` | 中转契约与本地 HTTP 服务测试，验证路径、模型别名、认证、图片传输和失败证据。 | 验证第三方接入代码；不等于真实站点验收。 |
| `README.md` | 新版本的概览、基础使用和 API 扩展约定。 | 快速入门。 |
| `CONFIGURATION.md` | 配置字段、模型切换、认证文件及最短启动方式。 | 按原 Aloha 的习惯改参数并启动。 |
| `RELAY_API_GUIDE.md` | 第三方中转配置、同 Aloha 的凭据字段、协议选择、地址及认证处理。 | 使用中转站提供的模型服务。 |
| `VALIDATION.md` | 已完成检查、真实环境证据位置及尚未完成的在线验收。 | 区分“代码测试通过”和“方法在线验证通过”。 |
| `FILES_AND_ACCEPTANCE_GUIDE.md` | 本文，逐文件说明和人工验收操作步骤。 | 你自己验收时对照执行。 |

建议阅读顺序：本文 → `CONFIGURATION.md` → `config/config.yaml` → `cli.py` → `engine.py` → `agents.py` → `observation.py` → `graph.py`／`memory.py`。不需要逐个运行这些文件，常规启动只运行模块入口。

## 3. 新版本复用或适配的原项目文件

| 原项目文件 | 在新链路中的作用 |
| --- | --- |
| `auto_explore_v1.py` | 兼容启动入口，默认转入新引擎；`--engine legacy` 转入保留的旧实现。 |
| `run_dataset.py` | 批量应用启动、日志、应用级续跑；向新引擎传入模型配置和动作预算。 |
| `pretrain_experience.py` | 选择应用、逐应用积累经验，传递已有经验银行并检查有效场景数。 |
| `apk_lifecycle.py` | 原有模拟器生命周期、每次应用尝试的资源管理和批量恢复控制。 |
| `environment.py` | 原 `MobileAgentEnv`；在基准评测循环中显式验证状态、执行动作、反馈检测、收尾后释放环境。 |
| `eval.py` | 原基准任务入口，读取任务 JSON，创建 `MobileAgentEnv` 并运行。 |
| `configs/android_env.yaml` | 基准评测使用的设备端口、ADB 路径及输出根目录。单应用 CLI 默认读取新版本 `config/config.yaml`，命令行可覆盖。 |
| `GUITestBench/app_environment.py` | 应用准备、安装、版本和快照管理，统一环境动作执行。 |
| `GUITestBench/mobile_env.py` | 现有环境底座、启动应用、初始数据注入、快照和状态接口。 |
| `GUIAgent/simple_env.py` | 底层 ADB 截图、UI XML 解析、设备命令执行。新版本复用这个后端。 |
| `GUIAgent/state_fingerprint.py` | 现有结构指纹计算；新框架只复用这一独立能力，不初始化旧 Agent。 |
| `GUITestBench/app_registry.py` | 原应用注册和版本分类。 |
| `GUITestBench/constant.py` | 应用包名、Activity、APK 路径和原环境映射。 |
| `GUITestBench/database/data.json` | 自主探索准备应用时使用的初始数据。 |
| `GUITestBench/app_states.json` | 原环境保存的安装／配置／快照状态；由环境管理。 |
| `GUITestBench/config_files/*.json` | 原基准任务，包含应用、任务描述及缺陷信息。 |
| `docs/dual_agent_refactor_plan.md` | 重构计划和最终验收要求。 |

旧 `auto_explore_v1/`、旧 Planner／Actor 和相关提示词目前仍保留，作为对照和回退；新默认运行链路不调用它们。运行时的经验银行、截图和实验结果不属于源码文件。

## 4. 第一次启动：准备 PowerShell 与模拟器

### 4.1 设置本次验收使用的路径

打开 PowerShell，复制以下内容。使用绝对 Python 路径可以避免误用其他 Conda 环境。

```powershell
$projectRoot = 'D:\aloha\aloha_GUITestBench'
$pythonExe = 'D:\anaconda3\envs\android\python.exe'
$adbExe = 'D:\ProgramData\Sdk\platform-tools\adb.exe'
$modelConfig = Join-Path $projectRoot 'dual_agent_explore\config\config.yaml'
Set-Location -LiteralPath $projectRoot

& $pythonExe -X utf8 -c "import PIL, chromadb, android_env; print('Python dependencies OK')"
& $pythonExe -X utf8 -m dual_agent_explore --help
```

预期：依赖检查通过，帮助中出现 `--app`、`--config`、`--max_actions`、`--check_environment` 和 `--check_models`。如果 Python 或 ADB 安装路径不同，先修改上述变量。

本文不要求启动原来的本地小模型服务。Chroma 可能使用本地嵌入模型做经验检索，这与 Explorer／Detector 的远程决策模型是不同用途。

### 4.2 确认目标设备

```powershell
& $adbExe devices
& $adbExe -s emulator-5556 shell getprop sys.boot_completed
```

预期：设备列表包含 `emulator-5556 device`，启动状态返回 `1`。若模拟器已经运行，直接复用它。

如果没有启动目标设备，可以在另一个 PowerShell 窗口运行项目已有 AVD：

```powershell
& 'D:\ProgramData\Sdk\emulator\emulator.exe' -avd GUITestBench -port 5556 -grpc 8557
```

等待模拟器进入桌面，再回到验收终端检查启动状态。这里使用已有 `GUITestBench` AVD，不新建执行环境。需要先查看本机 AVD 名称时运行：

```powershell
& 'D:\ProgramData\Sdk\emulator\emulator.exe' -list-avds
```

如果你选择其他控制台端口，需要同步修改后续命令的 `--console_port` 和 ADB 的设备编号。单应用示例统一使用 5556／8557；原基准 YAML 当前 grpc 参数为 8558，SimpleAdbEnv 的动作后端仍使用 ADB，grpc 参数保留兼容性。

### 4.3 配置本次使用的 API 凭据

推荐直接在本地编辑 `dual_agent_explore/config/api_keys.json`：DS、Qwen 与 OpenAI 兼容中转统一填写 `OPENAI_API_KEY`／`OPENAI_BASE_URL`／`OPENAI_MODEL`，分别表示实际服务密钥、接口根地址和实际模型名。这个文件已被 Git 忽略，不进入运行快照；文件缺失时按 [配置说明](CONFIGURATION.md) 从空白模板复制。

本指南的 `$modelConfig` 指向默认 YAML。首次跑 DS 时，选择 `ds_v41_flash` 并在统一认证字段填写 DS 的 Key、地址和模型；再跑 Qwen 时，将两个角色改为 `qwen_38_max`，同时更新三项服务配置。每次切换重新检查配置并使用独立输出目录。两个服务同时运行时使用独立自定义 profile；旧 JSON 配置读取能力仍兼容。

先检查配置，无模型请求、无设备操作：

```powershell
& $pythonExe -X utf8 -m dual_agent_explore --check_config
```

也可继续使用以下隐藏输入方式设置当前 PowerShell 环境变量，环境变量优先于文件；不需要同时采用两种方式。

```powershell
# 当前所用服务的 Key：DS、Qwen 或中转均用同一字段
$testingApiSecret = Read-Host '输入当前模型服务 API Key' -AsSecureString
$env:OPENAI_API_KEY = [System.Net.NetworkCredential]::new('', $testingApiSecret).Password
Remove-Variable testingApiSecret
```

这些环境变量只对当前终端及其启动的子进程生效，换终端后需要重新设置。本地认证文件则每次启动自动读取。程序不会自动读取 `.env` 或旧 Agent 的认证文件。

模拟器已运行且 YAML 中的路径、应用和模型符合本次测试时，最短启动命令是：

```powershell
& $pythonExe -X utf8 -m dual_agent_explore
```

同协议切换服务时修改认证文件中的 `OPENAI_BASE_URL`、`OPENAI_MODEL` 和 `OPENAI_API_KEY`；供应商推理参数由所选预设控制。新增独立服务可添加自定义 profile，新私有协议需要适配器。官方预设地址填协议根路径，程序会追加 `/chat/completions`；`relay_*` 另支持完整方法路径补全。

第三方中转推荐使用内置 `relay_*` profile；它们另支持域名／版本根路径／完整方法 URL 的自动补全。按 [中转接入指南](RELAY_API_GUIDE.md) 填写 `OPENAI_*` 或 `CLAUDE_*`，先用 `--check_config` 看实际请求地址，再用 `--check_models` 做真实服务检查。

## 5. 按顺序亲自验收

### 第一步：只检查真实环境，不调用模型

```powershell
& $pythonExe -X utf8 -m dual_agent_explore --app broccoli --check_environment --console_port 5556 --grpc_port 8557 --adb_path $adbExe --output experiments-dual-agent/manual/environment
```

这一步不调用模型，但会重新安装目标应用、重置数据并重新注入预置数据；Broccoli 仅清空菜谱、分类和关联记录，保留表结构、索引、触发器、Room 元数据和设置，不执行 `pm clear`，其他应用仍清除私有数据。旧快照不参与初始化，无需添加 `--force_reinstall`。安装、清理、权限、预置写入或基线保存失败时停止，不会继续探索。历史实验目录和经验库保留。

数据准备仅发生在实验开始前。探索过程中不恢复快照或重置数据，新增食谱等状态会保留到后续验证；发生阻塞、执行失败或无进展时保留证据并结束相应目标。

检查终端打印的产物位置，打开其中的 `observation.json` 和 `screenshots/000001.png`：截图应与模拟器相符，UI 文本、元素边界和 Activity 应属于目标应用。

### 第二步：真实执行两个动作，不调用模型

```powershell
& $pythonExe -X utf8 -m dual_agent_explore.environment_probe --app broccoli --console_port 5556 --grpc_port 8557 --adb_path $adbExe --output experiments-dual-agent/manual/environment
```

观察模拟器进入“新建食谱”页面，再返回列表。预期结果包含 `environment_check: passed`、`actions: 2`、`returned_to_initial_page: true`。

打开打印出的 `action_checks/<检查编号>/`：核对 `trajectory.json` 的前后截图与 `graph.json` 的边。这个探针只证明环境能执行动作，不包含 Explorer／Detector 模型，不等于方法验收通过。

### 第三步：分别检查模型是否能读图片并返回 JSON

```powershell
& $pythonExe -X utf8 -m dual_agent_explore --check_models --config $modelConfig --output experiments-dual-agent/manual/ds
```

先检查 YAML 当前选择且已填写凭据的模型。切换 Qwen 后重跑同一命令，并把 `--output` 改为 `experiments-dual-agent/manual/qwen`。程序生成一张随机验证码图片，让模型读取图片并返回 JSON，输出位于 `model_checks/<检查编号>/`。预期 `result.json` 中 `vision_check` 为 `true`；返回的模型信息缺失时不能假定具体版本已确认。

这一步不操作设备。模型连通、图片检查和 JSON 检查通过后，再进行实际探索。正常单应用启动也会先做这项烟测。

### 第四步：先跑一个固定任务，观察多步场景

建议先用一个明确且能在当前应用内验证的任务：

```powershell
& $pythonExe -X utf8 -m dual_agent_explore --app broccoli --config $modelConfig --console_port 5556 --grpc_port 8557 --adb_path $adbExe --max_actions 20 --max_runtime_minutes 8 --task '创建一条标题为 Dual Agent Acceptance 的食谱，填写一段说明并保存，然后回到食谱列表，验证该食谱存在。' --output experiments-dual-agent/manual/create-save-ds
```

你应重点检查：模型是否连续完成创建、填写、保存和返回；是否在实际保存后验证列表结果；每个实际动作是否有 Detector 反馈；场景是否被明确验证，而不是因为按钮点过就算成功。

固定任务模式限制测试目标，不自动扩展其他业务目标。即使环境动作都成功，如果业务证据不足，场景仍可能是 `incomplete`／`inconclusive`。用满动作预算时停止原因可能为 `budget_exhausted`，这不代表应用覆盖完成。

再使用独立输出目录分别验收：

| 场景 | 可替换的 `--task` 内容 | 你应核对的业务结果 |
| --- | --- | --- |
| 搜索与清空 | 搜索一个初始数据中的食谱，验证结果包含目标，然后清空搜索并验证列表恢复。 | 搜索结果正确，清空后显示原列表。 |
| 设置与返回 | 打开设置页面，观察可配置选项，再返回食谱列表，验证已回到列表。 | 页面与返回目标正确，未无故退出应用。 |
| 已知缺陷 | 使用项目已有缺陷任务描述，要求验证对应操作的真实结果。 | 缺陷证据匹配任务和截图；正常提示、误操作不能直接算缺陷。 |

其他场景继续使用相同启动参数，把 `--task` 与 `--output` 改成对应内容。不要根据一次“检测出 bug”就判定检测正确，还要人工复核。

### 第五步：运行自主连续探索

省略 `--task`，Explorer 会根据当前页面、经验和反馈生成目标：

```powershell
& $pythonExe -X utf8 -m dual_agent_explore --app broccoli --config $modelConfig --console_port 5556 --grpc_port 8557 --adb_path $adbExe --max_actions 30 --max_runtime_minutes 10 --output experiments-dual-agent/manual/explore-ds
```

先用小预算观察方法是否可行。再扩大到计划默认预算：

```powershell
& $pythonExe -X utf8 -m dual_agent_explore --app broccoli --config $modelConfig --console_port 5556 --grpc_port 8557 --adb_path $adbExe --max_actions 200 --max_runtime_minutes 30 --output experiments-dual-agent/manual/explore-ds-full
```

运行 Qwen 时将两个角色改为 `qwen_38_max`，同时将 `OPENAI_*` 三个字段改为 Qwen 的实际服务配置，仍使用 `--config $modelConfig`，输出目录改为独立的 Qwen 目录。DS 内置预设启用低强度推理，Qwen 内置预设关闭推理；性能对照需要在模型能力允许的范围内统一实验条件。

普通步骤通常调用 Explorer 和 Detector 各一次；场景结束还有业务结果检测与经验总结。当前控制台主要显示环境日志和最终摘要，实时细节请查看逐步更新的 JSON。运行中按 `Ctrl+C` 会尝试记录 `interrupted` 并收尾；收尾可能继续等待模型，最多使用配置的额外收尾期限。

## 6. 验收时查看什么文件

普通探索的目录结构如下：

```text
你指定的 output/
├─ broccoli_v1_result.json         最近一轮的兼容结果入口
├─ model_checks/                   启动前模型图片检查，独立于探索记录
├─ experience_db/                  共享经验 JSON
├─ .chroma/                        共享经验索引
└─ runs/broccoli/<run_id>/          每轮独立保存
   ├─ config.json
   ├─ prompts.json
   ├─ graph.json
   ├─ trajectory.json
   ├─ screenshots/
   ├─ bugs.json
   ├─ model_requests.json
   ├─ explorer.log
   ├─ experience_recall.log
   ├─ pending_work.json
   └─ result.json
```

| 产物 | 具体检查内容 |
| --- | --- |
| `config.json` | 两个角色实际引用的模型、服务配置、预算、经验路径。 |
| `prompts.json` | 本轮 Explorer 和 Detector 提示词，便于复核实验条件。 |
| `graph.json` | version 3：`pages` 是页面，`edges` 是实际转移，`targets` 是每次执行记录，`task_ledger` 保存结构化测试项、条件／验证点定义和执行关联，`current` 是当前进度；跳过／未启动任务不算已测，不要把页面访问次数当作场景完成数。 |
| `trajectory.json` | 每步的 `before`、`after`、`action`、`expected`、`execution_error`、`detection_status`、`detection`；按截图引用逐步复核。 |
| `screenshots/` | 观察证据。截图数量可能大于动作数，因为执行前还会重新观察。 |
| `bugs.json` | 合并后的缺陷事件：类型、说明、`evidence_steps`、目标 ID、`sources` 和 `occurrences`；用对应步骤的前后截图核实。 |
| `model_requests.json` | 模型角色、请求用途、尝试次数、状态、耗时、返回模型、用量和最终文本输出。 |
| `explorer.log` | 记录共同决策编号、当前任务、原始输出／格式重试、程序绑定；另记录实际注入的有限任务记忆（执行阶段为 null／0 字符）、省略计数、查重／重试／跳过原因和本地处理耗时。字符数不是 token 数，服务端 usage 缺失时标不可用。首个候选被拒则丢弃动作，连续三次无有效生成停止原因是 task_generation_stalled；实际执行以轨迹为准。 |
| `experience_recall.log` | 每次召回后追加时间、决策编号、页面／截图、当前任务、查询、top-k、阈值、缓存命中、耗时、返回经验 ID／相似度／完整内容／来源文件与轨迹；空库、无匹配、未接入和检索错误也记录。缓存命中记录此次真正提供给 Explorer 的经验。 |
| `pending_work.json` | 未完成的步骤检测、场景检测或总结；非空时逐项检查原因。 |
| `result.json` | 停止原因、已验证场景数、页面数、动作／请求数、错误、延迟和最后一次推理输出。 |

读取某次运行的结果时，以它自己的 `runs/.../result.json` 为准。顶层 `<app>_v1_result.json` 会指向最近一次结果内容，不能代表全部历史轮次。

### 用 PowerShell 快速查看一轮结果

以下示例读取上面的短程自主探索输出：

```powershell
$acceptanceOutput = Join-Path $projectRoot 'experiments-dual-agent\manual\explore-ds'
$acceptanceResult = Get-Content -LiteralPath (Join-Path $acceptanceOutput 'broccoli_v1_result.json') -Raw | ConvertFrom-Json
$acceptanceResult | Select-Object run_id, stop_reason, pages_discovered, total_methods_tested, actions, model_requests, bug_count, raw_bug_count
$acceptanceResult.step_latency
$acceptanceResult.request_statistics
$acceptanceResult.errors
$acceptanceResult.pending_work

$acceptanceGraph = Get-Content -LiteralPath $acceptanceResult.artifacts.graph -Raw | ConvertFrom-Json
$acceptanceGraph.targets.PSObject.Properties.Value | Select-Object goal, status, verdict, end_reason, summary_status

$acceptanceTrace = Get-Content -LiteralPath $acceptanceResult.artifacts.trajectory -Raw | ConvertFrom-Json
$acceptanceTrace | Select-Object id, target_id, detection_status, execution_error, total_seconds
```

任务状态：`pending / running / completed / blocked / incomplete`。验证结果另列为 `pass / bug / inconclusive`。`total_methods_tested` 现在只表示明确验证完成的场景数；它不是点击数或访问页面数。

停止原因：

| 值 | 解读 |
| --- | --- |
| `known_scope_exhausted` | 当前已发现的范围处理完，不表示整个应用全部覆盖。 |
| `runtime_exhausted` | 运行时间到期，保留最后一次输出并正常收尾。 |
| `budget_exhausted` | 动作或请求预算耗尽，需结合未完成任务判断覆盖。 |
| `blocked` | 测试受阻，检查前置条件、应用边界、结束原因和证据。 |
| `interrupted` | 用户中断。 |
| `error` | 模型、环境、解析或程序错误，检查错误与待处理记录。 |

CLI 的退出码 `0` 也可能对应预算耗尽或受阻；**退出码为 0 不是业务验收通过的证明**。当前 `online_acceptance` 保守地保持 `not_completed`，不会因一次运行自动改成通过，你应另外记录人工验收结论。

## 7. 单独验收人类经验与总结

准备你已有的兼容经验 JSON，结构包含 `state_summary` 和 `experiences[]`；每条经验需有 `strategy_description`。例如记录“保存后返回列表核对新增记录”的人工测试经验。

```powershell
$humanExperiencePath = Read-Host '输入已有经验 JSON 文件的完整路径'
& $pythonExe -X utf8 -m dual_agent_explore --import_experience $humanExperiencePath --config $modelConfig --output experiments-dual-agent/manual/with-memory
```

然后在**相同 output** 下运行固定任务或自主探索，才能使用刚导入的相对路径经验银行：

```powershell
& $pythonExe -X utf8 -m dual_agent_explore --app broccoli --config $modelConfig --console_port 5556 --grpc_port 8557 --adb_path $adbExe --max_actions 30 --max_runtime_minutes 10 --output experiments-dual-agent/manual/with-memory
```

Markdown 或轨迹文件也可通过 `--import_experience` 导入，但需要 Explorer 模型提取；兼容 JSON 导入不需要远程模型调用。Chroma 初次索引或召回可能需要嵌入模型缓存／下载。

验收三件事：目标中的 `experience_sources` 是否引用已有经验；明确验证完成后是否新增 `experience_db/state_scene_*.json` 且引用真实步骤；再运行一次时，是否出现引用新经验的策略／目标。

现在可以直接查看本轮 `experience_recall.log`，按 `decision_id`（如 `D000001`）对照 `explorer.log` 中的“决策编号”。核对 `query`、`top_k`、`threshold`、`cache_hit`、`seconds`；`matches` 给出经验 ID／相似度／JSON 文件，`experiences` 是实际传入 Explorer 上下文的完整列表，其中 `_source_trace` 保留导入或场景轨迹来源。空结果看 `empty_reason` 和中文说明，检索失败看 `error`，原有错误处理仍执行。

首次生成任务时，召回日志中的 `current_task` 与 Explorer 的“决策前当前任务”可能为空；查看紧随输出的“本次绑定任务”，这是程序去重和选择后的真实任务。已有任务时核对两处 ID 一致及是否导航；格式重试使用同一决策编号，不会重复召回。只有动作校验通过才标“已准备执行”，过期动作或未采用动作可能没有轨迹，因此执行证据仍检查 `trajectory.json`。

两份日志默认写在当前运行目录，不需要新增配置。`result.json.artifacts.explorer_log` 与 `experience_recall_log` 给出对应路径，自主与基准评测入口行为一致；新日志不增加模型或检索调用。经验“提供给模型”不等于模型采用；`experience_sources` 仅是模型声明，判断经验是否影响策略还要结合输出，必要时比较相同初始条件下有经验和无经验的运行。

索引失败时经验 JSON 先保存，之后可以重建：

```powershell
& $pythonExe -X utf8 -m dual_agent_explore --rebuild_index --config $modelConfig --output experiments-dual-agent/manual/with-memory
```

总结失败应留下原轨迹和 `pending_work.json`，不能通过清空经验库来掩盖失败。相对经验路径随 output 变化；想使用固定的现有经验银行，可在配置 `memory.db_dir` 与 `memory.chroma_dir` 中填写对应的绝对路径。

## 8. 验收原有的其他启动入口

### 8.1 兼容单应用入口

```powershell
& $pythonExe -X utf8 auto_explore_v1.py --engine dual --app broccoli --config $modelConfig --adb_path $adbExe --max_actions 30 --max_runtime_minutes 10 --output experiments-dual-agent/manual/compat-entry
```

与模块入口使用同一新主链路。`--engine legacy` 才会切到旧实现；常规新版本验收不需要这个参数。

### 8.2 批量入口：先只跑一个应用

```powershell
& $pythonExe -X utf8 run_dataset.py broccoli --engine dual --model_config $modelConfig --max_actions 30 --hours 0.1667 --console_port 5556 --grpc_port 8557 --adb_path $adbExe --output experiments-dual-agent/manual/batch --new_run --no_restart_emulator --keep_screenshots
```

这里约为每应用 10 分钟；`--no_restart_emulator` 表示使用你已经启动的模拟器。检查应用日志、批次状态和本轮应用结果。以后添加其他已有 APK 应用名即可。

批量入口使用 `--model_config`，单应用入口使用 `--config`。续跑时去掉 `--new_run` 并保留原有运行参数，或指定已有 `--run_dir`；它是应用级续跑，不是从中断时的某个动作直接续接设备状态。

### 8.3 经验预训练入口

先预览符合当前 APK 条件的选择，再正式运行：

```powershell
& $pythonExe -X utf8 pretrain_experience.py --count 1 --seed 42 --dry-run
& $pythonExe -X utf8 pretrain_experience.py --count 1 --seed 42 --run --engine dual --model_config $modelConfig --max_actions 30 --hours 0.1667 --console_port 5556 --grpc_port 8557 --adb_path $adbExe --no_restart_emulator --keep_screenshots
```

预训练入口需要原项目已有的 aapt／APK 条件。默认 `--min_methods 1` 要求至少一个已验证场景；短预算达不到门槛会报失败，不能把零有效场景算成成功预训练。产物位于终端输出的 `pretrain_runs/...`，检查每应用 `attempt` 和传递后的经验银行。

### 8.4 原基准评测入口

这个入口从 `configs/android_env.yaml` 读取设备参数。先核对其中的 `console_port`、`grpc_port`、`adb_path` 和 `experiment.exp_root`。

```powershell
$env:DUAL_AGENT_CONFIG = $modelConfig
Get-Content -LiteralPath 'configs/android_env.yaml'
Get-Content -LiteralPath 'GUITestBench/config_files/23.json'
& $pythonExe -X utf8 eval.py --llm dual_agent --config_files GUITestBench/config_files --test_start_idx 23 --test_end_idx 24
```

`23.json` 是当前项目已有的 broccoli 基准任务示例；正式验收可改为你选择的任务索引。起始索引包含，结束索引不包含，因此这里运行一个任务。`--llm aloha_act` 同样映射新适配器，`aloha_legacy` 才使用旧适配器。

基准任务涉及跳出目标应用时，需要结合原任务预期检查应用边界规则，出现 `blocked` 不能自动归为应用缺陷。该入口当前不会像单应用 CLI 那样先做模型图片烟测，因此先完成第五节的模型检查。

结果保存到 YAML 的 `exp_root/<任务目录>/`，原截图位于 `state_storage/`，原轨迹位于 `trace_storage.json`，新图／检测结果位于该任务目录的 `dual_agent/runs/...`。

`eval.py` 会捕获单任务异常并继续，所以终端结束也不是验收通过的证明。核对本轮任务产物和停止原因，不只看脚本是否退出。

## 9. 常见问题与检查位置

| 现象 | 首先检查 |
| --- | --- |
| 提示缺少 API 凭据 | 当前配置的 `api_keys_file`、本地文件对应 Key、profile 的 `api_key_env` 是否正确；用 `--check_config` 看是否齐全。旧 key 文件不会自动加载。 |
| 修改配置却没生效 | `--config`／`DUAL_AGENT_CONFIG` 是否指向别的文件；CLI 覆盖是否存在，BASE_URL 环境变量或认证文件地址是否覆盖了 YAML。 |
| 模型鉴权、模型名或参数错误 | profile 的地址、认证变量、模型标识和供应商参数；看模型检查输出或请求记录。 |
| 图片／JSON 检查失败 | 先停在模型检查阶段，确认服务支持真实图像和完整 JSON，不要直接跑设备探索。 |
| ADB 找不到设备或设备 offline | `adb devices`、模拟器是否启动完成、实际端口与 `--console_port` 是否一致。 |
| 应用准备／启动失败 | APK 路径、原应用注册、Activity、初始数据、设备权限和原环境日志。 |
| Chroma 下载／索引失败 | 嵌入缓存、网络、经验路径；保留已有 JSON，使用相同银行重建。 |
| 动作没有执行、请求反复发生 | UI 是否在决策后变化；程序会重新观察并放弃过期动作，不能盲目复用旧坐标。 |
| 没有已验证场景 | 检查目标的验证点、场景检测、预算、状态和待处理工作；完成动作不等于完成业务验证。 |
| 检测出 bug 但看不出异常 | 根据证据步骤人工重放／核对；错误提示或页面不变本身不能证明缺陷。 |
| 运行停止后没有结果文件 | 可能在创建探索会话前就失败，例如凭据或模型烟测失败；先看终端，不能读取旧结果冒充本轮结果。 |

## 10. 你的验收记录建议

每次保留运行目录，再填写下面的表。文件中“尚未完成”的记录不会因你启动一次程序自动更新。

| 项目 | 你的记录 |
| --- | --- |
| 模型配置、应用、任务、运行目录 | |
| 真实截图与模拟器是否对应 | |
| 动作是否执行一次、最终动作是否检测 | |
| 多步业务是否连续完成、新增数据是否跨目标保留 | |
| 已验证场景数／受阻与未完成目标 | |
| 缺陷报告数、人工确认数、误报／漏报 | |
| 人类经验是否影响目标、新经验是否入库并再使用 | |
| 完整步骤平均／P50／P95、模型错误与重试 | |
| 单应用／批量／预训练／基准入口结论 | |
| 尚未通过的项目与对应证据 | |

`result.json.step_latency` 给出完整已执行步骤的延迟，`request_statistics` 给出请求失败、重试和按用途耗时；场景检测／总结及启动前模型检查需结合各自产物单独查看。模型首个流事件时间不是完整步骤耗时。暂定平均 15 秒／P95 30 秒是需要真实测量的目标，不是当前已证明的结果。

完整验收需要真实模型与真实 Android 证据，自动化测试不能替代。你也可以先重跑已有测试：

```powershell
& $pythonExe -X utf8 -m unittest discover -s dual_agent_explore/tests -v
& $pythonExe -X utf8 -m pytest tests/test_apk_lifecycle.py tests/test_dataset_lifecycle.py tests/test_pretrain_experience.py -q
```

测试通过之后，仍按第五节实际运行模型、核对业务和缺陷证据，最后记录自己的验收结论。
