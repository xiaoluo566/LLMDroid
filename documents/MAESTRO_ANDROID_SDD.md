# MAESTRO Android 动态探索接入设计

## 到达校验与候选去重

- 原引导的页面簇排行可多次引用同一个簇，原版按 `State{id}` 构造字典时只保留一项。MAESTRO 按该字典的顺序解析原候选，避免再次展开同一簇。绑定之后仍可能出现同功能、同操作控件的候选。对同一状态中同一控件的同名功能，以及跨状态但同名、同控件的明确导航功能，保留一个代表。其余跨状态业务功能及不同目标控件保留。Trace 分别记录原始、绑定、去重和实际送选数量，以及去重与暂缓原因。
- 原 UTG 导航保留重启和页面相似度用于回放路径。MAESTRO 在实时页面确认原功能控件仍可执行计划动作、第一步可定位且动作类型受支持后，才把本次导航记为已到达。第一步为 Enter 时也要求输入框已聚焦。准确的 UTG 页面编号同样需要校验。当前位置不符合条件时最多尝试三条原 UTG 路径，无法到达则记录 `BLOCKED` 和具体原因。此时不发送 Goal 动作、不调用 Oracle、不把原功能记为已尝试。只有原锚点缺失、变化或不支持计划动作时，才在本次运行暂缓该历史候选，直到原锚点重新可用。仅旧计划第一步失效时，下一次允许重新规划。
- `State1` 有欢迎页确认按钮，实际重启后的 `State11` 没有。两个诊断批次均因原 UTG 接受了终点 START 而误报已到达，随后建 Goal 规则时拒绝缺失控件。离线验收重放该形态，先复现误报，再验证候选后置去重、备选路径、真实到达及目标准备期间控件变化时的拒绝。

## 原生动作与候选池对齐

- 同一份已排序的 StateCluster 输入下，两种模式复用原 Guidance 的候选列表构造规则。先读取排名前十个簇内的未尝试功能，每簇最多五项。原列表为空时才回看已尝试的功能，不能因为 MAESTRO 绑定失败另换候选来源。保留原簇、功能名称、顺序和目标页面。
- 原候选与可执行 Goal 分开计数。功能锚点能绑定到唯一、可见且安全的原生控件时才交给 Planner。无目标页面、页面不属于 App、无法定位原控件或没有受支持的动作时，记录候选来源和排除原因。已经满足的导航目标仍单独跳过。
- 原版逐步 Guidance 的点击、长按、四个滑动方向及文本输入全部映射到 DroidBot 已有事件，另保留 MAESTRO 的聚焦输入框 Enter。动作能力来自原生页面事件。提交动作时用新快照重查控件、状态版本、坐标和动作能力。滑动方向按手指移动方向定义。原 DroidBot 小写滑动方向必须产生实际位移，两个模式使用同一执行器。
- Planner 选择原候选并生成步骤，Data 根据真实控件能力准备事件。长按和滑动沿用动作证据及目标级 Oracle，发送成功本身不作为 Goal 成功依据。
- 验收先复现现有候选遗漏，再核对同一候选池的名称和顺序、各动作的事件类型和实际滑动方向、发送前的失效拦截，以及 Planner 到动作与 Oracle 的闭环。使用存档 TimePlanner 页面单独核对真实候选，区分原始候选数、已绑定数和最终送给 Planner 的数量。

验收结果：原生 StateCluster 回归核对了十个簇、每簇五项及原排序。TimePlanner 第 2 轮存档专项从原日志与页面提取两条滑动功能，并使用已记录的 Control 按钮事件构造同一份三候选输入。原版列出三项，旧 MAESTRO 绑定一项，新版三项全部绑定且顺序一致。存档滑动容器的坐标为离线夹具，实验不代表真机滑动或完整候选轨迹。280 项 MAESTRO 回归通过，语句覆盖率 93%。

滑动规则同时检查画面语义变化和容器内控件的可信位移。控件文字、数量和原页面哈希都相同的情况下，目标容器保持稳定、可识别控件沿对应方向移动才产生位置证据。目标 Oracle 结合具体 Goal 判断该位移是否足以证明任务结果。

原生小写滑动修复影响两种模式共同使用的执行器。已有的历史覆盖率结果使用旧执行器，后续比较需要让两个实验组运行在同一修复版本。

## 正式低增长引导的候选交接修复

TimePlanner 正式实验第 2 轮完成一小时。该轮原 GUI 概览和后续重分析都产生了 Function List，但五次低增长触发给 MAESTRO 的候选数均为 0，Planner 和 Oracle 均未收到请求。第 1 轮的两次触发同样为空。旧 trace 只记最终数量，不能逐项重建各轮的筛除原因。

复用无障碍事件的 `view_list` 建立多个 `DeviceState` 时，每个状态必须拥有独立的控件字典。原 `Widget` 构造会向控件字典写回对象引用。状态共享字典会让新状态覆盖旧状态的对象引用，`StateCluster` 仍保存旧状态的控件映射，而 MAESTRO 对象身份校验读到新状态对象并丢弃候选。修复位置在 `DeviceState` 的无障碍视图接入，保留原 Function List 排序、控件身份校验和实际点击前校验。验收使用真实类和复用快照的离线回归，候选仍须绑定到原状态的具体控件。正式实验已按要求停止。

修复前，使用第 2 轮保存的 Control 控件和实际页面截图离线重放，候选在首次采集时有 1 个，复用无障碍缓存重新采集两次后变为 0。修复后两次读取的结果均为 1。低增长 trace 同时记录原功能已绑定的候选数和去掉已满足导航目标后的候选数。没有候选时单独记录原因，区分未能绑定控件与候选已经满足，并跳过模型请求。

## 模型目标级 Oracle（本轮）

继续传递现有 `GoalState`，不建立第二份目标状态。Oracle 使用其中不可替换的目标描述、校验后的来源、计划、确认变量和动作历史，并接收运行时绑定的实际动作、动作前后 UI 树和原 EventLog 证据。页面和日志属于观察输入，模型没有设备执行权限。

已能精确验证的目标仍可走原规则；没有专用规则的目标以及普通打开类缺少匹配标题时，步骤通过后由目标级模型直接提出 `PASS`、`FAIL` 或 `UNKNOWN`，不必为功能名称新写谓词。模型给出理由和观察事实编号。对于首次出现的菜单等目标，可从真实新增控件判断效果。页面哈希变化、无关变化、动作发送成功和既有状态都不能单独支持 PASS。已有导航选中、教程遮罩和过滤回读合同不能被模型绕过。

模型只收到有界 UI 树事实：带编号的前后控件、变化（新增、属性变化或消失）、最近已核对的动作和确认变量。程序拒绝陌生证据编号、缺少动作后证据、仅引用旧/未变化证据的 PASS、过期响应和跨 Goal 观察，最后用现有 GoalAssessment 提交结果。引用检查约束证据真实性；模型对目标语义仍可能误判，正式实验须用独立标准评价。文本模型只接受 UI 树；截图路径不当作图像，原本的教程图像证据仍由本地检查产生。

证据不足时模型可用 `UNKNOWN` 申请一次只读重采；一次重采不发送动作，沿用该 Goal 和真实动作，只更新观察版本，再调用一次模型。所有模型请求扣同一个 GoalState 的调用预算。无合适证据、请求超时、非法响应或预算不足保留 UNKNOWN。回归应覆盖无专用规则的菜单目标、证据伪造、旧页面、跨目标、FAIL、UNKNOWN、只读重采边界、已知规则防绕过以及缺少原始事件的情况。

最终回归 251 项通过，MAESTRO 语句覆盖率 92%，目标级 Oracle 为 99%。真实设备沿用 TimePlanner、MuMu1 和原模型，保留应用数据，专项只把原探索中绑定到浮动按钮的真实候选交给 Planner。首轮 20261116T080643Z 遇到启动推广弹窗，候选为空，未进入 Goal。复验 20261116T081026Z 选择原始 `expand floating action menu to add a plan or task`，未匹配专用规则，发送一次真实点击，目标级模型一次调用返回 PASS。独立复核前后页面确认 `fab_act_sch`、`fab_act_log` 和菜单遮罩等确在点击后新增，结论只覆盖菜单展开。该结果为候选范围受控的专项，不与先前自由候选批次合并。

## 目标验收范围扩展（本轮，2026-11-16）

本轮处理四类 UNKNOWN，保留原 Goal 描述与来源，执行前冻结判定范围：已满足的导航目标跳过；打开页面/弹窗检查新出现的目标标题和结构；打开具体教程检查原教程条目点击后新出现的稳定引导；过滤记录需要选择条件、应用并重开回读，不能止于打开面板。

已满足检查使用当前设备页面，而非旧候选状态。只对明确导航目标和严格匹配的原控件检查 selected/checked。记录 already_satisfied 及来源，不计入新增成功，不发送重复点击。到达候选页后再次检查，避免 UTG 导航已经满足目标却重复操作。

页面到达规则与教程入口含义预先确定。入门目标按“打开教程列表”检查标题及多个教程条目，不要求完成全部教程。通用打开目标要求目标名称出现在新标题位置，输入文本、源按钮标签或预存标题不能替代到达证据。

控件树无法表达引导遮罩时，同一动作最多进行两次只读补观察，在最多三张动作后截图中检查相邻两帧稳定性。两帧都必须有新出现的暗遮罩和位置稳定的唯一圆形亮区；外圈随动画明暗变化，至少一帧须观察到完整彩色外圈。外圈在多个预定义半径采样，各环仍要求足够角覆盖。普通弹窗、纯变暗、加载圆环、两帧均无彩环或动作前已存在的焦点均不通过。该图像证据必须绑定源教程列表中的唯一条目、真实对应点击、运行/Goal/动作/页面版本，且目标仅为“打开该教程”。这不是通用视觉语义识别，不用于证明教程完成。

过滤采用 entry→choose→apply→reopen→verified。打开新页面后，Planner 从真实未选中的 checkable 控件选择一个条件，并绑定明确的保存/应用按钮；在条件写入前冻结具体控件、预期选中值和来源。各阶段追加唯一内部步骤，保留原 Goal、预算、变量和已验证前缀。初始模型计划不能直接注入阶段步骤，也不能越过阶段或更换 Goal。

过滤验收要求本次新条件确实变为选中、应用事件已发送并观察到表单关闭、重开后同一条件仍选中。旧“过滤器已应用”提示和空记录列表均不作为本次新增成功依据。此结论表示过滤条件已应用并回读保持；记录是否逐条满足条件需要另有可判断的数据，不从空列表推导。

开发顺序为 RED→GREEN→完整回归及覆盖率→独立代码与安全审查→真实设备实验。用例覆盖已满足不执行、错误或预存到达标识、错误教程及视觉证据、阶段换 Goal/越阶段、未应用/未持久化过滤、完整过滤闭环。全部代码测试通过后才启动本轮真实 App。继续沿用 TimePlanner、MuMu1、原模型、保留数据和提前触发协议；运行 manifest 记录实际参数、哈希、截图与逐目标 trace。本周汇报同步整合实现和实测结果，reports 不提交。

首轮诊断 20261116T042638Z 确认跳过已满足 Log、Control 通过，随后原重分析候选均无有效锚点而提前结束，不能算五目标验收完成。原重分析保留 widget_id=-1，但已在真实 Widget 上设置 function，因此只读查询对这种来源在原记录页面内按 function 唯一反查，无匹配或多匹配仍拒绝。另将截图在回调时复制到持久观察目录，避免原 DroidBot 移动/清理 temp 后证据引用失效。两处均先以合同/集成 RED 用例复现，再修复回归。

自由候选批次 20261116T043547Z 完成五个 Goal：教程列表到达 PASS；一次 Oracle 超时、一次导航点击无变化、浮动菜单不支持，以及未打开新引导的创建任务教程均 UNKNOWN，共四个动作实际发送。随后用原 StateCluster 完整功能池开展专项验收（每簇最多 30 个原功能），固定候选优先级，指定类型由生产规则 PASS 后提前结束；manifest 标记 targeted_goal_canary，不能与自由候选合并分母。

专项 20261116T044034Z 的教程列表通过；创建分类引导虽已出现，但首张 after 尚无彩环、第二张外圈较薄，旧采样规则判 UNKNOWN，历史结论保留。新增薄环和动画过渡 RED 用例后，改为多固定半径采样及最多两次补观察。

过滤专项 20261116T045004Z 正常退出：一个原始 filter records Goal、四个真实动作、50 条 trace。Planner 在打开后冻结原未选中的 one_time_button（一次性）及 apply_button；选择、应用表单关闭、重开同条件仍选中的四阶段证据均验证通过，最终 Goal PASS。Planner 模型请求两次（初选和条件选择），Oracle 步骤请求四次；Data 使用固定点击路径。该结果仅验证条件应用和持久回读，不把空记录集当作查询结果正确的证据。

教程复验 20261116T045225Z 在候选选择请求超时后未执行具体教程。将输入缩减至原功能池中的入门和创建分类教程后，专项 20261116T045736Z 完成两次真实点击：教程列表 PASS，打开创建分类教程 UNKNOWN。三张动作后截图中，暗遮罩与高亮圆稳定，彩环仅在中间一帧出现。新增脉冲彩环和动作前已有无彩环亮区的 RED 用例后，按上述条件拆分持续证据和瞬时证据。最终代码全量回归 235 项通过，MAESTRO 语句覆盖率 92%，独立审查通过后再进行设备复验。

设备复验 20261116T072506Z 正常退出：两次真实点击，38 条 trace，“入门”和“打开创建分类教程”均 PASS。引导证据绑定原教程条目点击与观察版本 3，两张动作后截图的高亮范围一致；证据核验包含原事件、页面版本和持久截图哈希。之前各次实验的 UNKNOWN 原样保留。教程专项使用范围缩减的原候选池，和自由候选短跑分别报告。

## 目标语义一致性与目标级验收（2026-11-16）

问题：原候选表示“进入 Log”，但局部计划只验证控件存在，因此搜索按钮也能被接受。步骤检查中的文本相等、界面变化只证明动作效果，不能证明完成候选功能。

需求与约束：保留原 Function List 的功能名称及来源，不根据执行结果改写 Goal。读取原 StateCluster 已有的功能—控件映射，将真实候选绑定到唯一、可操作的控件；无法解析映射时不猜测。导航计划只允许点击该控件，其他计划的准备动作限输入，终步必须操作目标控件。错误计划在发送事件前拒绝，允许一次带原因的重新规划，失败不发送动作，所有请求计入预算。

