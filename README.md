# Aloha GUI Exploration on GUITestBench

This repository extends **GUITestBench**, an Android GUI benchmark for finding functional and user-experience defects through multi-step interaction. The benchmark groups defects into Operation No Response (ONR), Unexpected Task Results (UTR), and Navigation Logic Error (NLE).

> **Credit:** The GUITestBench benchmark, dataset, and original paper are by Yifei Gao, Jiang Wu, Xiaoyi Chen, Yifan Yang, Zhe Cui, Tianyi Ma, Jiaming Zhang, and Jitao Sang. This repository builds on their work; the extensions below describe my contributions.

## My work

I develop the Aloha exploration and Android environment extensions in this repository. My work includes:

- **Android app lifecycle and environment handling:** added APK discovery and lifecycle support, app registration and boundary checks, and improvements to environment setup, reset, and state capture.
- **Automated GUI exploration:** developed the auto_explore_v1 exploration, replay, and trace collection workflow.
- **Dual-agent exploration:** developed the Explorer/Detector workflow and supporting input projection, task memory, experience reuse, and task review components.
- **Dataset and experience tooling:** added dataset execution and experience pretraining utilities, with tests covering APK lifecycle, app boundaries, dataset lifecycle, and experience preparation.
- **Documentation and integration:** updated the project guide and implementation notes so the extensions can be followed and adapted.

These are extensions to the existing GUITestBench project. The benchmark dataset, original evaluation method, and original paper remain credited to their authors.

## Aloha exploration code

The main areas for my extensions are:

- dual_agent_explore/ — Explorer/Detector agents, exploration policy, task memory, and task review.
- auto_explore_v1/ — exploration, replay, and trace handling.
- apk_lifecycle.py, run_dataset.py, pretrain_experience.py — APK, dataset, and experience workflows.
- GUITestBench/ — Android app registry and environment integration.
- docs/ — architecture and integration notes.

For the dual-agent workflow, start with the [dual-agent guide](dual_agent_explore/README.md) and [configuration guide](dual_agent_explore/CONFIGURATION.md). See the [refactor plan](docs/dual_agent_refactor_plan.md) and [auto-exploration overview](docs/auto_explore_framework.md) for implementation details.

## Original benchmark

GUITestBench discovers mobile GUI defects through multi-step Android app interaction. Its evaluation checks whether an agent reaches the defect state and performs the triggering action. The benchmark reports Recall and F1.

The original project introduction, dataset, and evaluation context are available in the [upstream GUITestBench repository](https://github.com/ADaM-BJTU/GUITestBench).

## Environment setup

1. Install the Android SDK and create an Android 13 (API 33) ARM64 emulator.
2. Configure the Android SDK, emulator, and ADB paths for your machine.
3. Follow the [APK source instructions](GUITestBench/apks_source/README.md) to obtain the apps needed for your run. APK files are not included in this repository.
4. Install project dependencies:

~~~bash
pip install -r requirements.txt
~~~

The original benchmark setup scripts and evaluation instructions are described in the upstream project. For Aloha extensions, use the guides linked above and the configuration examples in this repository. Keep API keys in local configuration files; do not commit real credentials.

## Related documentation

- [Auto-exploration framework](docs/auto_explore_framework.md)
- [Integration plan](docs/integration_plan.md)
- [Dual-agent refactor plan](docs/dual_agent_refactor_plan.md)
- [APK source and setup](GUITestBench/apks_source/README.md)

## Original paper authors

Yifei Gao, Jiang Wu, Xiaoyi Chen, Yifan Yang, Zhe Cui, Tianyi Ma, Jiaming Zhang, and Jitao Sang.

The original benchmark paper was accepted as a Findings Paper at ACL 2026. Please cite the original GUITestBench paper when using the benchmark or its dataset.
