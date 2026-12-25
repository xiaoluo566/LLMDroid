# 组员 B 工程交接与实测边界

后续更新：用户已授权使用之前的 MiniMax API，已完成真实模型加真实设备的三步 pilot 和严格回放。详见 `MINIMAX_B_REAL_TEST_REPORT.md`；下文“模型调用为零、未配置模型”的描述是首次工程交付时的历史状态，不代表更新后的测试状态。正式主实验仍未完成。

本轮从合作仓库 `A-clc` 的 `59bd19676d48898dd0e624a36d17bb8c09390aef` 建立本地 `feat/maestro-bridge-oracle-b`。原 `D:\something\codex\LLMDroid\源代码` 和 `.git` 在检查时为空目录，不能作为有效工作树，因此将合作仓库检出到 `D:\something\codex\项目实践2\LLMDroid`。旧复现归档已核查，模拟器中的九款原应用仍在；真实检查使用现有模拟器和其中已安装的 APK，没有重新下载实验应用。A 的 schemas、session、graph、Planner、Data 和动态探索逻辑未重写。

B 新增 bridge.py、oracle_agent.py、oracle_feedback.py、case_export.py、experiment.py、fixed_runtime.py、strict_replay_policy.py。bridge 复用真实 DeviceState 和原 UTG；固定目标入口使用 A 的版本化动作与状态对象。InputManager 仅增加 maestro_fixed 和 maestro_replay 两个显式入口，原模式仍保留。所有设备动作由原 InputManager/EventLog 发送，过期绑定在 preflight 拒绝；执行不明停止，不自动重发保存或提交。Oracle 使用独立模型接口，从预登记白名单要求中产生提案，冻结后程序求值，缺证据为 UNKNOWN；没有以页面变化充当业务成功。

证据导出包含 manifest、goal、trace、oracle_proposals、case、metrics、最终页面与 EventLog 引用。严格回放检查原事件哈希、初态、步骤顺序、实际回调、前后状态、控件身份与边界，不调用模型、跳步、重规划或自动重试。原 UtgReplayPolicy 的宽松检索回放没有被伪装为严格模式。独立评价使用单独传入的私有规则文件，运行时 PASS 和独立评价分开。规则失败最多标记 BUG_CANDIDATE，不自动确认为产品缺陷。

本轮实测摘要见同目录 `MAESTRO_B_VALIDATION.json`，原始 pytest 日志和 coverage JSON 在 `.local-b/test-final.log`、`.local-b/coverage-final.json`。五份实际页面放在 `tests/fixtures/maestro_b/native_pages`，provenance.json 记录来源、哈希和“未人工交叉审核”。测试中的其他 fixture、ScriptedBackend 和合成 84 行矩阵只验证软件行为，不是研究结果。

真实设备使用 `LLMDroid_API33` / `emulator-5554`，在只读镜像且不保存退出快照的实例中完成检查。Wikipedia 的固定运行时冒烟实际发送一个动作，保存 EventLog，并由独立脚本检查 Saved 页面的选中标签。此冒烟明确使用脚本提案适配器，实际模型调用为零。真实严格回放也仅重放这一个动作，轨迹成功不代表多步骤业务成功或多 Agent 优于 Single-Agent。完整原始材料在 `.local-b/native-fixed-smoke` 和 `.local-b/native-replay-final`，便于本机检查；可分享的小型证据摘要在 `experiments/validation_b`。

真实失败也保留在 `.local-b/capture-timeplanner-2`、`capture-timeplanner-3`、`capture-timeplanner-4`、`capture-timeplanner-tabs` 和 `capture-wikipedia-2` 等目录。分别涉及当前页面已变化、采样工具空 policy（已修复）、离开目标 App 后旧控件拒绝，以及教程覆盖层下控件点击未生效。TimePlanner 的后三个底部导航尝试页面 hash 均未变化，不能当成完成三个目标，更不能当成覆盖增长。正式目标集冻结前应处理教程初态或依协议替换可观察应用。

实验 CLI 在 `experiments/maestro_b.py`，提供 plan、preflight、run、batch、evaluate、summarize。完整限制、比较组行为、指标分母和负面证据见 `experiments/PROTOCOL_B.md`。M/B1/A1/A2/A3 已有工程入口和行为测试，B0 保留原模式作描述性背景。固定目标入口目前执行预登记步骤，开放规划和动态探索仍由 A 的实现承担。B0 内部成本账本未完整统一，因此不能宣称全部组别成本已经公平可比；缺失费用、Token 或覆盖数据保持未知。目标级配对统计和显著性结论尚无实测材料，不提供虚构结果。

正式六目标集、干净快照、两项变量目标、两项模板目标、主实验、受控恢复、动态覆盖实验和双方交叉复现仍未完成。`goals/pilot.wikipedia_saved.json` 只提供一个基于真实页面的导航 pilot，reviewed=false、快照待冻结，runner 会拒绝直接用于正式运行。按照用户本轮指示，不配置模型、不使用继承的密钥、不发真实模型请求。后续需在真实目标和规则审核、模型与预算冻结后再执行主实验，不能直接将当前单动作冒烟扩写为研究结果。

Python 独立环境位于 `.venv-b`，不修改系统 Python。依赖已安装并锁定在 `experiments/requirements-b.lock.txt`；使用 Python 3.12，androguard 4.1.3 对应原代码的 `androguard.core.apk` 导入，OpenAI 1.109.1 / httpx 0.28.1 对应原仓库的本地 MockTransport 测试。目前不需要额外下载 Android Studio、SDK 或测试 APK。队友在另一台机器可按以下命令建立环境并验证；测试不需要 API 密钥。

```powershell
python -m venv .venv-b
.\.venv-b\Scripts\python.exe -m pip install -r experiments/requirements-b.lock.txt
.\.venv-b\Scripts\python.exe -m pip check
.\.venv-b\Scripts\python.exe -m pytest tests/b_tests tests/maestro_tests -q --cov=maestro --cov=droidbot.maestro
```

真实模型配置将来通过 OPENAI_API_KEY、可选 OPENAI_BASE_URL 和 MAESTRO_MODEL 环境变量提供，不写入 Git。原仓库已跟踪的 Droidbot config.json 中存在符合密钥格式的值，本轮未使用或显示，已清空工作副本中的 ApiKey。历史提交中的值仍在；持有者需要确认有效性并撤销或轮换。本轮没有替用户轮换凭据，也没有改写合作仓库历史。

本轮验证由 Codex 自动执行，不代表组员 A 或用户已完成人工审核。仓库原本未配置作者身份，因此自动开发提交用命令级 Codex / codex@local.invalid 署名，不代填用户身份，不改全局 Git 配置。本地分支保留供交叉审查；没有推送到远端、创建远端 PR 或合并 main。正式合并前仍按原开发文档进行另一人的接口及失败路径审查。