目标级 Oracle 在第一次动作前冻结独立验收合同。首版支持可观察的导航及选项选择：目标控件由未选中变为 selected/checked，且对应点击已经由原 EventLog 确认发送并取得匹配的新页面。页面变化、输入匹配、无关控件选中均不能替代此条件。没有合适规则或证据不全时返回 UNKNOWN；不让模型直接宣布 PASS。页面 selected/checked 属性来自真实设备快照。

步骤评估负责推进计划和确认变量，目标评估负责最终结果。只有全部步骤完成且冻结合同满足，才能把状态更新为 PASS。Trace 保存目标锚点、冻结合同、最终评估及证据引用，能够回查原生事件和页面。不得将“功能已尝试”记录当作成功依据。

验收：先建立错误按钮、伪成功、过期/跨任务证据及真实选中转换的失败用例，再实现并完成回归与独立审查。随后沿用上一轮 TimePlanner 的 APK、MuMu1、模型、保留数据、最多五 Goal、300 秒提前触发协议。随机探索及当前页面可能不同，逐项记录真实 Goal，不能将短跑当作正式一小时对照。至少核对错误计划是否被拦截，目标 PASS 是否具有选中转换证据；不为了得到 PASS 改名目标或放宽条件。

验收结果：188 项回归通过，MAESTRO 语句覆盖率 91%，目标选择与目标 Oracle 模块均为 100%。独立审查发现的兼容层缺锚点放行、同资源名替代控件两处问题已先补 RED 用例再修复。真实运行批次 20261116T033127Z 正常退出，81 条 trace、5 个原生动作、Planner/Oracle 各 5 次模型请求；本轮均为点击，没有 Data 文本模型请求。五个 Goal 分别为进入 Log（UNKNOWN，动作前已选中）、入门（UNKNOWN，无对应目标规则）、打开创建类别教程（UNKNOWN，无对应目标规则）、进入 Control（PASS，同一按钮从未选中变为 selected）、过滤记录（UNKNOWN，仅打开过滤界面）。五条动作证据链及唯一目标 PASS 均已核对原生事件和页面。未发生错误按钮计划，错误计划拦截另由回归用例验证。

同一 APK、设备、模型、运行参数及保留数据策略已经核对；本轮自动选择的五个 Goal 与修复前不同，也没有恢复旧轮初始数据快照，所以不把 0/5 与 1/5 当作配对成功率提升。首次独立启动前 UI dump 在 Android 上返回 139，未启动测试；重启运行器后将该可选采集失败记录进 manifest，运行中的 DroidBot 页面与事件采集正常。原 FunctionList 对功能的标注仍来自原模型，本次约束保证计划不脱离该标注，尚不能证明任意候选描述本身正确。创建、教程、搜索结果等未覆盖的业务后置条件继续 UNKNOWN。

通过 LLMDROID_MAESTRO=1 启用。保留 DroidBot 的探索、FunctionList、AndroLog 低增长门和 UTG 导航。低增长发生后，Planner 从原 StateCluster 候选选 Goal，拒绝非法来源和不可执行步骤。到达后用真实快照运行 MAESTRO，每轮只发送一个事件，发送前在 EventLog 新采集的页面复核控件，再经原设备通路发送。导航失败可结束当前 Goal 后回到探索，不能替换活动 Goal。

冻结 Oracle 的观测规则后发送事件。设备回调必须包含动作 ID、发送状态和 EventLog 的前后页面。只接受来自目标 APK 的页面。匹配页面、控件和值后才确认变量。点击引起的界面变化只说明有可观测效果。缺证据只补观察，不能重发不确定动作。输入错误允许有限次数修正。步骤 PASS 和整个 Goal 的结论分别记录。

Trace 逐条记录 Planner 候选及提案、Data 请求及动作、Oracle 规则及评估、EventLog 引用和 Goal 结论。凭据不写入 trace。真实验收使用专用 MuMu1、复现插桩 APK 与模型配置。记录 APK 哈希、设备、覆盖率和时长。短跑用于验证接入，正式一小时覆盖率另外记录。

## 输入与接管验证

新增 enter:widget，要求目标是已经聚焦的输入控件，生成原 KeyEvent(ENTER)。文本与 Enter 是两个单独事件，每次都重新观察和校验。TimePlanner 的创建类别引导需要输入后 Enter，这类界面只有点击与文本提案时无法保证推进。

独立 ModelAndroidOracle 在发送前提出限定规则，确定性检查器依据设备结果求值。每次真实 Oracle 模型调用计入预算。JSON 接口启用 json_object 返回格式，同时继续执行 schema 校验。

LLMDROID_MAESTRO_CANARY=1 用于真实设备接管连通性验收，进入目标 App 并取得原页面摘要后提前触发一次候选选择。LLMDROID_MAESTRO_CANARY_GOALS 可以设置 1–5 次，默认 1。每次仍从真实候选选目标，达到上限后停止。trace 和 manifest 标记 early_guidance_canary，该批次不进入原低增长实验分母。常规运行保留原 AndroLog 低增长门。

设备回调或证据写入异常记录 UNKNOWN。发送结果不明确时保留 uncertain_write，policy 在下一轮停止本场运行，避免恢复探索后重新提交。原生 StateCluster 合同测试直接验证 FunctionList 字段及其页面映射。

## 首轮真机验证结果（目标语义修复前）

复现 TimePlanner APK SHA-256 为 ce1cf73980b2f8e5093963168f5f5a93515a15bab3c485253adc3b3f1852fbf0。专用设备为 127.0.0.1:16416，模型为复现配置中的 deepseek-v4.1-flash。本次验收协议是 early_guidance_canary，最多五个自动选择的候选 Goal，保留当前应用数据。该批次有 97 条 trace、8 个已发送并观察到的动作，独立请求为 Planner 5 次、Data 3 次、Oracle 8 次。三个文本输入变量经设备页面确认，一个 Enter 步骤具有原生 key 事件和界面变化证据。

原 AndroLog 门曾在诊断轮真实触发，但当时候选字段适配错误，未完成整条新链路。修复后的接管批次提前触发，不能作为原门槛下的完整一小时实验。所有 Goal 最终 UNKNOWN，尚未实现业务语义级成功确认。

真实运行中还修复了逻辑 viewport 1080×2280 与原 physical 1080×1920 不一致的问题，控件有效范围优先使用截图像素尺寸。模型请求启用 JSON mode，限制提案的控件类型。设备禁用了 ime enable，因此这次按原 adb 输入回退能力将新数据限制为 ASCII。常规协议不使用 canary 的输入优先选择提示。

## TimePlanner 前景遮挡与动作发送

TimePlanner 正式试跑到达 UTG 状态 11 后，筛选面板仍覆盖底栏，采集树却把底栏按钮标成可见、可点。一次点击已经由原执行器发出，前后截图和状态相同。要求在到达检查和发送前识别这类不可交互控件，让步骤验收处理真实动作的效果。

- 保留原 FunctionList 和对应历史控件的绑定结果。对实时页面使用已在本 APK 核实的界面结构：同一应用内，`filter_scroll` 位于筛选表单分支，`drawer_layout` 是被覆盖的主页面分支。只有可见面板占据目标触点时才标记遮挡。面板及其内部控件、工具栏和未覆盖的控件保留各自能力。现有采集没有可靠的通用层级和触摸接收元数据，规则的适用范围限于已验证的 TimePlanner 面板。
- 导航结束前若目标控件受遮挡，记录阻塞原因并走已有路径回退。状态已选定后，发送前以 EventLog 当前采集为准再次检查，即使 UTG ID、控件身份或页面哈希一致也能拒发。已被阻塞的目标可以在面板关闭、真实控件恢复时重新进入候选。
- 遮挡不是业务失败，也不是一次已发送的尝试。拒发时保留 `NOT_DISPATCHED` 与明确原因，不调用业务成功验收、不标成功或已尝试。
- 验收使用实跑状态 11 中复建的页面树和边界。覆盖底栏时到达和发送均拦截，筛选、输入和关闭仍可绑定。覆盖解除时恢复原动作。候选保留机制、同一哈希下的晚到遮挡和其他 APK 原有行为也通过回归验证。真机先定点验证该路径，正式三轮保留原低增长协议并分别记录。

## 低增长引导的候选选择与有限回退

TimePlanner 的一小时样本中，候选绑定 96/97 条，但成功的 Planner 请求平均输入约 2.45 万 Token，且前两次引导没有产生目标动作。本轮缩小选择输入、把复杂步骤的规划延后到实时页面，并允许一次同轮换候选。

- 保留原功能、历史来源和绑定计数。排序优先考虑当前状态中仍可交互的原锚点，其次依据已有 UTG 路径的动作数以及原候选次序。路径长度使用原执行器实际支持的重启路径估计。没有已知路径或在目标状态上锚点已失效的条目保留筛除原因。去重保留优先级更高的实际来源。
- 模型选择最多五条摘要，字段限原功能、锚点、原排序、路线成本和是否可直接操作。对选择结果继续验证候选 ID。原锚点明确的单步导航、打开和指定方向手势沿用动作与语义校验。其他目标抵达后，只把该目标的实时控件交给局部规划。实时页面的控件 ID 和动作重新校验。
- 选择请求异常、路径失败或目标动作发送前被拦截，可在同一低增长触发内再选一次，排除已失败的候选并共享模型调用预算。备用目标仍走原到达和发送校验。已发出的目标动作、结果不确定的写操作与 canary 流程没有这个自动换目标机制。Trace 记录候补选择与对应原因。
- 开发验收覆盖候选排序和请求大小、到达后才能规划、最多一次候补、预算继承、同一失败目标不可重复选、中途已发出动作时退出回退。TimePlanner 第 1 轮复跑用相同 APK、MuMu1、模型、清空应用数据、3600 秒和窗口 80，诊断覆盖率与原 LLMDroid 第 1 轮比较，达到更高覆盖率后再单独确认正式纳入。

## 按未尝试动作和已知去向选择功能

诊断轮虽然两次均完成导航目标，但两份短名单都由四条底栏导航和一条教程确认组成。短路径只能说明执行代价。排序还要告诉 Planner 该动作在本轮是否已尝试、是否有可复核的页面去向，以及到达后是否还能探索新操作。

- 可达路线、实时锚点和同轮失败排除仍是前置条件。对能确定动作的原锚点，按控件身份与动作类型查询原 UTG。底层尝试记录、实际观测的状态转移和 MAESTRO 的业务 PASS 是三种证据。缺乏可靠证据时记为未知。
- 目的页探索机会只来自同应用内、和原锚点及动作匹配的有效一跳转移。以内容无关页面结构下的稳定资源和原生动作类型计未尝试项。相似页面的不同文本不增加该计数，多个目的页只取最大值。该值是 UI 证据，AndroLog 覆盖率仍由实验实测。
- 优先级由高到低为有明确未尝试去向的未验证功能、未尝试的原动作、证据不足或已验证但目的页仍有机会、已经尝试且无新去向、已经验证且无新去向。可用候选仍少量提交。明确有新机会时，已知重复不占名额；同等级先分散候选簇，纯导航最多优先保留两条，其他种类不足时回填。证据等级相同时再看路径代价与原次序。候选来源和绑定记录继续完整保留。
- 前两条规则在每次引导触发时读取本轮底座记录。导航 Goal 的 PASS 可以在相同功能和锚点的不同历史页面间复用；有状态业务功能的 PASS 限于原页面和锚点。只有 Oracle 已确认 PASS 的目标才进入这份记录。
- 日期选择器的回放显示，状态编号会随日期变化，原 LLMDroid 仍会把它们归入同一个 StateCluster。本次保留簇、UTG 状态标识和 DFS 决策，避免改变底座对照。回归覆盖短路线重复占满名单、同资源不同动作、日期式内容变化不虚增目的页机会、已验证入口仍有后续机会和缺证据时的回退。继续按原第 1 轮设置运行诊断，覆盖率未超过历史原版时保持诊断分类。

## 普通探索的采集开销与分阶段计时

相同的 3 秒动作间隔下，历史原版第 1 轮在前十分钟执行 103 个动作，MAESTRO 诊断轮执行 67 个。两边此时尚未触发选目标。设备采集代码会对同一份 Activity 列表执行三次相同的 ADB 查询，分别获取前台、活动栈及活动栈的前台。需要消除这项重复开销，并记录剩余耗时的位置。

- 单次页面快照从同一次 Activity 查询解析前台和活动栈。保留空结果及活动栈兜底，每次独立快照仍读取设备实时数据。动作发送前校验、执行后取证以及 3 秒间隔均沿用原调用顺序。
- 设置 `DROIDBOT_TIMING=1` 后，日志分别记录页面树、Activity、服务、截图、状态构建，以及动作发送、等待、结果采集、回放记录和反馈的毫秒耗时。默认关闭计时。
- 回归用例先复现重复查询和一次快照内的 Activity 不一致，再验证单次查询、连续快照的新鲜性、空结果兼容以及各计时阶段。真实复跑沿用历史第一轮参数，仅当完整轮覆盖率实际超过原版第一轮才满足后续正式实验的覆盖门槛。

## 跨状态导航的探索历史

TimePlanner 的诊断中，同一个导航控件在不同页面状态上拥有相同的 DroidBot 控件指纹，候选排序却只查当前候选绑定状态的动作键。已有点击记录被当作未尝试，且没有观察到去向和已观察去向无剩余动作均显示为零。

- 优先使用候选来源状态的动作与有效 UTG 转移。只有原锚点明确为一次导航点击时，才允许读取同活动页中的跨状态历史。应用归属、应用资源 ID、类、界面文字及 DroidBot 控件指纹需要一致，并要求控件在两份页面观测中各自唯一。文本、手势和有状态业务操作仍使用各自的原状态证据。
- 跨状态历史只能说明等价入口曾被尝试，不能充当当前页面的执行或业务验收证据。跨状态去向仅来自仍存在的同应用 UTG 边。不同结构的历史去向不能合并为确定去向。缺失去向或无法读取目的页时，`untried_destination_actions` 为 `null`。已观察且已检查的目的页才可以报告零。`cross_state_history` 标明证据是否来自其他状态。
- 保留短名单的可达性前置条件。明确存在未尝试场景时，已尝试且无已知新动作的导航不得占据其名额。只有旧动作可选时，未知去向的候选排在已知去向且零剩余动作之前。保留候选与目标的原始来源、原重试限额及 DFS 去重策略。
- 回归验收覆盖同控件跨状态有效边和仅尝试、重复控件及同资源不同指纹不得合并、文本和业务动作不跨状态、失效与互相冲突的历史去向不能提供新动作计数，以及已观察零与未知在真实选择请求中的区别。

