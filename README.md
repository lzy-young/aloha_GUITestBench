# GUITestBench: Enabling GUI Agents for Exploratory Defect Discovery

<div align="center">
Yifei Gao<sup>1</sup>, Jiang Wu<sup>2</sup>, Xiaoyi Chen<sup>1</sup>, Yifan Yang<sup>1</sup>, Zhe Cui<sup>2</sup>, Tianyi Ma<sup>2</sup>, Jiaming Zhang<sup>3</sup>, Jitao Sang<sup>1*</sup>
</div>
<div align="center">
<sup>1</sup>Beijing Jiaotong University&emsp;<sup>2</sup>Hithink RoyalFlush Inc.&emsp;<sup>3</sup>Nanyang Technological University
</div>
<div align="center">
* Corresponding Author
</div>

<img src="./assets/case1.jpg" alt="overview" style="zoom:20%; margin: 0 auto; display: block;" />

GUITestBench enables agents interacting with mobile apps to discover defects through multi-step operations in Android emulators. GUI defects are collected from public issues on GitHub, including UI functional defects and user experience (UX) defects, and further categorized into three defective modes: **Operation No Response** (ONR), **Unexpected Task Results** (UTR) and **Navigation Logic Error** (NLE).

## 当前双 Agent 探索版本（2026-10-10）

新版本位于 `dual_agent_explore/`，使用 Explorer 与 Detector 两个 Agent，复用本项目安卓环境，保留经验召回、场景总结和缺陷检测。日常修改 `config/config.yaml` 与本地 `config/api_keys.json`，支持内置模型预设和第三方中转。

- [快速启动](dual_agent_explore/README.md)
- [配置和模型切换](dual_agent_explore/CONFIGURATION.md)
- [第三方 API 中转](dual_agent_explore/RELAY_API_GUIDE.md)
- [每个文件的职责、启动命令与人工验收](dual_agent_explore/FILES_AND_ACCEPTANCE_GUIDE.md)
- [重构计划](docs/dual_agent_refactor_plan.md)与[分阶段验证记录](dual_agent_explore/VALIDATION.md)

简化后版本最近一次本地验证为 51 项测试通过；该版本的安卓在线复验及完整远程模型验收尚未完成。以下内容保留原基准项目的介绍和运行说明，新探索版本的操作以以上文档为准。

## News
* [26/04/10] 📢 We release the GUITestBench dataset (including configs and APKs).
* [26/04/08] 🎉 Our paper has been accepted as a Findings Paper of ACL 2026.
* [26/12/2025] 📢 We release the code of GUITestBench.

## 📊 Dataset Statistics

<img src="./assets/image-chart.png" alt="image-chart" style="zoom:20%; margin: 0 auto; display: block;" />

## ⚖️ Evaluation Methods

* **Rule-based Evaluation**: We verify two conditions: (1) State matching: whether the agent successfully navigates to the screen where the defect resides; (2) Action matching: whether the agent executes the exact defect-triggering action.
* **Judge Model Evaluation**: We provide the LLM judge with detailed defect specifications, including preconditions, expected results, and screenshots before and after the triggering action. Given the agent's execution trajectory, the judge determines whether the defect has been successfully triggered.

## Evaluation Metrics
We quantify the agent's performance using **Recall** and **F1 Score**


## 💻 Usage & Quick Start
Follow these steps to set up the environment and run the evaluation pipeline on GUITestBench.

### 0. Install Dependencies
* Step1: Install the required defective APKs in `GUITestBench/GUITestBench/apks_source`, please refer [README](GUITestBench/GUITestBench/apks_source/README.md) for details.


### 1. Download Android Emulator

* Step1: click `More Actions`
* Step2: click `Virtual Device Manager`
* Step3: click `+`
* Step4: select the device (must be Pixel 6) and click `Next`
* Step5: rename with `AndroidEnv`
* Step6: select API with `API 33 "Tiramisu"; Android 13.0`
* Step7: select `System Image` with `Google APIs ARM 64 v8a System Image`
* Step8: click `Finish`

### 2. Setup Android Emulator

* Step1: Get your adb & emulator path
* Step2: Set the path in `configs/android_env.yaml`, `scripts/setup.sh` and `scripts/close.sh`
* Step3: Initialize the Android environment and start the emulator with specified ports:
```bash
bash ./scripts/setup.sh GUITestBench 5556 8558
```

### 3. Run Evaluation on GUITestBench
```bash
# Run evaluation for all 143 tasks
python eval.py --llm=uitars --test_start_idx=0 --test_end_idx=143
```

## ✍️ TODO
* Adding more GUI Agents evaluation on GUITestBench.
* Adding evaluation parts.
