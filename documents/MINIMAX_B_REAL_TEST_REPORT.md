# MiniMax 真实 API 与设备测试记录

本轮按用户要求使用之前 CC Switch 中保存的 MiniMax 凭据进行实际测试。凭据仅在进程内读取，没有写入代码、环境配置文件、报告或 Git，也没有切换 CC Switch 当前供应商。原配置模型为 MiniMax-M2.7，实际服务返回 HTTP 404 / 2069，明确表示该模型已经下线；原配置的 OpenAI 兼容尝试也返回 404。随后使用同一凭据、同一国内 MiniMax 服务的 Anthropic-compatible 接口，明确指定 MiniMax-M3.1-Flash，小请求验证成功，返回 110 个输入 Token、25 个输出 Token。模型变更已写入每次运行的 manifest，没有把新旧模型混合成同一正式实验。

测试使用现有 LLMDroid_API33 只读模拟器、已安装 Wikipedia 的实际 APK，以及原 InputManager/EventLog。目标为从 Search 页出发，依次进入 Saved、返回 Search、再进入 Saved，每步检查实际选中标签。启动 App、处理首次引导及进入 Search 属于显式 bootstrap，单独保存原生事件，未伪装成 Goal 内动作。初态是本轮实际观察的页面，没有宣称已冻结实验快照；所有运行均标记为工程 pilot，未进入主实验。

第一轮三角色模式实际调用 5 次模型、累计 25,556 Token，仅执行 1 个动作后按预算停止，终态 BUDGET_EXHAUSTED，独立评价 UNKNOWN。由于 usage 在响应后才返回，最后一次调用使累计值超过 24,000；该门禁不是服务端硬 Token 限额。第一轮 B1 调用 1 次、使用 6,982 Token，未获得符合要求的最终 JSON，记录 AGENT_FAILURE，没有发送设备动作。两次失败均完整保留。

检查后发现模型请求携带大量执行器专用字段，于是对各组统一精简模型可见控件表示，保留控件 ID、类型、文本、资源 ID、可执行动作和实际选中状态；几何边界仍保留在执行器，过期控件保护没有移除。同时显式将 MiniMax effort 固定为 low，各组仍使用相同的 300 秒、40 个动作、12 次模型调用、24,000 Token 预算，没有只给 M 提高预算。协议和 effort 的使用参照 [MiniMax 官方调用说明](https://platform.minimax.io/docs/guides/text-generation)。

第二轮 M 模式实际完成三个动作，调用 Planner/Data/Oracle 各三次，共 9 次模型调用，使用 20,196 Token，约 37.25 秒，运行时和独立评价均为 PASS。第二轮 B1 返回语法正确的 JSON，但把 requirement_id 填入 rule_ids；规则门禁正确拒绝，记录 AGENT_FAILURE，调用 1 次、使用 2,471 Token、设备动作 0 次。没有为了通过测试而放宽校验。

随后只明确 B1 提示中的字段说明，要求从 step.rules[*].rule_id 原样复制，不能复制 requirement_id。第三轮 B1 完成三个动作，调用 3 次、使用 7,663 Token，约 22.36 秒，运行时和独立评价均为 PASS。它与第二轮 M 属于不同 pilot 版本，不能把这些单次数据解释为严格公平比较、成功率或统计结论。

独立评价还重新核对完整原生事件序列，而非只看最后一个 Saved 标签：三步数量、发送状态、事件类型、实际资源 ID、前后状态与 EventLog SHA-256 必须一致。三个失败运行均保持 UNKNOWN，两个完整运行通过。随后对真实模型生成并执行成功的 M 用例做严格回放，三个动作按顺序重放通过，回放没有调用模型、跳步或重规划。回放输出仍保留 business_success=null，避免把轨迹一致性扩大成业务结论。

实际原始运行位于 `.local-b/minimax/device-pilot-01`、`device-pilot-02`、`device-pilot-03-b1` 和 `replay-model-generated`。小型可分享的 manifest、case、trace、原生 EventLog、规则、私有评价要求、服务返回的调用 ID/usage 和汇总保存在 `experiments/minimax_validation`。服务端 thinking/reasoning 内容未记录或输出。完整请求日志不包含凭据；费用与覆盖证据不足，保持未知，不填零或估算成测量值。

本轮合计实际发出 22 个 API 请求，已返回 usage 的请求累计 63,003 Token；两个 404 探测未返回 usage，因此不宣称完整账单用量已知。最终自动回归为 1392 项通过、190 个 subtests 通过，无失败或跳过，原始测试日志在 `.local-b/minimax/tests-final.log`。自动回归通过不能覆盖或抹去真实 pilot 中的失败。

本轮补充 MiniMax 原生协议适配器、只读凭据加载、常规实验入口的 `--provider minimax`、共享精简页面表示、B1 字段说明，以及独立序列检查。正式 run/batch 仍要求真实 Goal 审核、APK/Goal 哈希和初态快照冻结；当前尚未完成这些门禁，不能直接把 pilot 当成正式目标集。B0 的原始模型客户端尚未适配 MiniMax，入口会明确拒绝该组合，不会静默换成别的基线。

后续可先复现本轮工程 pilot，不需要在命令行或文件中粘贴密钥。以下命令会从当前用户 CC Switch 的 MiniMax 项只读加载凭据，真实调用会消耗该账户额度；输出目录必须是新的，失败目录不得覆盖。

```powershell
$env:PATH = 'D:\app\android-sdk\platform-tools;' + $env:PATH
.\.venv-b\Scripts\python.exe experiments/minimax_probe_b.py --anthropic --model MiniMax-M3.1-Flash --out .local-b/minimax/new-probe.json
.\.venv-b\Scripts\python.exe experiments/minimax_device_b.py --apk .local-b/apps/wikipedia.apk --out .local-b/minimax/new-pilot --model MiniMax-M3.1-Flash --groups M B1
```

仍未完成的是正式六目标集与干净快照、跨步骤变量和输入/路径恢复的真实模型验证、完整消融矩阵、动态覆盖率实验，以及双方人工交叉验收。本轮仅证明 MiniMax 真实调用、三步导航执行、证据判定和三步严格回放链路可运行，没有证明多 Agent 优于 Single-Agent，也没有将 B 标记为全部完成。
