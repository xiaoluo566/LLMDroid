# 固定目标集

真实目标必须来自实际 APK 和 DeviceState，不从应用名称推断控件和功能。当前尚未采集两款应用的六个目标，也没有把示例当成已审核 Goal。`tests/b_tests` 的数据全部是合成测试夹具，不进入主实验分母。

`tests/fixtures/maestro_b/native_pages` 是本轮实际采集的五份页面，由 provenance.json 区别于合成夹具。`pilot.wikipedia_saved.json` 是根据实际页面整理的一个导航 pilot，reviewed=false、快照待冻结，只能用来准备接口，runner 会拒绝其作为正式实验运行。它不代表六目标集或跨步骤变量任务。

每个目标需保存 `goal_id`、`description`、`package`、`apk_sha256`、`initial_state`、`observation_ref`、`reset: {"snapshot": "实际快照名称"}`、`reviewed`、`budget`、`steps`。每一步包含 `kind`、唯一 `resource_id` 或 `widget_id`、可选 `value` / `value_ref` / `confirm_variable`、以及 `rules`。规则字段见 `OracleRule`，仅允许 widget_exists、text_equals、value_equals_ref、state_equals。业务保存步骤必须检查保存结果，不能使用页面变化代替。

`variable_target` 标记跨步骤变量子集；`template_eligible` 标记冻结模板子集。A3 只在后者运行；A2 不会偷偷注入变量。私有独立评价规则由实验命令单独读取，禁止放入 Agent 请求。初始规模为六个目标，其中两个变量目标、两个模板目标，三次重复可生成 84 行计划；这些行仅是计划，不是测量结果。

审核后运行 `python experiments/maestro_b.py plan --goals goals/reviewed.json --out experiments/matrix.json`。审核需要双方对真实页面和预期证据确认，本轮不能代替组员完成人工交叉审核。