## 验证与交付

先建立适配、模型规则、Enter 和发送失败的 RED 用例，再实现并回归。复现虚拟环境运行 164 项测试全部通过，maestro 模块语句覆盖率约 90%。原生 StateCluster、EventLog 和 InputManager 的合同测试使用复现依赖执行。git diff --check 与 Markdown 解析通过。

独立审查确认执行、证据关联和不确定写入的门禁。真实短跑的 8 条设备证据链均可追溯。补观察的首版 JSON 曾通过前一观察间接指向事件，当前实现及回归测试已改为直接保留原生 EventLog 引用，历史原始证据保留。

代码和设计文档进入分支，输出、凭据、运行时副本和 reports 继续在本地保留。若使用复现环境，需要叠加该环境既有的 Windows/API35 兼容改动，具体 Python 文件哈希在运行 manifest 中保存。

复现虚拟环境的依赖审计报告 gdown、Pillow、pytest、setuptools、soupsieve 五个存量包共 84 条公告，环境安全审计未通过。本次未增加依赖或升级复现环境。该结果单独保留，不能将代码测试通过表述为环境无已知漏洞。

验收场景包括低增长触发后自动选择、同页或 UTG 到达后发送、过期页面拒发、未知回调不重发，以及至少一个从真实设备证据得到的 Oracle 评估。

## GUI 摘要请求超时与任务恢复

TimePlanner 曾在普通探索中遇到 GUI 摘要请求连续超时。后台线程调用 `sys.exit()` 后，事件循环把线程退出视为不可恢复故障。单条摘要失败会让该任务出队，其他摘要仍可继续，既有功能列表保持可用。模型响应为空或不能解析为 JSON 对象时也受同一重试上限约束。错误日志仅记录异常类型和可用状态码。

- 每条 GUI 请求最多两次尝试，单次客户端超时 60 秒，SDK 不叠加重试。队列处理成功或失败都结算待办；等待旧版引导和动作结果的 Future 收到明确异常，策略回到原探索。
- MAESTRO 最多等待当前摘要队列 3 秒，再用已就绪的候选。GUI 摘要不产生虚构控件或功能。持续发生的任务级故障由实验监控记录并停止当前诊断。
- 验收覆盖连续超时后线程继续处理有效任务、非法响应的重试上限、失败 Future 的释放、队列等待上限、模型用量记录及复现运行时确实加载修复。真机试跑使用历史第一轮参数并保留诊断身份。

## 导航候选去重与截图采集提速

TimePlanner 一小时诊断中，Planner 四次选中同一个日程控件的不同名称。三次引导仍有候选，失败主要发生在历史路径或控件验收阶段。同一轮普通事件间隔中位耗时之外，单次原生截图中位耗时约 469 毫秒，一个事件通常采集三次状态。

- 对明确的导航点击，只有同一应用、同一来源 Activity、同类操作及唯一的原生控件身份均可确认时，才合并不同名称。同一入口共享验收记忆，同一轮换选排除已失败的等价入口。业务操作、不同动作和有歧义的控件沿用各自身份。已验证入口剩余的原生动作可提示后续探索，排序优先考虑可以验证的未完成目标。
- Minicap 可用时沿用原有路径。ADB 截图优先通过一次带设备序列号和超时的二进制命令直接采集 PNG，并校验后在原观测目录发布。直传不可用或结果无效时使用远端截图、拉取和清理。保留动作前后独立取证和显示尺寸的实时刷新。
- 增加名称别名、失败换选、同控件不同动作隔离，以及截图直传与回退的回归用例。验收复现运行时不得覆盖 Windows 兼容层。真实复跑沿用历史第一轮参数，覆盖率需严格超过经过核对的历史原版第一轮才达到后续正式实验门槛。

## 用实时页面进入已绑定的导航目标

TimePlanner 诊断发现，进入 Log 和日程都经由同一段重启与统计页历史路径。实机状态和路径记录不一致时，历史回放中止，但当前页面可能已出现原目标按钮。原 MAESTRO 要先到历史状态编号或完成相似路径，导致这些可操作目标被跳过。

- 仅对已从原候选证实原生身份的单击导航，允许在同一应用、同一 Activity 的实时页面直达。原生控件与稳定控件 ID 必须相符，匹配必须唯一，且控件可见、可点击、未选中及未被遮挡。保留发送前校验、正式动作记录和 Oracle 验收。
- 用相同条件在选目标时把已经可操作的导航计为零条历史路由动作。选中后及路径回放中优先核对已出现的原控件；当实时条件未通过时继续原有有界路径处理。非导航功能仍用原到达逻辑。
- 回归覆盖历史编号不同但目标已出现、路径途中出现、遮挡或缺失时继续历史路径，以及设备动作仍交给原发送与取证链路。复跑仍使用诊断身份和原有停轮门槛。

## 提高功能引导的有效动作比例

TimePlanner 完整诊断中，「创建标签」的计划只打开表单。一次后续日程候补到达时已经选中，终态 Oracle 的模型请求还发生了一次 30 秒超时。

- 业务目标打开可确认的表单后，保留同一目标和已观察证据，基于实时页面追加有界的填值、提交与验收步骤。缺少所需控件、状态不一致或预算不足时停止追加。目标验收依赖提交后的业务证据。
- 对导航候选，明确已选中的原始入口无需执行等价点击。在排名前筛除能够确认的无效历史候选。其他状态下仍能产生转换的入口和业务候选照常参与排序。
- 真实 Android 运行为目标级 Oracle 设定 8 秒客户端请求超时，沿用现有最多一次受约束的补观察。超时保留 `UNKNOWN` 和已有证据，主循环继续探索。步骤级校验和发送前校验沿用各自机制。
- 验收覆盖打开表单继续、同名旧数据不能充当创建证据、历史已选中的候选过滤，以及 Oracle 超时后的结果与证据。完成离线回归后运行一轮 TimePlanner 诊断，低于历史第一轮的覆盖率数据排除出正式实验。

## 按可观察的后续动作选择功能的初版

TimePlanner 的两个一小时诊断在 20 分钟时均覆盖了 2,791 个方法。随后一轮先选择 Log 并增长 119 个方法，另一轮先选择日程且该段未增长。两项都在首次短名单中。原短名单提供底层动作总数，容易把同一控件的多种动作当成多个探索方向。

- 仅从原生 UTG 可用转移后的同应用页面提取后续动作示例。每个可识别且尚未尝试的业务点击或输入控件至多提供一个示例，最多三个。通用导航、滚动、日期控件和无明确身份的控件不增加该分数。同一入口的多个历史页面所提供的具体证据必须一致，跨状态来源继续显式标注。原动作计数继续用于诊断。
- 对未验收的候选，用具体示例数除以预计 UTG 路由步数加一，额外一步计入操作目标锚点的成本。存在正分时，只向 Planner 提交最高分候选，仍限五项并保留去重和并列时的页面多样性。此时只把示例作为选目标依据，真实后续动作仍由原策略和三角色链路依据实时页面决定。
- 缺少具体证据时，继续按已有尝试历史、可达性及同分时的路由代价提供短名单。只有原生动作数量增长时不提升优先级。验收过的导航保留可用性，不能因为旧页面有闲置动作压过未验收候选。首次失效后沿用已有的一次候补机制。若历史路径已经重放失败，紧接的一次引导优先考虑其他候选。实时页面确认原锚点可执行时立即恢复优先级。
- 验收覆盖动作计数高但无具体后续、不同路程的实质排序、最佳候选并列、历史验证记录、真实来源过滤，以及失败后可重新比较候补。实验仍按历史第一轮参数开展，并使用同口径方法覆盖率判断是否超过历史原版。

## 保留首次探索与有效历史跳转

TimePlanner 的实机 Trace 显示 Timer 和 Note 已绑定且有到达路线，因尚未点过而没有历史目的页。日程入口已有确切的成功目的页，同一原生控件在其他状态下的无变化点击却阻止了对该目的页的扫描。选目标需要同时处理这两种情况。

- 对同一原生导航控件，跨状态证据使用仍在 UTG 中的同应用成功转移。保留无有效转移的来源数，以便在同分时优先采用较可靠的证据。不同结构或不同 Activity 的成功去向仍视为有歧义。同来源已尝试无效、锚点已选中以及实时页面拒绝的条件继续生效。
- 当单击导航有唯一原生身份、位置可达、入口未尝试且未验收时，优先为路线最短的一个首次入口保留名额。目的页仍标为未知，首次探索标记不计入目的页覆盖分。存在已观察的后续动作时，为最高分候选保留至少一个名额。无正分时将首次入口放在保底列表前部，其余名额按原保底规则填充。总上限仍为五项，路径失败后的候补机制继续有效。
- Trace 分别记录首次入口数量、已观察正分候选数量，以及送给 Planner 的候选类型和跨状态历史来源计数。验收至少覆盖混合成功和无变化历史、全失败、互相冲突的成功去向、正分和首次入口并存、预算上限、以及已尝试或无可靠原生身份的候选不得占用首次入口名额。

## 候选多样性与导航后的实际探索

上轮两次把同一日程入口作为高分目标。由于名称中的 `bottom tab` 未归一化，第二次仍只提供相同的按钮。两次导航通过了目标验收，评分中出现的后续控件却没有进入动作计划。

- 同一应用、原生控件身份、单击动作和导航目的地相符时，统一常见的底栏和标签页修饰语。等价入口共享去重、路径失败和已验收记录。不同实际控件、不同动作或不同语义目标分别保留。
- 去重和可达性校验之后，按分数提供多个不同候选，最多五个。存在已观察的后续机会时，仍给一个符合条件的首次入口预留名额。没有首次入口时，优先提供一个不同的可达原生导航作为比较项，其次选择有待探索的普通功能。已通过且缺少新的可执行机会、近期确认失败，以及当前不可执行的入口不能靠名称变体优先入选。
- Planner 选中有具体后续线索的原生单击导航后，先完成该导航及其 Oracle 验收。导航已通过且页面确有变化时，最多从原选中候选的历史线索中尝试一次点击。按实时页面中唯一、可操作、无遮挡的稳定控件身份核对，排除已在同结构页面实际尝试的动作以及明确的提交和删除操作。控件缺失、页面变化、预算不足时结束后续探索，继续原策略。历史文本入口仍可作线索，本阶段仅自动执行已绑定的点击。
- 后续点击使用同一引导预算和原生事件链，分别记录父目标验收和后续动作效果。新增页面证据只说明该点击产生了可观察的变化，方法覆盖继续以 AndroLog 实测。控制动作不允许递归续写，发送状态不确定时沿用现有停轮规则。
- 回归覆盖日程别名及不同业务目标、分数不同仍保留不同入口、名额和路由失败、导航通过后发生一次实时后续点击、控件变化时安全跳过以及父导航结果保持独立。整轮实验对比真实后续触发、设备发送、Oracle 结果和历史原版方法覆盖率。

## 实时目的页的两步探索、导航别名与已选入口

本轮以 `b6904c5` 为基线，使用现有 DroidBot 候选、执行及证据链。Schedule 打开浮动菜单后的新控件需要继续探索；首次进入的导航也应能在真实目的页上找到可操作的业务控件。历史无资源 ID 的已选中入口和指向同一原生目标的双语别名需要在排名前正确处理。

- 父导航仅在原生单击身份可确认、Oracle 判定 PASS 且目的页面真实切换后启动后续探索。优先使用历史线索，如果历史线索均不适用或不存在，再从实时页面发现应用自有、具名、唯一可见、原生支持且未选中、无遮挡的点击，排除导航与日期家具、提交或删除控件和已尝试动作。缺失、歧义、无效和已尝试的历史线索不能使当前导航入口本身被误选为后续动作。
- 最多执行两步。第一步确实发送并经 Oracle 判定 UI 变化为 PASS，且状态 ID 变化、事件预算有余时，仅从第二个实时页面选择第一步前不存在的资源 ID。第二步沿用父目标预算和父目标 ID，继续经 Data、发送前绑定与检查、InputManager、EventLog 和 Oracle。第二步任何结果都结束，不递归产生第三步。未知写入继续停止自动操作，父导航验收结果独立保留。
- 每个 `follow_up_planned`、`follow_up_finished` 记录 `follow_up_step` 和 `parent_goal_id`，两个步骤各用自己的 Goal 与动作 ID 对应 EventLog 与页面。浏览器按精确事件关联三角色输出，并保留同一低增长窗口。停轮检查继续识别未知发送与执行链异常。
- 对已有原生身份的导航，以应用资源 ID 的主干词佐证受限的缩写或双语括号等价，仅在原控件、动作、目的地一致时合并。不同目标、额外路线和后续动作语义继续分别保留。对于历史状态中原 widget 已 selected 或 checked 的单击导航，无论 resource ID 是否存在，如果没有有效转移则作为历史无效入口过滤；实时页面可操作且未选中时继续允许选择。
- 验收覆盖历史优先、首次入口实时发现、失效线索的安全回退、菜单打开后只点新业务控件、两步限额和预算、父子结果隔离、步骤/事件/截图回放关联、缩写及双语等价和反例、无资源 ID 的已选导航以及实时恢复。跑全量回归及覆盖率；实机诊断待用户审查本次提交后执行。

本轮离线验证结果：按指定虚拟环境执行 MAESTRO、TimePlanner 诊断和停止规则回归，共 505 项通过；MAESTRO Python 模块语句覆盖率为 93.54%（3114/3329）。`git diff --check` 与回放前端 `node --check` 通过。原生动作、页面和低增长窗口的两步关联由离线 fixture 验证；本轮未启动 Android 实机实验，覆盖率变化仍待后续实机诊断。

## 通用指导层的滞留感知与候选保留

范围仅限 MAESTRO 指导层：只读近期 UTG 转移，至少 12 条有效同应用来源时，从最近 40 条转移标出占比不少于 50% 的来源簇。短名单优先比较非滞留局部功能，但导航本身作为可能离开当前区域的入口，不按局部操作降权；无其他机会时仍保留原地操作。低增长 Trace 输出簇标识。

从未观察到成功跳转、仍可达且未受暂缓的原生导航入口，标记为未到达并在无首次入口时最多保留一个比较席位。已有成功跳转但目的页没有未尝试动作的入口保持原低优先级。短名单优先避免同簇同资源锚点重复，并对通用取消和关闭动作降权；均不删除候选，不得按具体应用名称、资源或文案特判。

