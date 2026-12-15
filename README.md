# Aloha GUI Agent 面向 GUI 测试的迁移探索

本仓库基于 Android GUI 缺陷测试基准 GUITestBench，探索把 Aloha 的人类演示经验驱动范式迁移到 GUI 自动化测试。研究目标是让智能体复用人类演示中学到的软件操作技能和参考轨迹，辅助移动应用探索与缺陷触发。

当前仓库包含围绕 Android GUI 探索、双智能体协作和经验复用的扩展。人类演示视频解析、经验向量知识库、生成前 RAG 召回及 OSWorld 在线评测的完整框架介绍，见 [Aloha 主项目](https://github.com/lzy-young/aloha)；本仓库侧重该范式向 GUI 测试场景的初步迁移。

> **基准归属说明：** GUITestBench 的基准任务、数据集和原始评测方法属于 [ADaM-BJTU/GUITestBench](https://github.com/ADaM-BJTU/GUITestBench) 原作者及贡献者。本仓库在其基础上扩展 Aloha GUI 探索与测试集成，以下列出的是我的实现工作。

## 我的工作

- 阅读 GUI Agent、人类演示学习与 GUI 自动化测试相关研究，搭建多智能体协作框架，并尝试把演示经验复用范式迁移到 GUI 测试。
- 实现 Explorer/Detector 双智能体探索流程及配套任务记忆、经验复用、输入投影和任务复核组件。
- 开发自动探索、回放与轨迹收集流程，支持在 Android 应用中开展多步 GUI 探索。
- 完善 Android APK 生命周期与测试环境处理，包括 APK 发现、应用注册、应用边界检查、环境重置和状态采集。
- 整理数据集执行、经验预处理工具与项目文档，便于运行和继续扩展。

## 代码导航

- dual_agent_explore/：Explorer/Detector 双智能体、探索策略、任务记忆与复核。
- auto_explore_v1/：自动探索、回放及轨迹处理。
- apk_lifecycle.py：APK 发现、应用生命周期与应用边界处理。
- run_dataset.py、pretrain_experience.py：数据集执行和经验准备工具。
- GUITestBench/：Android 应用注册与测试环境集成。
- docs/：架构、集成与运行说明。

双智能体工作流详见[双智能体指南](dual_agent_explore/README.md)和[配置指南](dual_agent_explore/CONFIGURATION.md)；架构说明见[双智能体重构计划](docs/dual_agent_refactor_plan.md)与[自动探索框架](docs/auto_explore_framework.md)。

## GUITestBench 基准简介

GUITestBench 通过 Android 应用中的多步交互发现功能与体验缺陷，主要包含三类问题：

- **操作无响应（ONR）**：触发操作没有产生预期响应。
- **任务结果异常（UTR）**：操作完成后得到意外结果。
- **导航逻辑错误（NLE）**：应用页面或流程导航不符合预期。

原始基准通过检查智能体是否到达缺陷状态并执行触发操作来评估缺陷发现能力，相关数据集、评测方法与论文信息请以[上游项目](https://github.com/ADaM-BJTU/GUITestBench)为准。本仓库当前的重点是 Aloha 探索与经验复用在 GUI 测试中的迁移，不在此声称新的基准成绩。

## 环境配置

1. 安装 Android SDK，并创建 Android 13（API 33）ARM64 模拟器。
2. 根据本机情况配置 Android SDK、模拟器和 ADB 路径。
3. 按照 [APK 获取说明](GUITestBench/apks_source/README.md)准备测试应用。本仓库不包含 APK 文件。
4. 安装项目依赖：

~~~bash
pip install -r requirements.txt
~~~

GUITestBench 原始环境配置和基准运行方式请参考上游项目。Aloha 扩展的配置请结合本仓库的文档和配置示例。真实 API Key 等凭据仅保存在本地，不要提交到仓库。

## 致谢

感谢 GUITestBench 原作者 Yifei Gao、Jiang Wu、Xiaoyi Chen、Yifan Yang、Zhe Cui、Tianyi Ma、Jiaming Zhang 和 Jitao Sang。使用其基准或数据集时，请引用原始论文并遵循上游项目的说明。
