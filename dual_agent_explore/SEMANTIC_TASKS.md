# 自主任务语义审核与局部反思

实现日期：2026-10-19。保留 Explorer／Detector，不使用人工固定测试清单。

## 配置

```yaml
task_memory:
  mode: semantic
  prompt_max_chars: 18000
  facts_max_chars: 8000
  detail_max_chars: 10000
  detail_max_records: 3
  review_max_chars: 24000
  local_reflection: true
```

新 YAML 默认启用 semantic；旧配置未写 mode 时仍为 exact。设置 exact 回退原身份查重；local_reflection=false 关闭新反思字段，不关闭原经验总结。

## 任务边界与审核

队列为空时 Explorer 生成最多三个候选，程序先做只读身份检查，再发一次批量 task_review，最后入队。普通步骤不新增审核，固定基准任务跳过自主候选审核。格式／网络重试全部计入原预算。首候选被拒后丢弃其动作，其他通过候选留在队列；不会转绑旧动作。

候选要求 test_intent={feature,hypothesis,kind,novelty_basis,related_task_ids}，位于每个 new_targets 项内。
kind 为 entry/business/negative/boundary/persistence/consistency。related_task_ids 仅引用本次提供的 records 中的真实执行 ID。
entity、operation 是较新产物可能携带的附加信息，恢复策略不再要求这些字段，也不依靠它们约束下一项任务。
没有 CRUD 覆盖债务、最近六任务操作配额或删除到期规则。生成时优先考虑独立能力和主要业务流程；
修改、删除实验数据允许通过正常 UI 进行，须记录对象和基线、处理依赖并验证结果。

语义审核仍比较业务意图、完整条件及验证点，返回 duplicate/covered_subset/new_feature/new_condition/new_check/retry/uncertain。
程序继续控制身份、状态和重试次数；原始条件与验证文本保留，归并定义及原提议身份另外留档。

审核失败、必要内容过大或预算到期时保存待处理候选，不执行未经审核的动作。模型不直接操作设备，也不通过审核生成 pass/bug 结论。

## 召回与生命周期

任务账本是事实来源。Chroma 索引只收录已登记任务；拒绝候选只留审核日志。索引包含目标、条件、验证点、功能和假设，不按页面过滤。

每候选召回相关八项，再合并精确命中、显式引用、同 `business_key` 任务及最近五项。按测试 ID 去重，优先保留精确／显式引用，再相关性和近期记录。24,000 字符预算内保留完整记录，超限整条省略并计数；必要条目无法容纳则停止，不截断关键条件。相似度只排序，不代表重复概率或拒绝阈值。

生成阶段的任务记忆使用结构化 `facts` 保存测试 ID、业务键、全部条件／验证点键、状态和尝试次数。
即使完整记录被详情预算省略，模型仍能看到该测试已经登记，不能把“当前切片没有”解释成“从未测试”。
`facts_omitted` 表示仍未展示的测试身份数，省略项只能视为未知，不能视为未测。

复用缓存的本地 ONNX MiniLM 后端，不下载新模型。长文本按后端 token 上限分块，按测试 ID 聚合结果。嵌入／索引不可用时退化为完整文本词法排名，并记录原因。状态从账本实时读取。

独立内存集合按运行 ID 隔离。本轮不淘汰任务；正常／异常收尾删除集合，进程崩溃不留下持久任务索引。清理失败只记录，不破坏结果或其他集合。历史账本与证据仍在磁盘积累，本功能不自动删除它们，也不治理原跨运行经验库。

语义检索只比较部分历史，不保证全库语义唯一。中英文表达、相似条件与召回遗漏仍须实测。

## 反思与产物

成功场景复用已有总结调用，新增 open_questions/suggested_tests/avoid_repeats，均为未验证建议，不自动入队。verified_facts 由程序从有效场景检查及证据步骤生成，模型不能用反思文字增加覆盖。失败场景从已有检测和结束原因提取事实，不另发总结请求。

新图产物 version 4，不迁移旧运行。task_reviews.json/task_review.log 保存候选、召回来源、审核及入队结果；请求视图、实际输入和服务端 usage 同时保留。result.json 增加审核统计和 task_index_cleanup。相关反思在生成阶段按原任务记忆预算提供。bugs.json 将同一目标、同一类型且有重叠证据或高文本相似度的单步/场景记录合并为一个事件；`bug_count` 为合并后事件数，另保留 `raw_bug_count` 供审计。

## 验证

```powershell
$pythonExe = 'D:/anaconda3/envs/android/python.exe'
& $pythonExe -X utf8 -m unittest discover -s dual_agent_explore/tests -v
# 默认仅本地召回；--online 才调用模型审核，都不操作设备。
& $pythonExe -X utf8 -m dual_agent_explore.validation.semantic_tasks
& $pythonExe -X utf8 -m dual_agent_explore.validation.semantic_tasks --online
# 只准备九份配置和独立经验副本，不连接设备或模型。
& $pythonExe -X utf8 -m dual_agent_explore.validation.semantic_comparison
# 执行设备实验需显式 --run，并提供通过的真实模型回放报告。
& $pythonExe -X utf8 -m dual_agent_explore.validation.semantic_comparison --run --gate-report '<通过的回放目录>/result.json'
```

三组各三轮交错执行，每轮 30 分钟／200 动作／600 请求。同一经验 JSON 快照复制到独立目录重建索引；每轮前恢复并核验原始 Broccoli 设置。数据库由原环境清空业务行并注入同样预置数据，不在场景之间重置。

报告保留 usage 缺失数、请求耗时、未完成率和任务清单；费用区间注明价格日期，不是账单。重复率、不同条件／验证点覆盖及确认缺陷须人工复核，未复核为 null；`bug_count` 和 `raw_bug_count` 都不作为唯一确认缺陷数。

2026-10-19：8 例真实模型回放通过（1 例实际历史、7 例合成边界，每例另有 12 项干扰历史）。8 次请求、19,196 输入／3,362 输出 token，模型请求累计 22.55 秒，不含本地索引时间，无设备动作。仅为小样本诊断，不代表总体准确率或长时收益。

九轮设备实验的执行授权被拒绝，未启动；已准备隔离配置，在线收益和人工验收尚未完成。