无资源 ID 的导航目标在 compact guidance 中通过目标验收且页面真实变化时，也可使用历史线索或实时目的页触发既有最多两步后续探索。导航自身按控件 ID 排除，业务动作仍须通过同包、唯一可见、可操作、未尝试、排除遮挡和提交等全部安全检查，并沿用父预算及原生事件链。非 compact 模式行为不变。

验收先用失败用例覆盖滞留样本门槛、时间窗口、导航出口与局部动作的差异、不可达或已成功入口不误保留、重复锚点和取消动作的排序及兜底；再覆盖无资源 ID 导航后的历史线索、实时发现、排除自身、旧模式保护和两步预算。运行完整回归与 MAESTRO 语句覆盖率检查，不改变原探索、状态分簇、页面摘要、覆盖采集、事件发送等底座，不以本轮离线结果代替实机结论。

本轮离线验证结果：按指定虚拟环境执行 MAESTRO、TimePlanner 诊断和停止规则回归，共 522 项通过；MAESTRO Python 模块语句覆盖率为 93.63%。`git diff --check` 通过，未触碰原论文 §3.1 底座模块；实机覆盖率变化仍待后续诊断验证。

## 重试防同簇失效、滞留优先跨模块入口与消极后续过滤

范围仍严格限于 MAESTRO 多 Agent 指导层，不触碰原自主探索、状态分簇、摘要、覆盖采集和事件发送底座，不引入任何应用名称、资源或文案特判。

- 同一次低增长窗口中，若候选因 `goal_anchor_missing` 阻塞并触发重试，记录其原状态 ID 与所属页面簇 ID；仅在该次重试排序中，对同一状态或簇内“非当前实时页且非导航”的历史局部候选标记 `anchor_missing_cluster=True`，在短名单和比较席位中降权排后，无替代时仍保留兜底。实时已确认在场的控件与导航入口不降权，下一次非重试低增长自动清零该记录。
- 检测到 `stagnant_clusters` 非空且既无正 `coverage_score` 候选也无 `first_entry` 时，将最短路由代价（同代价优先当前页可执行）的 `unreached_navigation` 保留候选抬升至短名单首位而非末尾；`ModelGoalSelector.choose_guidance` 的指令同步阐明 `unreached_navigation`、`anchor_missing_cluster` 与 `dismiss_action` 的语义权重，非滞留触发维持既有排序。
- 目标页候选后续动作取证（`_follow_up`）复用通用 `dismiss_action` 规则过滤关闭、取消、忽略、否定类控件（如 `Cancel`/`Dismiss`/`取消`/`关闭` 及 negative 资源控件），防止消极按钮虚增 `follow_up_actions` 计数与 `coverage_score` 或误入实时后续点击。
- 验收先由 TDD 失败用例覆盖上述过滤、滞留排序、比较席位、同簇重试降权与次轮清零及指令字段；实现后由完整回归、MAESTRO 语句覆盖率和新一轮一小时实机诊断验证。

本轮离线验证结果：按指定虚拟环境执行 MAESTRO、TimePlanner 诊断和停止规则回归，共 526 项通过（0 失败）；MAESTRO Python 模块语句覆盖率为 93.65%（3169/3384）。`git diff --check` 通过，未触碰原论文 §3.1 底座模块；实机覆盖率变化仍待后续诊断验证。

## 外部 Activity 跳转的已观测收尾

- 动作发送后，仅当 `event_log.dispatched` 为真、`event_log.to_state` 非空且具备有效 `foreground_activity`、不属于被测应用包名（如系统文件选择器、权限弹窗、分享面板、外部浏览器等）、且 `verified_event_ref` 核实原生 `EventLog` 已落盘且起止状态匹配时，将 `execution_record` 记为 `OBSERVED`（附真实 `evidence_ref`），不触发 `uncertain_write`。当前目标或后续探索步以 `UNKNOWN`（`Foreground activity moved outside the tested app`）正常收尾，继续交回原探索策略切回被测应用。
- 若 `to_state` 缺失、缺少有效 `foreground_activity`，或原生 `EventLog` 缺失/起止状态不匹配，仍维持 `EXECUTION_UNKNOWN` 并置 `uncertain_write=True` 触发停轮保护。
- 验收先以 TDD 失败用例覆盖：主目标或后续探索步跳转到外部 Activity（带匹配 `EventLog`）不触发 `uncertain_write` 且记录 `OBSERVED` 与已尝试历史；无匹配 `EventLog` 或缺少 `foreground_activity` 仍置 `uncertain_write=True`。

本轮离线验证结果：按指定虚拟环境执行 MAESTRO、TimePlanner 诊断和停止规则回归，共 529 项通过（0 失败）；MAESTRO Python 模块语句覆盖率为 93.66%（3174/3389）。`git diff --check` 通过，未触碰原论文 §3.1 底座模块；实机覆盖率变化仍待后续诊断验证。

## 跨 Fragment 稳定导航身份去重与已验收共享

- 实时页面直点校验（`live_navigation_matches`）与跨状态历史转移检索（`_related_navigation`）继续保留含 `view_str` 的完整原生指纹，维持严格控件安全门禁。
- 在导航候选去重、已验收记忆与失败路由共享（`navigation_action_key`、`verification_key`）以及比较席位（`_comparison_candidate`）中，当 `navigation_identity` 具备 `(foreground_activity, resource_id, (view_str, class, text, content_description))` 完整四元签名结构时，剥离随单 Activity 内 Fragment 树层级变化的 `view_str`，以 `(foreground_activity, resource_id, (class, text, content_description))` 作为跨 Fragment 稳定导航身份。
- 不同 `foreground_activity`、不同 `resource_id`、不同 `(class, text, content_description)` 或不同目的地继续严格区分，不得误并。
- 验收先以 TDD 失败用例覆盖去重及反例、比较席位排重及跨状态已验收导航不再以 `first_entry=True` 重复优先入选。

本轮离线验证结果：按指定虚拟环境执行 MAESTRO、TimePlanner 诊断和停止规则回归，共 532 项通过（0 失败）；MAESTRO Python 模块语句覆盖率为 93.66%（3178/3393）。`git diff --check` 通过，未触碰原论文 §3.1 底座模块；实机覆盖率变化仍待后续诊断验证。

## 选目标超时单次重试与同状态锚点缺失分级排序

- `ModelGoalSelector.choose_guidance` 在异常属于超时（`TimeoutError` 或异常类名含 `timeout`，如 `APITimeoutError`）时标记 `GuidanceChoice.timed_out=True`。当 `AndroidRuntime._choose_guidance` 遇到 `candidate is None` 且 `timed_out=True` 且剩余模型预算大于 0 时，记录 `guidance_choice_timeout_retry` 并立即补发至多一次选目标请求（扣除单次模型预算，非超时错误或连续两次超时不无限循环重试）。
- `_rank_guidance` 摘要补充 `anchor_missing_state`（同一次重试窗口中与已阻塞候选同 `state_id` 的非实时非导航历史动作）与 `scroll_only`（控件支持动作非空且仅含 `SWIPE_*`）。
- 短名单排序严格区分三层：同消失状态动作（`anchor_missing_state=True`）严格垫底；同簇不同 `state_id` 的未尝试点击或输入动作（`priority <= 1` 且 `not scroll_only`）仍排在其他簇非纯滑动功能之后，但优先于纯滑动滚动动作（`scroll_only=True`），避免常驻开窗或创建按钮被同簇弹窗连坐挤出短名单。
- 验收先以 TDD 失败用例覆盖超时单次重试及非超时/双超时边界、短名单四层排序与运行时状态/纯滑动字段生成。

本轮离线验证结果：按指定虚拟环境执行 MAESTRO、TimePlanner 诊断和停止规则回归，共 535 项通过（0 失败）；MAESTRO Python 模块语句覆盖率为 93.68%（3188/3403）。`git diff --check` 通过，未触碰原论文 §3.1 底座模块；实机覆盖率变化仍待后续诊断验证。

## 全量簇内去遮蔽候选、UTG 偏航桥接与确定性步骤规则

本阶段严格限定在 MAESTRO §3.2 多 Agent 指导层（`droidbot/maestro/` 及 `utg_based_policy.py` 中仅当 `maestro_runtime` 启用时生效的分支），不改动原 §3.1 自主探索策略、状态分簇、`AndroLog` 低增长触发门与原 `guidance_overview()` 行为，不引入任何针对特定 App 包名、类名或功能词表的硬编码特判。

1. **全量已分析簇读取与全局导航去遮蔽（`guidance_pool.py`、`android_bridge.py`）**
   - 保留原 `guidance_overview(ranked_clusters)` 给基准 LLMDroid 与非 compact 路径复用；新增 `maestro_cluster_order(utg_clusters, ranked_clusters)` 与 `cluster_function_names(cluster, ignore_importance=False)`。
   - 当 `read_candidate_pool(..., include_all_clusters=True, per_cluster_limit=5)` 在 compact 低增长模式下调用时，先按 `ranked_clusters` 顺序排列并追加其余已分析簇，通过 `cluster.to_json(reanalysis=False)` 读取每个簇完整尚未测试（`importance > 0`）的 `Function List`（不支持 `to_json` 时自动回退 `write_overview_top5_tojson`；全局没有任何未测项时再回退 `ignore_importance=True`）。
   - 完成绑定后识别跨簇重复的全局导航/工具栏（chrome）控件：同 `(activity, resource_id, widget_type)` 且 `resource_id` 非空出现在至少 3 个不同簇中，或明确单步导航候选出现在至少 2 个不同簇中。保留全局 chrome 候选参与后续去重和实时直达校验，同时为每个簇额外保留最多 `per_cluster_limit=5` 个**该簇专属的非 chrome 未测试功能**，消除底栏/顶栏全局入口对深层页面第 6 名以后专属功能的系统性遮蔽。

2. **瞬态失效锚点衰减与低访问深层簇偏好（`guidance_evidence.py`、`android_runtime.py`、`goal_selection.py`）**
   - 在 `_rank_guidance` 与选目标摘要中补充 `stale_ephemeral_anchor`：对非导航、不在当前实时页的候选，若其所属簇中存在至少 2 个 `state_id` 晚于源状态的观测页面，且其中最新至多 3 个页面均不存在匹配的可见可操作 `(resource_id, text, widget_type)` 原锚点（如已关闭的一次性欢迎引导），则标为 `stale_ephemeral_anchor=True` 并在短名单中与 `anchor_missing_state` 一并沉底。
   - 补充 `low_visit_cluster`（非导航、非滞留、非关闭/取消、非纯滑动、非瞬态失效与锚点缺失、`exploration_priority <= 1` 且所属簇已观测状态数不超过 3），作为同层级排序的优先决策信号并同步写入 `choose_guidance` 模型指令说明。

3. **UTG 到达偏航的两步局部桥接（`arrival_bridge.py`、`android_runtime.py`、`utg_based_policy.py`）**
   - 在 compact 模式 `Mode.NAVIGATE` 阶段，当原 UTG 路径耗尽且到达校验报 `goal_anchor_missing` 时，在转入 `block_navigation` 前允许最多执行 `MAX_ARRIVAL_BRIDGE_STEPS = 2` 步安全揭示桥接动作（`CLICK` 或 `SWIPE_*`，自动排除关闭/取消动作、提交/保存/删除类控件及已尝试动作），由 `ArrivalBridgePlanner`（`role='arrival_bridge'`，Trace 记为 `Planner`）基于当前实时页控件和目标锚点特征提出单步动作并绑定原生 `InputEvent` 经 `InputManager` 派出。
   - 下一步回到 `NAVIGATE` 重新执行 `__maestro_arrival_ready()`：若目标锚点已出现则直接进入 `Mode.TEST_FUNCTION`；若模型返回 `null` 或 2 步桥接后仍缺失目标锚点，则回退既有的 `block_navigation('goal_anchor_missing')` 与单次同触发重试机制。

4. **确定性步骤规则与全链路单次超时重试（`android_runtime.py`、`goal_selection.py`、`arrival_bridge.py`）**
   - 在 compact 低增长指导模式下，常规步骤执行前直接使用确定性 `propose_rule(action, state, snapshot)` 冻结 `ui_change` / `text_equals` 规则，不再同步触发 `ModelAndroidOracle` LLM 请求（固定 Goal / 非 compact canary 路径维持原行为）。
   - 为 `_plan_at_arrival`（Trace 记录 `arrival_plan_timeout_retry`）、`_request_goal_verdict`（Trace 记录 `goal_verdict_timeout_retry`）与 `ArrivalBridgePlanner`（Trace 记录 `arrival_bridge_timeout_retry`）统一增加单次瞬时超时重试（仅在 `_is_timeout_error` 为真且预算 `model_calls_left > 0` 时触发一次）。

## 反应式多步表单闭环、打开视图后续探索与同窗口有界链式续探

本阶段仍严格限定在 MAESTRO §3.2 多 Agent 指导层（`droidbot/maestro/` 及 `utg_based_policy.py` 中仅在 `self.maestro_runtime is not None` 成立时生效的分支），不改动原 §3.1 自主探索底座、状态分簇、`AndroLog` 触发门或 `guidance_overview()` 行为，也不加入针对特定 App 包名、类名或文案词表的硬编码特判。

