# B 侧实验协议与验收边界

本文件属于工程交付。尚无主实验测量，84 次主实验和 20 次受控恢复仍是原开发文档的计划。`native_smoke_b.py` 使用脚本提案，在真实设备上检查执行链路；它的三个提案适配器调用不是三次真实模型调用，不得计入模型实验。合成夹具也不得进入主结果。

固定目标运行选择 `-policy maestro_fixed`，使用 A 的 ActionProposal、GoalState、PageSnapshot 和 ExecutionRecord，并复用 A 分支已有的 snapshot_from_device、bind_event、observed_record、verified_event_ref。动作继续通过原 InputManager 与 EventLog。原探索 policy 的低增长触发、UTG 和覆盖代码未重写。新增 `DroidBotBridge.navigation` 从真实 current 查询 get_navigation_steps，区分已到达、不可达、旧起点和失败边；没有编造新的 UTG 边。

M 的 Planner、Data、Oracle 使用三个独立请求上下文；B1 一次请求同时产生当前步骤、数据和规则 ID；A1 遇可恢复失败停止；A2 的已确认变量仅保存在检查器隔离表，Agent 不见值或引用绑定，实际输入必须由模型重新提出，失败反馈不暴露隔离期望；A3 从同一预登记规则集确定生成，不调用 Oracle 模型。所有组使用同一个确定性执行器和检查器。固定目标脚本当前严格执行已登记步骤，不能据此研究开放式自由规划；动态探索继续由 A 的 AndroidRuntime 负责。

Oracle 的工作限定为从公开登记的白名单要求选择规则和请求观察，不能自由创造业务断言。必需规则不得遗漏，期望由确定性代码冻结。动作后的页面变化不作为新增业务规则。RuleChecker 结果为 PASS、FAIL 或 UNKNOWN；缺页、过期页、证据缺失或控件不唯一均不能 PASS。最后保存步骤必须验证保存后的业务标记，不能只验证输入回显。独立评价器通过独立传入的 private-spec 检查落盘页面和 EventLog，不调用模型、不回流 Agent。当前白名单不支持任意业务语义，需要在冻结前缩小目标范围。

预算由统一账本在调用或发送前计数，错误 JSON、模型失败和 Oracle 调用都计入。usage 缺失记为未知，费用和覆盖缺失为 null；不能用零补齐。Token 门禁只能依据已返回的真实 usage，无法预知服务端最后一次生成的 Token，可能单次超限；遇超限不会再发设备动作。无 usage 时无法严格证明 Token 总上限，正式批次应拒绝该服务或另行固定服务端 token 限额。本轮没有配置或调用真实模型。

`python experiments/maestro_b.py plan --goals goals/reviewed.json --out experiments/matrix.json` 生成计划；默认每组三次。六个目标、两个变量目标和两个模板目标的合成测试确实生成 84 行，属于矩阵算法验证，未创建虚构的真实目标集。`run` 按 run_id 执行一个运行；`batch` 用 environment JSON 按顺序执行，可用 `--group M` 筛选。批跑持有单设备租约，不并行操作设备、不自动补跑；已有输出拒绝覆盖。重跑要另登记 run_id、原运行 ID 和原因，不能删除失败目录。环境表只包含 APK 路径、device、snapshot 和 adb 路径，不放密钥。

每次正式运行前冻结真实 APK 哈希、双方审核的 Goal、初态快照、模型和参数、公开规则、私有规则、预算与代码。runner 拒绝未审核目标、APK/Goal 哈希变化、快照名称变化以及缺模型配置。运行前的 APK 安装和快照恢复可能改变前台与辅助服务，固定运行时还会验证实际初态 hash。B0 保留原工具行为，仅作描述性背景；目前没有把其内部调用完整接入新账本，成本保持 UNKNOWN，不能混入 B1/M 公平成本对照。

`evaluate --run ... --private-spec ...` 执行独立评价，`summarize --matrix ... --runs ... --out ...` 从全体计划行重算分组计数、应用计数、调用和 Token、环境/未运行分母、Oracle 可执行率、变量一致性和回放率。运行时 PASS 不替代独立 PASS；独立评价缺失的运行不能算成功。恢复率当前从真实 trace 的可恢复失败标记重算，正式自然失败和受控扰动需分开登记、分别汇总。目标级配对差值及置信区间应交 A 使用原始逐目标行分析，本实现不伪造统计显著性。

严格回放选择 `-policy maestro_replay -replay_output 原运行目录`，需预先恢复登记初态。它不使用旧 UtgReplayPolicy 的搜索匹配和跳步行为，不调用模型或重新规划。只接受原动作确实已观察、原 EventLog 哈希和前后状态匹配的步骤；新 EventLog 也必须匹配，未知事件、缺证据或状态偏离会终止。回放 PASS 只证明动作轨迹一致，业务成功另行评价。失败/UNKNOWN 用例同样导出；无法重放的失败也导出明确结果。

TimePlanner 的教程覆盖层在本轮真实采样中导致底部控件点击后页面未变化。这是负面接线证据，未计为业务成功，也未暗中人工消除。正式六目标集、两个变量目标、两个模板目标及干净快照仍需结合真实可达页面确定；不能把五份页面样本或一个 Saved 页面冒烟包装成完整目标集。完整主实验、动态覆盖实验、受控路径/输入扰动、双方交叉复现和业务独立真值审核均未完成。
