# 实际 MiniMax pilot 原始证据

summary.json 汇总所有 API 探测及五个实际设备运行，包含最初的预算耗尽和格式/字段失败。两次通过的运行采用不同 pilot 版本，禁止把它们作为已冻结的主实验或方法优劣结论。正式目标集、干净快照和人工交叉审核尚未完成。

每个运行目录保存原始 manifest、case、trace、EventLog、规则和独立评价；原目录使用观测初态，没有伪造快照。provider_calls.json 只保存服务调用 ID、停止原因、时长和实际 usage，不保存服务端 thinking/reasoning。API 密钥不在交付材料中。SHA256.json 记录原始证据字节哈希，Git 属性禁止转换这些文件的换行。

replay.json 对应 replay_evidence 中的三份新 EventLog。它重放的是第二轮 M 实际生成的三步用例，模型调用为零，轨迹验证通过；business_success=null 不改成业务成功。

完整说明见 documents/MINIMAX_B_REAL_TEST_REPORT.md。本轮最终自动回归为 1392 项通过、190 个 subtests 通过，没有失败或跳过；这与真实模型 pilot 的成功/失败记录是两类不同证据。