1. **反应式多步表单闭环（`reactive_form.py`、`android_runtime.py`）**
   - 提供通用的表单发现规则 `detect_reactive_form(before, page)`：在 `before -> page` 发生真实页面切换（`before.state_id != page.state_id`）后，若 `page` 上存在至少 1 个**新出现且可见未遮挡的可编辑控件**（`widget_type in {'input', 'editable'}`、支持 `ActionKind.TEXT`，且自身 `resource_id`/`text` 不含 `search`/`find`/`filter`/`query`/`搜索`/`查找`/`筛选` 等检索类控件），同时存在且**仅存在 1 个明确无歧义的可见未遮挡提交动作控件**（`widget_type in {'button', 'clickable'}`、非 `checkable`、支持 `ActionKind.CLICK`，文本或资源名匹配通用确认/保存类语义 `save`/`create`/`add`/`done`/`ok`/`confirm`/`submit`/`apply`/`保存`/`创建`/`添加`/`完成`/`确定`/`确认`/`提交`/`应用`，并排除 `cancel`/`delete`/`remove`/`close`/`dismiss`/`取消`/`删除`/`移除`/`关闭`），且不强制要求必须存在文字 `Cancel` 按钮（兼容仅图标返回键页面）。
   - 表单填写上限冻结为 `MAX_FORM_INPUTS = 2`：对前最多 2 个有效新建输入框依次规划 `generate:<widget_id>=form_input_<i>`（附 `min_length=1`、`max_length=48` 约束），全部确认输入后追加 `click:<submit_id>`。若剩余 `budget.events_left` 不足容纳“至少 1 次输入 + 1 次提交”或 `budget.model_calls_left` 不足，则不扩展表单。
   - **两种触发入口（仅紧凑低增长模式 `self._guidance_budget is not None`）**：
     - 入口 A（主目标扩展）：当 `goal_contract.kind == 'unsupported'` 的单步点击主目标执行后成功打开新表单（且未命中更专用的 `creation_workflow.py` 单名创建流，后者优先保持不变），直接扩展当前 `GoalState` 进入多步 `generate -> submit -> assess_reactive_form` 闭环，Trace 记录 `reactive_form_detected` 与 `reactive_form_stage_planned`。
     - 入口 B（导航后续子表单）：当 `follow_up` 第一步点击经 Oracle 判 `PASS` 后实际打开了一个新表单（`detect_reactive_form(prior_page, page)` 非空），优先启动受父预算约束的反应式子表单会话替代盲目第 2 步点击，完成后写入 `reactive_form_finished` 并保留父导航既有 `PASS` 状态。
   - **确定性结果验收（`assess_reactive_form`）**：仅当已实际执行确认值写入与提交点击、原表单输入控件全部关闭消失，且要么界面可见匹配某个已确认非空输入值的文本，要么页面已干净切离表单页且至少已确认 1 个非空字段值时判 `PASS`；表单仍停留原地或变化异常则闭环失败判 `UNKNOWN`。每步发送前在 `_prepare` 与 `preflight` 调用 `reactive_form_ready(...)` 校验表单稳定性，漂移即阻断（`reactive_form_changed`）。

2. **将 `open_view` / `tutorial_list` 纳入 `follow_up` 后续探索资格（`android_runtime.py`）**
   - 在紧凑低增长模式下，`_choose_guidance` 当 `selected_summary['coverage_score'] > 0` 且候选属于 `is_navigation_function(...)` 或预期产生 `open_view` / `tutorial_list` 跳转时收集历史 `follow_up_actions`；`_finish_goal` 在 `verdict.status == 'PASS'` 后，若候选属于 `is_navigation_function(candidate.function)` **或** `goal_contract.kind in {'open_view', 'tutorial_list'}`，统一触发 `_start_follow_up(...)` 在新打开的页面或设置子页继续安全点击或表单发现。

3. **同引导窗口有界链式续探（`MAX_WINDOW_GOALS = 2`、`android_runtime.py`、`utg_based_policy.py`）**
   - 在同一低增长窗口内，当主目标（含其 `follow_up` / 反应式表单）以 `PASS` 收尾，且未触发失败重试、无 `uncertain_write`、本窗口完成目标数 `< MAX_WINDOW_GOALS` 且尚未链式续探，同时共享预算仍满足 `events_left >= 10` 与 `model_calls_left >= 4` 时，允许通过 `claim_window_chain()` 发起至多 1 次窗口内链式选目标（`select(..., chain=True)`）。
   - `select(..., chain=True)` 严格复用共享的 `_guidance_budget` 与 `_guidance_excluded`（含刚完成的主目标键），且仅从高价值短路由候选中筛选：`route_cost <= 3`、具备 `(coverage_score > 0 or first_entry or low_visit_cluster)`，且排除 `stale_ephemeral_anchor`、`anchor_missing_state`、`dismiss_action` 与 `scroll_only`。若无符合条件候选，写入 `window_chain_skipped` 并返回 `None` 交回 §3.1 `Mode.EXPLORE`；若选出候补则写入 `window_chain_started` 后按既有 UTG/实时直达协议执行。
   - `utg_based_policy.py` 仅在 `self.maestro_runtime is not None` 分支新增 `__chain_maestro_guidance()`：当 `__prepare_test_function()` 中 `self.__event_by_llm is None` 且 `__retry_maestro_guidance()` 返回 `False` 时尝试 `__chain_maestro_guidance()`（严格判断 `self.maestro_runtime.claim_window_chain() is True`，避免影响已有 Mock 测试）。

## 占位空视图过滤与未到达模块在链式续探中的优先级

本阶段继续严格限定在 MAESTRO §3.2 多 Agent 指导层（`droidbot/maestro/`），不改动 §3.1 原始探索底座，也不引入针对特定 App 的特化规则：

1. **通用占位空视图过滤（`guidance_evidence.py`）**
   - 在 `_follow_up(...)`（同时作用于历史目的页 `_destination_actions` 评分与实时后续探索 `live_follow_up_actions`）中，排除非业务交互性的通用空状态/占位视图控件：当控件规范化资源名匹配 `empty[_ ]?(view|state|text|message|list|label|placeholder)|placeholder([_ ]?(view|text|label))?|no[_ ]?(data|items|records|results|content)([_ ]?(view|text|label))?`，或可见文案匹配通用空状态提示（如 `no data/items/records/results/entries/statistics`、`nothing here/to show`、`暂无/没有/无...数据/记录/内容/结果/项目/条目/统计`）时直接返回 `None`，避免占位空视图虚增 `coverage_score` 或浪费 `follow_up` 点击机会。

2. **链式续探与短名单指令中优先未到达跨模块入口（`android_runtime.py`、`goal_selection.py`）**
   - 在 `select(..., chain=True)` 中，将 `unreached_navigation` 与 `coverage_score > 0`、`first_entry`、`low_visit_cluster` 一并纳入合格池（仍强制 `route_actions <= 3` 并排除 `stale_ephemeral_anchor`、`anchor_missing_state`、`dismiss_action`、`scroll_only`）。
   - 若合格链式候选中存在具备 `coverage_score > 0`、`first_entry` 或 `unreached_navigation` 的跨模块/高价值入口，则优先收敛至该高价值集合，仅当均不存在时再回退到纯 `low_visit_cluster` 局部动作。
   - 在 `ModelGoalSelector.choose_guidance` 指令中明确要求：当短名单中不存在正 `coverage_score` 候选时，`unreached_navigation`（通往未充分探索模块的原生导航入口）应优先于 `low_visit_cluster` 局部控件，即使后者的数值型 `exploration_priority` 更低（例如因曾有局部历史未转移导致导航入口为 `3`）。

## 新解锁子树的链式保护与显露控件后续探索

针对真实诊断暴露的“刚进入低访问子树即被链式续探切换走”以及“无文字锚点视图打开目标判 `PASS` 后未接力探索新显露控件”两类共性行为，继续在 MAESTRO §3.2 指导层扩展以下两条通用契约（不改动 §3.1 原始探索底座，无 App 特化）：

1. **新解锁低访问子树的链式保护（`android_runtime.py`）**
   - 在 `AndroidMaestroRuntime._destination_has_fresh_work(current, page, stagnant, clusters)` 中定位当前设备状态 `current` 所属页面簇（按对象标识或 `state_str` 匹配 `clusters` / `self.utg.clusters`）；若所属簇 ID `cid` 不在 `stagnant` 中、记录状态数满足 `cluster_state_counts(self.utg, clusters).get(cid, 0) <= 3`，且实时页面通过 `live_follow_up_actions(current, page, self.utg, self._attempted_follow_ups)` 仍存在未尝试的可点击控件，则认定当前处于“新解锁且尚有实时未探索工作”的子树中。
   - 在 `select(..., chain=True)` 中，当 `_destination_has_fresh_work(...)` 为真时，链式候选仅保留当前页面本地可执行的动作（`summaries[c.candidate_id]['route_actions'] == 0`）；若无本地候选，则记录 `window_chain_skipped(reason='fresh_destination_preserved')` 并返回 `None`，让原探索继续消化刚打开的子树。若当前状态位于高访问簇（`> 3` 状态）、滞留簇、未入簇或已无实时未尝试点击控件，链式续探保持原有逻辑。

2. **新显露控件优先排序与无文字 `unsupported` `PASS` 目标接力（`guidance_follow_up.py`、`android_runtime.py`）**
   - `live_follow_up_actions(..., prefer_new_from_resource_ids=None)` 支持传入前置页面的 `resource_id` 集合，存在该参数时将本步新显露的控件（`action.resource_id` 不在前置集合中）排在原页面已存在控件之前，并保持组内按 `resource_id` 字典序排序。
   - `_finish_goal` 保留既有 `navigation`（含 `is_navigation_function`、`open_view`、`tutorial_list`）的 `follow_up` 触发条件，并在第 1 步传入 `prefer_new_from_resource_ids=previous_resources`（前置页 `self.before` 的 `resource_id` 集合），使弹出菜单或局部面板中刚露出的入口优先于背景工具栏按钮。
   - 紧凑引导模式下，当单一单击的 `unsupported` 目标（如无文本的展开菜单按钮）经 `GoalAgent` 等验收判 `PASS`、页面 `page.state_id != self.before.state_id` 时，也触发 `_start_follow_up(...)` 并以 `exclude_resource_ids = previous_resources | ({anchor} if anchor else set())` 限定只点击本步新显露的安全业务控件；若该控件进一步打开可编辑表单，则由已有反应式表单闭环自动接力。

## 前置容器创建优先、失真零分候选解封与工具栏多步表单闭环

围绕“前置容器实体未落库导致记录/日程表单全部被拦截、§3.1 将未闭环功能过早标零、工具栏表单缺显式取消按钮且保存后缺确定性验收，以及 `select/choose` 打开独立选择器页误收尾 `UNKNOWN`”四类通用问题，严格在 MAESTRO §3.2 指导层新增以下四项通用契约（不改动 §3.1 原始探索底座，无 App 特化）：

1. **全量候选池解封失真零分功能（`android_bridge.py`）**
   - §3.1 `StateCluster` 会在任意单次裸点击后立即将对应功能的 `importance` 清零，导致尚未提交的多步表单（如 `save category` / `create category`）被误判为已测功能。
   - 保持 `read_candidate_pool(..., include_all_clusters=False)` 与原版逻辑完全一致。当 `include_all_clusters=True` 时，统一通过 `cluster_function_names(cluster, ignore_importance=True)` 读取全量候选（`importance > 0` 仍按降序排在最前，随后附带 `importance == 0` 功能），并将默认 `per_cluster_limit` 从 `5` 放宽至 `10`（显式传入时按参数生效），交由 MAESTRO 自身的 `GuidanceEvidence`、`_verified_functions`、`_HISTORICAL_NAVIGATION_NOOP` 与 `stale_ephemeral_anchor` 控制过滤与排序。

2. **前置容器创建与未提交表单提交候补机制（`creation_workflow.py`、`guidance_evidence.py`、`android_runtime.py`、`goal_selection.py`）**
   - `creation_workflow.py` 新增通用结构容器判定 `is_container_entity(entity)`（覆盖 `category`、`folder`、`project`、`notebook`、`list`、`group`、`account`、`tag`、`collection`、`workspace` 及 `_ENTITIES` 对应中文实体名）以及开放表单提交判定 `form_submit_entity(function, widgets, target_widget_id)`（识别 `save/submit/confirm/create/add` + `<entity>` 的非负提交控件，且所在页面存在未遮挡非搜索可编辑 `TEXT` 控件）。
   - `AndroidMaestroRuntime` 维护已成功落库实体的 `self._verified_entities: set[str]`。在 `_rank_guidance` 中为候选摘要标注 `open_form_submit`、`unverified_creation`（所属实体未在 `_verified_entities`、且非降权/消极/仅滚动/过期/缺失状态）与 `container_creation`（`unverified_creation` 且满足 `is_container_entity`）。
   - 在 `guidance_shortlist`（`guidance_evidence.py`）中，当存在正 `coverage_score` 候选且 `ranked` 中存在尚未进入 `observed` 的 `unverified_creation` / `open_form_submit` 候选时，保留至多 `min(2, max(0, limit - 2))` 个槽位按 `(anchor_missing_state, anchor_missing_cluster, not container_creation, not open_form_submit, not current_page, route_actions, source_rank)` 选入最优创建/提交候选；同时将该两类候选纳入 `select(..., chain=True)` 的合格池与 `high_impact` 集合（仍遵守 `route_actions <= 3`）。
   - `ModelGoalSelector.choose_guidance` 指令补充说明：当对应实体尚未验证落库时，优先考虑 `container_creation` 与 `open_form_submit` 以打通前置容器依赖。

3. **工具栏表单、复合提交 ID 与多步表单确定性闭环验收（`creation_workflow.py`、`reactive_form.py`、`android_runtime.py`）**
   - `CreationForm.cancel` 允许为 `Optional[WidgetSnapshot] = None`；`_CANCEL` 扩展至 `{'cancel', '取消', 'navigate up', 'back', '转到上一层级', '返回'}`，`len(cancels) == 0` 记为 `None`、`len(cancels) == 1` 正常冻结、`len(cancels) > 1` 仍报错；`_creation_form` 采集输入控件时排除搜索/筛选框后要求 `len(fields) == 1`。
   - `reactive_form._is_submit_control` 在无可见文本且无负向词时，允许资源 ID 词元集合与 `_SUBMIT` 有交集（例如 `apply_button`、`save_button`、`action_done`）即识别为提交控件。
   - 紧凑模式下：当 `begin_creation` 因字段布局不符合单框模板抛出 `ValueError` 时，在 `_finish_goal` 自动回退至 `detect_reactive_form(self.before, page)`；同时在 `_finish_goal` 询问 `GoalAgent` 之前增加 `_assess_planned_form_submit(page, evidence)`，对 `kind == 'unsupported'`、前缀全部为确认写入的 `TEXT` 步骤且末尾点击 `_is_submit_control` 的到达期多步计划，只要表单输入框全部关闭且界面可见任意非空确认文本即确定性判 `PASS`（并登记实体至 `_verified_entities`）。

4. **`select/choose` 打开独立选择器页的 `GoalAgent` 与 `follow_up` 回退（`android_runtime.py`）**
   - 紧凑模式下 `_supports_goal_agent()` 允许非导航的 `contract.kind == 'target_selected'` 保留前后观测。当确定性 `evaluate_goal` 对该目标判 `UNKNOWN`、页面确实发生切换且原 `target_widget_id` 已不在新页面上（说明点击打开了独立选择器页面而非同按钮置 `selected`）时，自动回退 `_ask_goal_agent` 裁决，并在判 `PASS` 后沿用新显露控件规则启动 `_start_follow_up`。

