# 真实设备工程验证材料

这些文件来自本轮实际运行，不是主实验结果。`native_fixed` 的一个 Wikipedia Saved 导航动作使用 ScriptedBackend 提案，实际模型调用为零；其中 metrics 的 model_calls=3 是统一接口的三次脚本适配器调用，应以 smoke_result 的 actual_model_calls=0 解释，不得计作三 Agent 模型效果。独立 UI 检查使用另一条预登记的选中标签规则，未有人类交叉审核。

`native_replay` 是随后在真实模拟器恢复 Search 页面后的严格单动作回放，原事件哈希、步骤和新 EventLog 匹配。回放结果的 business_success=null 保留，不替换成业务成功。完整设备输出和失败采样留在本机 `.local-b`；这里只分享小型 EventLog、归一化页面、case、trace 和结果索引。没有测试 APK、模型密钥或付费实验数据。