## 跨应用重启不可达簇记忆、当前页零跳入口保底与回退跳过降权

围绕 Wikipedia 与 Fing 跨应用诊断共同暴露的三类通用机制缺陷——“带一次性引导流的应用在冷启动跳过后导致早期簇永久不可达、高历史分回退/跳过引导动作长期挤占短名单并掩盖当前页 0 跳业务入口、`utg_paths_exhausted` 重试仍不断挑选高历史分远程路径直至触发三目标零下发停轮”，继续严格限定在 MAESTRO §3.2 多 Agent 指导层新增以下三项通用契约（不改动 §3.1 原始探索底座，无 App 特化）：

1. **纯回退与一次性跳过/延后引导的通用降权（`guidance_evidence.py`）**
   - `dismiss_action(function, resource_id)` 在既有取消/拒绝前缀与负向按钮 `resource_id` 基础上，通用扩展识别：
     - 纯回退/向上返回描述：`^(?:(?:go|navigate|return|move)\s+back\b|(?:back|return)\s+to\s+previous\b|navigate\s+up\b|返回上一[级层]?|返回$|转到上一层级)`（忽略大小写）；
     - 一次性引导跳过/延后确认描述：`^(?:skip\s+(?:onboarding|tutorial|intro|welcome|sign[\s-]?in|login|setup)\b|defer\b|continue\s+without\b|not\s+now\b|maybe\s+later\b|i['’]?ll\s+think\s+about\s+it\b|stay\s+logged\s+in\b|跳过|稍后再说|暂不)`（忽略大小写）；
     - 资源 ID 归一化名（`_control_name`）精确匹配 `navigate up`、`back button` 或 `skip button`。
   - 保持现有负面语义词隔离（`filter closed items`、`open dismiss settings`、`ignorelist open`、普通业务入口如 `navigate to Tools` 均仍为 `False`）。
   - `guidance_shortlist` 划分高分观测集 `observed` 时仅纳入 `s['coverage_score'] > 0 and not s.get('dismiss_action') and not s.get('route_failed_cluster')`，避免高历史分的回退/跳过/已失效路径候选挤掉未验证业务候选。

2. **跨窗口 `utg_paths_exhausted` 重启不可达簇记忆（`android_runtime.py`、`guidance_evidence.py`）**
   - `AndroidMaestroRuntime` 维护跨低增长窗口的 `self._route_failed_clusters: dict[str, int]`，当 `block_navigation('utg_paths_exhausted')` 触发且目标尚未下发动作、且该簇在 UTG 中存在已记录状态（`count > 0`）时，记录 `candidate.target_cluster_id` 当时已采集的状态数。
   - `_rank_guidance` 标注 `route_failed_cluster = bool(not present and failed_count is not None and cluster_counts.get(candidate.target_cluster_id, 0) <= failed_count)`：只要该簇处于非实时页面（`not present`）且 UTG 未新增该簇状态，同簇其他一次性引导候选均视为 `deprioritized`（`priority=5`、`coverage_score=0`），并在 `select(..., chain=True)` 中直接排除、在 `_shortlist_tier` 中沉至最低失效层级（与 `anchor_missing_state`、`stale_ephemeral_anchor` 同级）；一旦后续探索自然重新进入该簇（状态数增加）或目标控件就出现在当前实时页面上（`present=True`），自动解除降权。

3. **当前页 0 跳未尝试入口保底与 `utg_paths_exhausted` 重试当前页优先（`guidance_evidence.py`、`android_runtime.py`、`goal_selection.py`）**
   - `_comparison_candidate(ranked, observed)` 排除 `dismiss_action`、`route_failed_cluster` 与 `scroll_only` 候选，并在排序元组中将 `not (bool(summary.get('current_page')) and summary.get('anchor_history') == 'untried')` 置于远程多步候选之前。
   - 在 `guidance_shortlist(..., prefer_current_page: bool = False)` 中：当存在 `observed` 且 `limit > 1`，若 `observed`、`creation_slots` 与 `reserved` 均尚未包含可直点的当前页未尝试业务入口（`current_page=True`、`anchor_history == 'untried'`、且非 `dismiss_action` / `scroll_only` / `goal_verified` / `route_failed_cluster`），额外保底预留 1 个槽位选出最优实时直达入口（即使当前页面簇位于 `stagnant_clusters` 中，也保证不丢失本页可直达的底部 Tab 或子功能入口）。
   - 当 `android_runtime.select` 因 `retry_reason == 'utg_paths_exhausted'` 触发重试时，向 `guidance_shortlist` 传入 `prefer_current_page=True`，使可执行的 `current_page=True`（`route_actions == 0`）候选在非失效/非降权层中优先于需跨页导航的 `route_actions > 0` 候选。
   - `ModelGoalSelector.choose_guidance` 指令补充一条约束：当列表存在可执行的非降权业务入口（特别是 `current_page: true` 的 `untried` 入口）时，避免选择 `dismiss_action` 与 `route_failed_cluster` 候选。

## 复合容器锚点解封、选中态翻转验收与多目标深层窗口接力（Phase 4）

围绕 TimePlanner、Wikipedia 与 Fing 三款应用 1 小时真机诊断 Trace 共同暴露的七类通用 §3.2 瓶颈——“无自文本可点击容器与列表行同构控件在桥接层发生身份碰撞丢失（`unbound_target` 占 6.7%～29.0%）、Material 导航 Tab 点击选中后由可点击控件变为只读 `selected=True` 静态文本引发 `target_selected` 误判 `UNKNOWN`、目的地 `follow_up` 拒收共享/无 `resource_id` 的具名列表项且误点清空/重置控件、低增长单次窗口因单次失败重试锁与 `MAX_WINDOW_GOALS=2` 浪费逾 80% 预算、消极回退/跳过/死路线候选在 `observed` 为空时仍挤占短名单、标签创建渲染前缀 `#` 导致创建落库匹配失败，以及 `ModelGoalOracle` 偶发 `ResponseFormatError` 无单次重试”——继续严格限定在 MAESTRO §3.2 多 Agent 指导层新增以下七项通用契约（不改动 §3.1 原始探索底座，无 App 特化）：

1. **复合容器子文本继承与行上下文消歧（`android_bridge.py`）**
   - `_visible_rows` 读取非 `editable` 可见控件标签时：当控件自身 `text` 与 `content_description` 均为空时，前序遍历其可见子孙节点以收集至多 3 段非空短文本（遇到独立可交互子节点 `clickable`、`checkable` 或 `editable` 时停止向该分支继续下探，避免吞并嵌套独立按钮文案），以空格连接并截断至 120 字符作为控件观测 `label` 与 `identity_label`（有自身 `text` 或 `content_description` 的既有控件逻辑保持 100% 不变，确保原 `widget_id` 完全兼容）。
   - 在 `_widget_bindings` 中，若原本具备合法交互动作（`bool(actions)`）的控件按基础标识 `identifier` 仍出现 `counts[identifier] > 1` 碰撞（例如重复列表行内无文本 `Switch`、编辑按钮或图标按钮），沿 `parent` 向上提取最近外层容器上下文特征（首个非空祖先/祖先内唯一非空 `resource_id`、`content_description` 或首个静态子文本），追加到上下文相关二次哈希 `[identifier, context_parts]`；当且仅当该二次标识在当前页面全部可见行内严格唯一时保留控件原 `kind` 与 `actions`，否则仍维持既有的降级逻辑（附加 `-N` 后缀、转为 `kind="label", actions=()`），保证无歧义与全路径一致性（`snapshot_from_device`、候选池及 `bind_event` 共享同一绑定函数）。

2. **Material 选中态 `button -> label` 翻转验收与导航到达期 `GoalAgent` 回退（`goal_oracle.py`、`android_runtime.py`）**
   - `goal_oracle._selected_target(contract, after)` 在 `contract.widget_type in {'button', 'clickable'}` 且新页面同 `widget_id` 控件的 `resource_id` 与 `text` 保持完全一致、`selected is True or checked is True` 时，允许目标 `widget_type` 合法落入 `{'button', 'clickable', 'label'}`（Android Material Tab / 分段控件选中后常见为 `selected=True, clickable=False`），同时继续拒绝 `input` 等异构类型。
   - `android_runtime._supports_goal_agent` 与 `_finish_goal` 在紧凑引导模式（`self._guidance_budget is not None`）下对 `contract.kind == 'target_selected'` 放开 `not is_navigation_function` 限制，保留动作前后的 `GoalObservation`。当确定性 `evaluate_goal` 返回 `UNKNOWN`、页面确已切换（`self.before is not None and page.state_id != self.before.state_id`）且原锚点未在原位达成选中态（例如弹窗式/溢出菜单导航项点击后打开新界面、原菜单项消失）时，自动回退 `_ask_goal_agent` 进行语义验收，避免真实到达却阻断后续 `follow_up` 与 `window_chain`。

3. **共享/空 `resource_id` 具名列表项 `follow_up` 解封、清空控件过滤与三级接力（`guidance_evidence.py`、`guidance_follow_up.py`）**
   - `guidance_follow_up._COMMIT_CONTROL` 在既有保存/提交/确认/删除等危险动词基础上，补充 `clear|reset|清除|清空`，避免 `follow_up` 在筛选或结果列表页误点清空查询/清除历史控件导致刚打开的内容状态回退。
   - `guidance_follow_up.live_click_identity` 与 `guidance_evidence._destination_actions`：保留全页唯一 `package:id/...` 控件的原 `_family_action` 匹配通道；同时当可点击控件（属于当前被测应用包，非输入遮挡、非已选中、非家具与消极/提交控件）在当前 `PageSnapshot` 中拥有不带 `-N` 碰撞后缀的唯一 `widget_id` 且具备非空非泛化业务文本（`not label` 且无独立包名全页唯一 ID 的除外）时，允许为其派生带归一化标签的身份签名 `('labeled', activity, structure_str, resource_id or '', view_class, ActionKind.CLICK, normalized_label)`，并在 `previously_attempted` 中同时检查原 `_family_action` 与历史边被点视图（含自文本与子孙文本）对应的标签身份，防止对同一业务列表项重复点击；`_destination_actions` 以 `f"{resource or 'nores'}#{widget.widget_id}"` 区分同 `resource_id` 的不同具名结果项。
   - `MAX_FOLLOW_UP_STEPS` 由 `2` 提升至 `3`，支持“主入口 -> 展开/列表页 -> 子详情 -> 表单闭环”的三级连贯探索。

4. **多目标深层窗口接力（`MAX_WINDOW_GOALS = 2`）、可重入等待锁与全重试当前页优先（`android_runtime.py`）**
   - `MAX_WINDOW_GOALS` 收敛保持为 `2`（经 Phase 4.3 验证，第 3 个接力目标易在 Tab 主页或弹窗簇引发无谓切屏并挤压后续深度探索）。
   - 用 `self._window_chain_pending: bool` 替换原一次性互斥锁 `_window_chain_used`：在窗口内未调用 `select(..., chain=True)` 消费前禁止重入连领 `claim_window_chain()`；`select(..., chain=True)` 触发时复位 `_window_chain_pending = False`；并在 Phase 4.3 中恢复 `not self._guidance_retry_used` 约束，避免失败重试恢复目的地后立即被二次切走。
   - `android_runtime.select(..., retry=True)` 时统一对 `guidance_shortlist` 传入 `prefer_current_page=True`，不再仅限 `utg_paths_exhausted`（覆盖 `goal_anchor_missing` 与 `selection_failed` 重试）。

5. **短名单主动隔离死簇候选、降权导航型回退与 `dismiss_action` 词表补齐（`guidance_evidence.py`、`android_runtime.py`）**
   - `guidance_evidence._DISMISS_ACTION` 补充识别一次性账号保留与延后确认、向上回退等通用表达：`stay\s+(?:logged|signed)\s+in\b`、`consider\s+it\s+later\b`、`remind\s+me\s+later\b`、`(?:back|return|navigate)\s+to\s+previous\b`。
   - `_rank_guidance` 确保任何命中 `is_dismiss` 的候选（含 `"navigate to previous page"` 等导航前缀回退动作）均固定获得 `coverage_score=0`、`first_entry=False` 与 `unreached_navigation=False`，既不进入高分观察池，也不得抢占首选路由或孤岛脱困槽位。
   - `guidance_shortlist` 在存在健康业务候选时直接预过滤 `route_failed_cluster=True` 的死簇候选；而 `dismiss_action=True` 在真实大候选池下会被 `_shortlist_tier` 沉至末尾并自然挤出 `limit=5` 前排，同时在名额未满的兜底情形下保留在末尾，保持向后兼容。

6. **标签装饰符前缀与计数后缀容错的创建落库验证（`creation_workflow.py`、`reactive_form.py`、`android_runtime.py`）**
   - 在 `creation_workflow.py` 新增通用辅助判定 `matches_confirmed_entry(observed_text, expected_value, prior_texts=())`：要求 `observed_text.strip()` 非空、不属于 `prior_texts`，且经以下任一严格边界等价变换后精确等于 `expected_value.strip()`：(a) 原样相等；(b) 剥离前导标签/项目符号装饰字符（`lstrip('#@•·*-–— \t')`）；(c) 剥离尾部括号纯数字计数（`re.sub(r'\s*[\(\[（【]\d+[\)\]）】]\s*$', '', text)`）。`creation_workflow.assess_creation`、`reactive_form.assess_reactive_form` 与 `android_runtime._assess_planned_form_submit` 统一复用该判定。

7. **`ModelGoalOracle` 响应格式异常单次重试（`android_runtime.py`）**
   - `_request_goal_verdict` 在紧凑引导模式下，当 `self.goal_agent.assess(...)` 抛出 `ResponseFormatError` 且 `self.state.budget.model_calls_left > 0` 时，同样执行单次消费预算重试并写入 `Oracle` 事件 `goal_verdict_format_retry`（与既有的 `goal_verdict_timeout_retry` 对称）。

### Phase 4.1 增补契约：冷启动一次性前缀图可达性剪枝、复合跳过词表补齐与重试当前页直达强约束

针对 Fing 首轮诊断（`fing-diagnostic-20261129T155710Z`）暴露的“首次冷启动单向引导前缀可被从 `first_state` 计算的 `maestro_route_costs` 命中、重启直达主界面后全前缀多簇连续 `utg_paths_exhausted` 停轮”问题，补充三项通用契约：

1. **重启落点图可达性剪枝（`guidance_evidence.py`、`android_runtime.py`）**
   - 当 `block_navigation('utg_paths_exhausted')` 触发且尚未下发目标动作时，记录 `landing = getattr(self.utg, 'last_state', None)`；若 `self._belongs(landing)` 且 `getattr(landing, 'state_str', None)` 非空，则记入 `self._restart_landing_states: set[str]`。
   - `guidance_evidence.py` 新增 `post_restart_unreachable_states(utg, restart_landing_states, package_name, clusters=None) -> frozenset[str]`：仅当 `restart_landing_states` 非空且 `isinstance(getattr(utg, 'G', None), nx.DiGraph)`（节点数 `>= 3`）时，在应用内诱导子图 `G_app`（`_package_name(node_state) == package_name`）上取所有重启落点及所属 `StateCluster` 全部应用内状态作为种子集 `seeds`。仅当 `seeds` 在 `G_app` 内至少有 1 条出边时执行多源正向可达遍历，返回 `G_app` 中无法从 `seeds` 到达的所有状态 `state_str` 集合。
   - 在 `android_runtime._rank_guidance` 中，若候选 `not present` 且其源状态 `source.state.state_str in unreachable_states`，统一标记 `route_failed_cluster = True`（同步使 `deprioritized = True`、`priority = 5`、`coverage_score = 0`、`low_visit_cluster = False`），由 `guidance_shortlist` 隔离并于后续重新打通路径时自动恢复。

2. **复合跳过与延后词表补齐（`guidance_evidence.py`）**
   - `_DISMISS_ACTION` 将 `skip` 规则扩展至 `skip(?:\s*$|(?:\s+(?:or|and|for\s+now|this(?:\s+step)?|onboarding|tutorial|intro|welcome|sign[\s-]?in|log[\s-]?in|setup|account|registration|profile|verification|permission))\b)`，并新增 `\bconsider\b[^.;]{0,32}\blater\b`，通用拦截 `"skip or consider account creation later"` 等复合延后/跳过引导入口（不误伤 `"skip forward"` / `"skip track"`）。

3. **引导重试阶段 `choose_guidance` 当前页直达强约束（`goal_selection.py`、`android_runtime.py`）**
   - `ModelGoalSelector.choose_guidance(..., prefer_current_page: bool = False)` 在 `prefer_current_page=True`（由 `android_runtime._choose_guidance` 于 `retry=True` 传入）时，在请求载荷附加 `'prefer_current_page': True` 并在 `instruction` 中强制要求：当候选中存在 `current_page` 为真（`route_actions` 为 0）且非 `dismiss_action`、非 `scroll_only` 的可执行入口时，必须优先选择该当前页直达入口，规避再次重放远程历史路径失败。

### Phase 4.2 增补契约：瞬态空无障碍树重采样修复与只读无观测动作防误停（`guidance_follow_up.py`、`android_runtime.py`）

针对 Fing 第二轮诊断（`fing-diagnostic-20261129T171958Z`）暴露的“点击相机/WebView 等瞬态页面触发 `RUNTIME_NO_GUI_OBSERVATION`（`event_log.to_state is None`），导致原生 `EventLog.save2dir()` 将 `events/event_<tag>.json` 截断为 0 字节、且只读 `follow_up` 单击触发 `uncertain_write=True` 提前中止余下 ~42 分钟 1 小时实验”的问题，严格限定在 §3.2 增补两项通用契约：

1. **瞬态 `to_state=None` 有界重采样与原生 `EventLog` 修复（`android_runtime.py`）**
   - 定义 `MAX_TO_STATE_RECAPTURES = 2` 与默认 `TO_STATE_RECAPTURE_DELAY_SECONDS = 0.5`（实例属性 `_to_state_recapture_delay` 便于测试覆写）。当 `event_log is not None`、`event_log.dispatched` 为真且 `event_log.to_state is None` 时，若 `event_log.device` 提供可调用 `get_current_state`，执行至多 `MAX_TO_STATE_RECAPTURES` 次只读重采样（每次尝试前按 `_to_state_recapture_delay > 0` 等待；异常捕获不外抛以免触发 `execution callback failed`）。
   - 一旦重采样得到非空 `fresh` 状态，回填 `event_log.to_state = fresh`，按需调用 `event_log.save2dir()` 与 `event_log.save_views()` 修复先前因 `to_state=None` 截断为空的 `events/event_<tag>.json`，并写入 `InputManager: to_state_recaptured`（`action_id`、`attempt`、`state_id`）审计事件，随后按常规 `OBSERVED` / 外部 Activity 核验流程继续。

2. **持久 `to_state=None` 下只读动作与写入/提交动作的分级停轮保护（`guidance_follow_up.py`、`android_runtime.py`）**
   - 在 `guidance_follow_up.py` 导出 `is_commit_control(widget, label='')`（复用 `_COMMIT_CONTROL` 与 `_control_name` 规则），并由 `live_click_identity` 直接复用。
   - 当重采样后 `device_state` 仍为 `None`（`record.execution_status == 'EXECUTION_UNKNOWN'`）时：若处于 `self._active_follow_up is not None`，**或**处于紧凑引导模式（`self._guidance_budget is not None`）下的纯只读非提交动作（`action.kind not in {ActionKind.TEXT, ActionKind.ENTER}`，无 `creation_progress` / `reactive_form_progress` / `_reactive_form_parent_goal_id`，`state.subgoals` 不含 `text:` / `generate:`，且 `self.before` 上目标控件存在、非 `editable`、不命中 `_is_submit_control` 与 `is_commit_control`），则保持 `execution_record` 为诚实的 `EXECUTION_UNKNOWN`，照常记入已尝试集合或标注簇函数已试，并以 `'UNKNOWN'`（`'Post-action UI observation unavailable after read-only action'`）正常收尾当前 `follow_up` 或主目标，**不置 `self.uncertain_write = True`**，交由原生策略 `Current State is None -> sleep(5) + BACK` 恢复界面后继续探索或窗口续链。
   - 反之，凡属 `event_log is None`、`device_state is not None` 但原生 `EventLog` 缺失/不匹配或无有效 `foreground_activity`、非紧凑独立模式，或任何文本输入/回车/创建/反应式表单/提交/删除/清空/重置类控件动作，仍严格置 `self.uncertain_write = True` 触发停轮保护。
   - `InputManager: execution_record` 随 `record` 与 `evidence_ref` 显式输出 `uncertain_write: bool`（即 `self.uncertain_write`），使 Trace 消费端与诊断停轮规则（`outputs/timeplanner_stop_rules.py`）能够区分可恢复只读无观测（`EXECUTION_UNKNOWN` 且 `uncertain_write=False`）与真正存在写入/提交/证据风险的未知发送（`EXECUTION_UNKNOWN` 且 `uncertain_write=True`）。

### Phase 4.3 增补契约：后续点击前置控件隔离与唯一 ID 优先、重启可达种子集校准、窗口续链收敛与容器创建优先（`guidance_follow_up.py`、`guidance_evidence.py`、`goal_selection.py`、`android_runtime.py`）

针对 TimePlanner（`timeplanner-phase4-20261129T201410Z`：`3,232` vs 先前 `3,546`）揭示的四类通用机制退化，严格限定在 §3.2 增补四项通用契约：

1. **后续探索新显露/具名资源控件优先与多步前置控件全集隔离（`guidance_follow_up.py`、`guidance_evidence.py`、`android_runtime.py`）**
   - `live_follow_up_actions` 新增 `prefer_new_from_widget_ids=None` 参数，与 `prefer_new_from_resource_ids` 协同识别前置页面已存在的 `widget_id` / `resource_id` 集合：排序键先将新增显露控件（两者均未命中）置于前面，再排具有非空 `resource_id` 的独立业务控件，避免无 `resource_id` 背景 `TabLayout` 标签因字典序靠前抢占刚展开菜单项（如 `fab_act_log`）。
   - `guidance_evidence._remaining_actions` 在聚合历史同构终点页的剩余可执行动作时，使用 `(not bool(action.resource_id), action.resource_id, action.label.casefold(), action.widget_id)` 排序，确保具名控件（如 `fab_expand_menu_button`）在历史 `follow_up_options` 中亦不被空 `resource_id` 标签抢占前位。
   - `_on_event_result` 发起第 2+ 步 `follow_up` 时同步传入 `exclude_widget_ids={widget.widget_id for widget in prior_page.widgets}`，与 `exclude_resource_ids=previous_resources` 一并隔离前置页面已有控件；`_finish_goal` 在 `single_revealed_click` 传入 `exclude_widget_ids` 并在 `navigation` 传入 `prefer_new_from_widget_ids`。

2. **重启落点图可达性种子集校准（`guidance_evidence.py`、`android_runtime.py`）**
   - 新增 `_post_cold_start_landings(utg, package_name)` 从 `utg.transitions` 中提取第 2 次及之后 `am start`（应用冷启动后重启）进入被测应用的落地状态 `state_str`。
   - `post_restart_unreachable_states(utg, restart_landing_states, package_name, clusters=None, *, current_state_str=None)` 将 `restart_landing_states` 与 `_post_cold_start_landings(utg, package_name)`（以及合法在测 `current_state_str`）合并作为可达种子源，再按所属簇成员扩展后执行正向可达遍历，防止偶发落在叶子页（如 `Cluster 13`）的 `utg_paths_exhausted` 误将主界面/核心创建簇整片标为不可达。

3. **窗口续链收敛：上限回归 `2`、重试后保留恢复现场、屏蔽滞留簇局部动作（`android_runtime.py`）**
   - `MAX_WINDOW_GOALS = 2`，且 `claim_window_chain()` 恢复 `not self._guidance_retry_used`，保证靠重试刚切回的目标页直接交由探索策略深挖。
   - `select(..., chain=True)` 过滤非导航类的 `in_stagnant_cluster=True` 局部候选（`not (summary['in_stagnant_cluster'] and not is_navigation_function(candidate.function))`），杜绝续链在同一滞留弹窗内反复切换局部控件。

4. **常规低增长窗口中容器创建与开窗提交表单排前（`guidance_evidence.py`、`goal_selection.py`）**
   - `_shortlist_tier` 在非重试模式（`not prefer_current_page`）下，紧随常规基础过滤层级之后优先排序 `container_creation=True` 或 `open_form_submit=True` 候选，使其稳定处于 `limit=5` 短名单前排而非末席；`prefer_current_page=True` 仍保持当前页直达最高优先。
   - `ModelGoalSelector.choose_guidance` 强化提示：当非重试窗口存在可达且未验证的 `container_creation` 或 `open_form_submit` 时，应优先选择该创建/提交入口（即使其 `exploration_priority` 较大或 `coverage_score` 为 `0`），打破主界面导航循环并打通深层数据流。

5. **UTG 路径耗尽的源锚点跨窗口不可达记忆（`android_runtime.py`、`Phase 4.3b`）**
   - 仅依赖 1 个窗口长度的 `_recent_failed_guidance_routes` 与 cluster 级 `_route_failed_clusters` 不足：当同簇新增其他状态使 cluster 状态数增长时，`utg.G` 中某具体失联源状态 `origin_state_str` 可能仍未获得任何新入边。
   - `AndroidRuntime` 新增 `self._route_failed_origins: dict[tuple[str, str], int]`：在 `block_navigation` 因 `utg_paths_exhausted` 阻塞时记录 `candidate_origin(self.candidate) -> utg.G.in_degree(origin[0])`；后续窗口在 `_rank_guidance` 中，只要 `not present` 且 `origin` 在 `utg.G` 中的入度未严格增加（`current_in_degree <= recorded_in_degree`），该起源持续标记 `route_failed_cluster=True`，直到其源状态在 UTG 中获得新入边或直接回到当前页（`present=True`）。

### Phase 4.4 增补契约：冷启动着陆迁移的前置不可达剪枝、跨簇单例导航验收共享、未达顶级导航优先与重试后双目标续链（`guidance_evidence.py`、`android_runtime.py`、`goal_selection.py`）

针对 TimePlanner（`225300Z`：`3,178` vs `101000Z`：`3,546`）以及 Wikipedia / Fing 历史 Trace 揭示的四项共性短板，在 §3.2 新增并对齐四项通用契约：

1. **冷启动着陆迁移的前置不可达激活与被替代初启分支简单路径剪枝（`guidance_evidence.py`）**
   - `_cold_start_landings(utg, package_name)` 返回 `(initial_landings, later_landings)`，分别记录首发着陆与后续冷启动着陆状态（`_post_cold_start_landings` 保留兼容封装返回 `tuple(later_landings)`）。
   - `post_restart_unreachable_states` 只要检测到非空 `restart_landing_states` 或非空 `later_landings` 即激活可达性分析，不再在首个低增长窗口因 `restart_landing_states` 为空而直接早退。
   - 当某簇同时包含已被后续冷启动替代的初始着陆态（`superseded_initial = initial_landings - landing_ids`）与后续着陆态时，不再将该簇整体并入 `seeds`；且对初步可达集额外校验从 `utg.first_state` 出发的 `cutoff=10` 简单路径（前 `101` 条，与 DroidBot `utg.generate_paths` 保持一致）：若最短路径与这 `101` 条简单路径均未经过 `seeds`，则从 `reachable` 剔除，提前隔离冷启动前死分支（如一次性引导创建页）。

2. **跨簇双语单例导航验收共享与短名单单例去重、未探索动作数破平（`android_runtime.py`、`guidance_evidence.py`）**
   - `AndroidRuntime` 新增 `self._verified_navigation_identities: set[tuple]`：在 `finish('PASS', ...)` 时对具名导航候选同步写入 `stable_navigation_identity(candidate.navigation_identity)`；在 `_rank_guidance` 中若候选满足 `navigation_key is not None` 且其 `stable_navigation_identity` 已验证，则标记 `verified=True`（即 `goal_verified=True`、`coverage_score=0`），阻止同一底层按钮因中英文双语摘要不同而跨簇重复回跳已探索标签页。
   - `guidance_shortlist` 维护 `nav_identities` 集合，对共享相同 `stable_navigation_identity` 的跨簇别名候选按后置去重键降序排至其他独立候选之后；同时在同分（`-coverage_score` 相等）破平时纳入 `-(summary.get('untried_destination_actions') or 0)`，优先推进未尝试后续动作更丰富的页面。

3. **滞留簇中的当前页未达顶级导航保留与引导选择优先（`guidance_evidence.py`、`goal_selection.py`、`android_runtime.py`）**
   - `_live_untried_candidate` 与 `guidance_shortlist` 在 `stagnant=True` 且存在正分已访问候选时，将当前页（`current_page=True`）尚未成功进入过目的页的 `unreached_navigation` 或 `first_entry` 纳入保底保留槽并允许置顶（`_shortlist_tier` `unreached_first` 条件放宽为 `not observed or item[1].get('current_page', False)`）；且 `if reserved is None:` 不再因单条 `creation_slots` 而屏蔽保留槽。
   - `ModelGoalSelector.choose_guidance` 新增提示：存在 `current_page=True` 且未验证的 `first_entry` 或 `unreached_navigation` 顶级导航入口时（且无未验证 `container_creation` / `open_form_submit`），应优先解锁全新子树而非重访 `navigation_success_origins > 0` 页面（并保留零正分回退句式兼容性）。
   - `select(..., chain=True)` 在 `_destination_has_fresh_work` 为真时仅保留零跳非导航入口或零跳 `first_entry` / `unreached_navigation` 入口，防止在刚解锁页面上误切回已访问底部导航标签。

4. **预导航阻塞重试后的双目标续链恢复（`android_runtime.py`）**
   - `claim_window_chain()` 移除 `or self._guidance_retry_used` 一票否决：只要当窗口尚无目标真正写入/通过后的不确定状态，且已通过目标数 `_window_goals_completed < MAX_WINDOW_GOALS`（`2`）、当前最后一项目标 `PASS` 且预算满足 `events_left >= 10` 与 `model_calls_left >= 4`，即便首目标因 `utg_paths_exhausted` / `goal_anchor_missing` 重试切换后成功，仍可续链第 2 项目标直至达到窗口上限 `2`。

## 运行和证据

在复现运行时的 Windows/API35 兼容层上叠加本分支的 MAESTRO 模块和 policy、事件发送钩子。使用复现虚拟环境和模型配置，从环境变量读取凭据。DroidBot 原入口继续传入 APK、设备、输出路径、dfs_greedy 和 androlog。复现记录的 TimePlanner 配置为 3600 秒、间隔 3 秒、事件上限 100000、窗口 80。APK/设备信息与源码哈希记录在运行 manifest。

maestro-trace.jsonl 中先关联候选与 Planner 请求，再按 action_id 关联动作提案、冻结的 Oracle 规则、InputManager 回调、EventLog JSON 和页面快照。EventLog 文件必须可解析并与前后页面匹配。Oracle 使用确定性规则；文本匹配表示指定输入字段经观察达到预期值，点击变化表示观察到 UI 效果。功能级成功仍需对应目标的语义判定。


## Phase 5 — Deep frontier exploration and backtracking

Compact guidance uses a shared window of 40 events, 16 model calls, and two replans. It can complete up to five goals and stops chaining once two goals yield no novelty. Candidate ranking favors short routes and unvisited activities, penalizes fragile replays and saturated hubs, and reserves shortlist space for healthy short routes. When the initial pool is empty or a retry lacks a useful live candidate, the runtime can activate a grounded live action without a goal-selection model call.

A verified primary goal can start a subtree frontier at its destination. The frontier explores up to three frames, with click and toggle sibling limits of six, two, and one by depth. It can also try a search, a long press, and up to two vertical scrolls per frame. It rescans revealed controls, retains queued siblings across trips, and can use a single model call to order a rich hub. Invalid or late planner replies fall back to deterministic ranking.

System `BACK` binds without a widget and still requires the prepared page to match at dispatch. The frontier uses it only after leaving a hub, stops after two no-op returns, and enforces six backtracks, 14 dispatched frontier actions, and three consecutive steps without UI change. Search can issue `ENTER` after verified text input to a focused field. A detected form can suspend exploration and resume it after a verified finish. Form input is capped at four fields and by the available event and model budgets.

The runtime keeps `follow_up_planned` and `follow_up_finished` compatible with existing trace consumers. Planning records include `frontier_depth` and `frontier_category`. Stage A passed 716 synthetic tests with 92.91% MAESTRO statement coverage. Device-level method coverage growth remains a Stage B measurement.

## Phase 6 — Coverage breakthrough, Stage A

Guidance demotes controls with generic external-exit risk, deduplicates equivalent navigation labels, and deprioritizes navigation after two dispatches or one dispatch into an exhausted hub. Restart reachability checks up to three replay paths. A singleton read-only click can bypass replay on a verified live anchor in the same activity and cluster. A compact chain can use one live frontier fallback when selection yields no eligible candidate and at least ten events remain.

The frontier keeps three frames with sibling limits of eight, three, and two, at most 18 actions and eight backtracks per subtree, and at most two vertical scrolls per frame. It samples up to two controls per repeated list family, favors structural controls, and can traverse known gateways to unexplored in-app destinations. Peer tabs re-anchor the current frame. A return to a parent can reopen a launcher once when its child still has work. Fresh observations can resume queued work after a missing read-only result, and failed follow-up forms can return control to the frontier. Visible progress indicators allow up to two settling captures.

Data requests name the exact widget and variable and describe the printable ASCII transport constraint. A rejected generation proposal gets one budgeted correction with the same validator. Stage A verifies these contracts with synthetic tests. Stage B measures method coverage growth on devices.

## Phase 6.1 — Generic coverage fixes

- Frontier discovery labels locale switchers, language rows, and other external-risk controls for diagnostics. Frontier dispatch and live fallback selection skip these controls.
- Reactive and creation forms recognize submit controls by resource-name tokens and multi-word or localized labels. Negative actions and controls flagged as external risk are excluded. Reactive forms still require exactly one eligible submit control.
- Only root-level menu, overflow, drawer, floating action, or add and create launchers can reopen once when their child has work. Sibling limits are 10, 4, and 2 by depth. Each subtree permits 20 actions and eight backtracks.
- Live snapshots mark controls as occluded when their centers fall inside a large clickable overlay in a later sibling branch. Search and editable forms suppress cross-state live navigation matching. The frontier reserves its final action at depth for BACK. An observed live fallback that finishes UNKNOWN keeps that verdict and can explore untried siblings with at least two events left.
- Guidance retries reserve up to three available slots for healthy current-page candidates or routes of at most two actions. Previously visited navigation without new follow-up evidence stays out of that reservation. Current-page candidates with positive coverage evidence can qualify for live reservation.

The offline regression suite passed all 830 tests with 93.01% MAESTRO statement coverage.

## Phase 7 — Generic coverage fixes, Stage A

1. Only interactive containers inherit descendant labels. Creation matching keeps the innermost same-label title when its bounds are contained by every duplicate, and rejects ambiguous titles. Creation and reactive forms exclude ordering, description, and other auxiliary controls from submit detection while accepting exact Add labels.
2. Guidance guards calendar-system changes, recognizes onboarding exits as dismiss actions, and filters progress indicators and unresourced relative timestamps from follow-up actions. The frontier heuristic ranks promotional controls after functional controls in the same action category.
3. Attempted primary goals that finish FAIL or UNKNOWN are excluded by verification key and candidate origin from retries and chains in the current low-growth window. Navigation dispatch caps remain part of candidate ranking.
4. A backtrack can re-anchor to the nearest matching ancestor Activity or the changed top-frame Activity. A frontier session allows at most three dynamic rescans. Prepare can recover from a same-Activity state tick if queued work or matching structure supports recovery. If a follow-up target changes before dispatch, the send is blocked and queued work can resume on the next observation.
5. Primary navigation preflight may refresh its before snapshot on a same-Activity state change. The original target must remain unique, live, unchanged, and at the same bounds. An active search or form, target occlusion, or an already-selected destination blocks recovery.
6. The shortlist reserves creation slots for container creation, open-form submission, or high-priority unverified creation. It limits repeated short-route siblings when alternatives are available and backfills observed shortlists with healthy first-entry, unreached-navigation, and high-priority structural hubs. Chains use routes of up to three actions first. With no destination work and at least 12 events left, an empty chain can consider healthy discovery or creation routes of up to ten actions. With at least ten events left, live fallback can run on up to two distinct states per window.
7. The first verified creation of a container entity clears frontier exhaustion and visit counts. It also clears runtime attempt markers for add, create, new, and floating-action launchers so they can be reconsidered under the existing live binding and UTG history checks.

## Phase 8 — Coverage breakthrough

1. Hardware `BACK` preflight checks foreground ownership and the prepared Activity before widget rebinding. A state hash change within that Activity permits dispatch unless the fresh page already matches an ancestor frontier hub by state ID or by Activity and structure. Clicks still require a live target and matching coordinates. When backtracking makes no progress, the frontier first tries a visible, unoccluded, clickable dismiss control that passes external-risk checks. Explicit dismiss labels take precedence over resource-only matches. Each control is tried once per return, and resuming a frame resets that history. Without an eligible dismiss control, the frontier retains its bounded hardware retry and termination rules. Forward exploration skips dismiss controls.
2. An evidenced external jump finishes the dispatched follow-up as `UNKNOWN` and retains its attempt history. A frontier with queued work, at least two events left, and backtrack capacity can preserve its frames for an in-app rescan up to twice per session. Generic external, social, help, invite, import, and export controls are screened from frontier dispatch. In-app details and data controls retain their existing classification. A dispatched event with a missing destination permits three recaptures with delays of 0.5, 1.0, and 1.5 seconds by default. The separate progress-indicator settling path still permits two recaptures.
3. Entity confirmation uses Unicode case folding for exact values and the existing tag-prefix and count-suffix variants. A case-only change to a previously observed label cannot establish creation. Text verification and reactive forms prefer the original widget ID and can recover a resource-less editable field from a unique match at its original bounds. Reactive forms keep confirmed values tied to the original fields, require live controls before submission, and check that tracked fields disappear before declaring closure. Password, verification, and account-authentication signals exclude reactive forms. Ordinary local forms still require one eligible submit control. Frontier-triggered reactive forms are attempted once per Activity and submit identity in a runtime instance.
4. Extended window chaining retains its existing relevance and safety filters. Routes up to five actions can qualify directly. Routes of six to ten actions also require a structural hub and either first entry or unreached navigation. Hub classification recognizes top-level navigation and excludes leaf setting actions and bare preference prefixes. Frontier fallback identifies trial, subscription, and authentication controls using both the resource name and label. It ranks them after ordinary in-app actions. The frontier planner defaults to an eight-second timeout.
5. The frontier retains sibling limits of 10, 4, and 2 by depth, a 20-action limit, and its existing backtrack, navigation dispatch, and shortlist bounds. Phase 8 changes are confined to the six MAESTRO modules specified by the handoff.

## Phase 9 — High-impact coverage fixes

1. When a dispatched action has no destination after recapture, a submit-like control counts as a possible write only on a page with a non-search editable text field. Commit controls, editable targets, and active write workflows retain their write safeguards. Read-only actions keep the existing missing-observation recovery.
2. Optional model ordering uses a 15-second timeout and runs only for depth-zero hubs with more distinct actionable widgets than the root sibling limit and at least two model calls available. A backend exception consumes the call, preserves the heuristic order, and pauses optional ordering for the rest of the current guidance window or until a valid core goal choice or arrival plan succeeds. Child frames use heuristic ordering.
3. When BACK changes the page without returning to a known hub, a distinct intermediate page within the app can trigger another BACK, up to two additional steps per return. The existing event and backtrack limits still apply. Returning to a frame resets the intermediate-step counter and dismiss history. An unchanged page uses the existing dismiss fallback and no-progress rules.
4. A frontier-eligible primary goal that finishes `UNKNOWN` can explore a changed in-app page in a different Activity when at least two events remain. It keeps the original verdict and may consider controls shared with the prior page. Dispatched non-navigation goals that finish `FAIL` or `UNKNOWN` are deprioritized by origin across guidance windows and remain eligible as fallback candidates. A verified `PASS` clears that attempt history. Same-window retry and chain exclusions retain their existing lifecycle.
5. Window chaining skips leaf candidates in exhausted frontier clusters. Navigation, first-entry and unreached navigation opportunities, container creation, open-form submission, and unverified creation retain eligibility under the existing chain filters.

## Phase 10 — High-impact coverage fixes

1. An evidenced frontier exit preserves eligible queued work and arms hardware BACK recovery. Each exit allows up to two budgeted BACK proposals. Dispatch is allowed only while the foreground belongs to another app. If the tested app returns before dispatch, the next in-app observation resumes the rescan. An observed return routes the preserved frontier from the current page. Exhausted recovery ends with UNKNOWN. Dispatched exits persist across guidance windows using candidate origin, verification identity, and Activity-scoped widget or resource-plus-label identities. Known exits and system or permission settings controls are excluded from chain selection. Ordinary in-app settings remain eligible.
2. Frontier BACK may tolerate an in-app child page hash change. An observed ancestor hub blocks an unnecessary BACK and resumes frontier routing. A same-Activity hash change between preparation and preflight may refresh a follow-up when corroborated by a changed visible widget snapshot or native structure. A hash-only mismatch retains the existing rejection behavior. Refresh also requires that the original widget remains supported, unoccluded, and unchanged in identity and bounds. Clicks also require a live frontier identity or a matching singleton or labeled click family, with commit and dismiss controls excluded from that fallback. The rebound event must keep the original dispatch bounds. A child frame that reaches the stall limit clears its queue and returns to its parent when the frontier has enough events, backtracks, and action capacity. Root and exhausted frames retain their stop behavior.
3. Generic Back icon chrome is excluded from exploration using both resource and label tokens. Backup, feedback, background, playback, and callback controls retain their own classifications. A missing goal anchor persists for its state across windows while the target cluster has no additional known states. Repeated missing anchors can also suppress routes to the cluster until its known state count grows. A current live anchor and navigation with a unique identity retain their ranking exemptions. Chain selection skips stale-anchor candidates. Retry favors unverified current-page work and can use live fallback if only verified current-page goals remain. Verified single-click controls share completion across states in the same Activity, with follow-up work and outstanding creation goals retaining eligibility.
4. A passing multi-step goal with guidance budget can explore its changed destination when it included a text, generation, or enter step, or ended in a different Activity. The destination receives full frontier discovery. Same-page completions and non-passing multi-step goals retain their existing behavior.
5. A unique app-owned resource ID remains the primary navigation identity. An eligible clickable tab with no unique resource ID may use its nearest recognized navigation container and visible resolved label. The fallback requires app ownership, visibility, an enabled non-editable and non-password control, and a meaningful unambiguous label and widget signature within that container. Its stable identity survives changes in the view hash. Duplicate controls outside recognized navigation containers retain their existing behavior.
