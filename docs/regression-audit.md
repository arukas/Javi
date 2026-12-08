# 性能与历史回归核查

基线为 `d9547c8`。本地可达历史有 196 个非合并提交，其中 49 个以 `fix` 开头。原版离线集运行 365 项，有一项因 Mock 区分位置与关键字参数而失败，另有五项顶层测试函数未被 unittest 收集。2026-12-08 核对上游 59 个已关闭 issue，含 57 个标为 completed 的功能、缺陷及支持请求。[上游记录](https://github.com/jev-chat/jev-chat-jarvis-mac/issues?q=is%3Aissue%20is%3Aclosed)

## 删减口径

`src/` 的 Python 源码净减 164 行。删除已停用的 173 行合成输入模块，合并回复目标切换、候选行清理、设置页多行编辑器以及会话读取逻辑。构建与发版共用同一个产物校验脚本。

可机械识别的重复行从 **87 降至 38，减少 56.3%**。计数保留第一次出现，对后续相同的连续三条 Python 语句按源码行去重。比较使用 AST，排除模块和类的直接语句列表。重叠片段只计一次，改名或实现不同的等价逻辑不在此口径内。两版使用同一份 [计数脚本](../probe/duplicate_lines.py)。

```sh
python3 probe/duplicate_lines.py d9547c8
python3 probe/duplicate_lines.py
```

## 同机比较

Apple M1 Pro，macOS 27.2.1，Python 3.12。每版预热后测 21 次，使用同一张 1468×1198 合成 Retina 聊天图，固定十个气泡。分类与数字搜索分别固定 OCR 输入或局部识别结果，检查逐条输出。带 Vision 的一行重新绘制文字，每轮都运行真实 Apple Vision、数字补识别与分类，包括消息和标题两个识别区域。

| 中位数（毫秒） | 原版 | 分通道颜色比较、整数调色板及延后升位 | 再改为字节段泛洪 |
| --- | ---: | ---: | ---: |
| 分类 | 55.38 | 11.34 | 6.46 |
| 单个漏读数字的像素搜索 | 60.12 | 19.51 | 12.71 |
| 从内存截图到校准识别结果，含 Vision | 282.35 | 264.64 | 233.96 |

三列的分类、数字搜索和真实识别输出摘要分别相同。分类 P95 从 56.51 降至 6.68 毫秒。上表为最终工作区复测。首轮三版分类中位数分别为 56.01、11.59、6.48 毫秒，含 Vision 分别为 274.20、277.51、237.38 毫秒。第三版在两轮均最快。补查多个数字时，旧版遇到任一已识别短数字即返回，会漏掉其余数字。上表只比较双方都完成相同工作的输入。

另测 201 个已存聊天，末项标题“周末活动通知”被读为“周末活动通告”。反复查询中位数从 0.6486 降至 0.0027 毫秒，约 240 倍，首次查询分别为 0.831 和 0.895 毫秒。精确命中两版约 0.003 毫秒。缓存只保存上一次匹配，变更存储快照即失效。

本机已有运行日志末尾 3 MB 中，生成 1,296 次，中位数 2,369.5 毫秒，P95 为 5,557 毫秒。读屏 3,949 次，抓取中位数 230 毫秒、OCR 296 毫秒。这是改动前多次运行的分阶段样本，判断与生成有重叠。没有同一线上模型负载下的改后端到端对照。候选调度的回归检查验证旧会话占用生成线程时，新请求停稳后即可被领取，匹配的在途请求仍只消费一次。

复跑三版，旧算法直接取自 Git，不需要切换工作区。

```sh
base=$(mktemp -d)
git show d9547c8:src/calibrated_messages.py > "$base/calibrated_messages.py"
git show d9547c8:src/chat_context.py > "$base/chat_context.py"
uv run --locked python probe/benchmark_recognition.py --vision --module-dir "$base"
uv run --locked python probe/benchmark_recognition.py --vision --old-component "$base/calibrated_messages.py"
uv run --locked python probe/benchmark_recognition.py --vision
```

## 有反例的前提

- “空帧属于上一位联系人”。在聊天 A 读到消息，然后在同一窗口读到标题 B 和零条消息，原版仍保留 A 的回复目标。现在只暂借同窗口、同布局、标题无冲突的 OCR 帧，宽限期内强制重新取 OCR。系统文本接口的空列表直接生效。[跨帧测试](../tests/test_context_properties.py)
- “一条数字已经读到，整张图就没有漏读”。三只气泡遍历八种已识别子集，逐个验证缺几个才补几次。随机连通掩码用独立的四邻域逐点搜索作判据，包括面积上限、孔洞和边缘。[像素与数字测试](../tests/test_recognition_properties.py)
- “有效的选区保留三位小数后仍有效”。窗口内合法的 `y=0.0001` 曾保存成零，重开报错。现在用可往返的数值表示保存，旧格式仍可读取。[几何往返测试](../tests/test_recognition_properties.py)
- “标题、方向、正文用换行和制表符连接就能唯一表示一帧”。一条含换行的正文可与两条消息拼出相同字节；仅发言人变化也会沿用旧帧。现在摘要输入包含明确字段边界、发言人和检测框坐标。[AX 指纹测试](../tests/test_recognition_properties.py)
- “清历史时看到的就是磁盘上的标题”。以带 OCR 标点的名称清除原会话，旧版仍能读回其记录。同分近似标题还会按文件顺序选中不同联系人。现在读背景与清历史共用匹配结果，平分时保留独立名称。[会话匹配测试](../tests/test_context_properties.py)
- “限制为 0 会得到零条消息”。Python 的 `rows[-0:]` 会返回整列。三个提取入口对非正上限都返回空。文本探针现在也可以重复回放同一批 OCR 块，输入坐标不会被翻转两次。[消息上限与回放测试](../tests/test_recognition_properties.py)
- “省略提示不占请求预算”。一条 8,034 字的历史加上更早记录时，旧版把 97 字的当前消息截成 96 字。现在先留出当前消息与提示的预算，97 字全部保留。[上下文长度测试](../tests/test_context_properties.py)
- “构建路径总能放在单引号内，清除顶层缓存就够了”。发版回归在含空格和撇号的目录中植入子包缓存，实际编译、压缩、解压后检查内容、校验和及启动器子进程生命周期。[离线发版回归](../probe/release_regression.sh)
- “检测到了侧栏，指纹与 OCR 就覆盖了整个聊天区”。在 1,468 像素宽窗口中把侧栏放在 15% 处，再在第 265 像素处增加气泡。原版仍按 32% 裁剪，报告画面未变。新版用同一边界取指纹、识别标题和正文，真实 Vision 读回了 `TEAM` 和 `HELLO`。[读屏入口回放](../tests/test_draft_exclusion.py)
- “方向和文字相同就是同一条消息”。两名群成员在同一位置先后说“收到”，旧逻辑可把前一人的历史改写为后一人。现在已识别的发言人不同时，两条记录独立处理。[群聊历史测试](../tests/test_context_properties.py)
- “原子替换就能保护同时写入的两个设置”。让两个实例先后写入不同会话的背景，在第一个实例检查完旧快照时暂停它。原版两个写入都报告成功，磁盘只保留一个。现在同一目录下的应用实例串行校验与替换，冲突方重试后两份背景都能读回。外部编辑器可独立改写文件，不受应用协作锁约束。[并发写入测试](../tests/test_context_properties.py)
- “Python 版本正确意味着环境可用”。只提供 3.12 解释器、缺少锁定依赖时，旧版直接进入 HUD。新版先同步锁文件。同一残缺环境中并发启动两个原生进程，两者都成功导入原先不存在的本地测试包。[启动器测试](../probe/bootstrap_regression.py)、[双启动测试](../probe/release_regression.sh)

本地存储每个聊天保留 200 条。README 和隐私说明中的数字随存储契约校验。模型上下文默认 20 条，可配 1–100 条，两者分别测试。[文档与上下文测试](../tests/test_context_properties.py)、[历史截断回放](../tests/test_recognition.py)

## 49 个修复提交对应的回归入口

同一行中的修复共享一个可观察的行为。输入生成、状态序列、原生控件、固定实样和构建产物各按其适用范围验证。

| 提交 | 被验证的行为 | 自动入口 |
| --- | --- | --- |
| d9547c8、4d2ff48、5f501db、9a53aed | 云端故障后判断和排序共用冷却，恢复后显示云端后端；内存与下载保护、模型体积提示 | [后端状态](../tests/test_runtime_contracts.py)、[下载门控](../tests/test_model_gate.py) |
| a14f7b4 | 消息或候选自带 Answer 前缀时仍读取实际输出槽 | [判断槽位](../tests/test_judge_slots.py) |
| 97499c5、0d9d745 | 仅返回思考内容时，模型建议传至 HUD；生成候选条数受控 | [生成结果与上屏错误](../tests/test_generation_count.py) |
| 2cd5331 | 下载进度节流、补发完成、重入与异常清理 | [下载进度](../tests/test_download_progress.py) |
| 2387d71 | 空 session override 遮盖已有后端配置 | [配置门控](../tests/test_model_gate.py) |
| 826e563、5b6e70a | 版本前缀和完整网关动作路径不会重复拼接 | [端点组合](../tests/test_jev_base_url.py) |
| 7fe1e80、9aeb009 | 三个标题按钮保持层级与外观；删除按钮重新启用；编辑快捷键沿响应链分发 | [标题与设置控件](../tests/test_header_zorder.py)、[编辑菜单](../tests/test_edit_menu.py) |
| b7056f3、1df9da6 | 切换忽略状态时撤销旧任务，短标题及 OCR 变体正确分桶 | [忽略聊天](../tests/test_ignore_notice.py)、[标题与消息](../tests/test_perception.py)、[会话属性](../tests/test_context_properties.py) |
| 3368abf、4f22e54、2f93a4c、7c7e581、b01c421 | 输入目标含 App 归属，校准模式优先 AX；截图路径缺编辑器时复制并返回诊断。旧版合成点击路径已被这些后续修复取代 | [目标与读回](../tests/test_input_target.py)、[手动校准填入](../tests/test_calibrated_ax_fill.py)、[适配器归属](../tests/test_hud_reply.py) |
| 46b908f | Unicode 清洗与 UTF-16 分块往返，不拆代理对 | [文本属性](../tests/test_recognition_properties.py)、[AX 编辑器](../tests/test_ax_adapter.py) |
| e893373、b5ee3aa、4ae7a2f | 昵称、正文、引用、公告与多行消息的归属，未知归属不进历史和请求 | [像素到请求](../tests/test_recognition.py)、[文本探针](../tests/test_perception.py) |
| 4ce4e0a、cbc044a、8f0c98e、bc32966 | 短标题保留，选窗遵从 owner、焦点与主窗口规则，自己发出的消息不作回复目标 | [窗口身份](../tests/test_chat_window_identity.py)、[标题](../tests/test_perception.py)、[消息流](../tests/test_hud_reply.py) |
| 0f546ad、99efe14、36f62b7、cb0c618 | 校准耗时含抓取；子进程超时或缺失可恢复，返回图像独立持有像素；候选条数、窗层及读帧参数继续工作 | [抓取恢复](../tests/test_capture_recovery.py)、[耗时](../tests/test_perception.py)、[HUD](../tests/test_hud_reply.py)、[候选数](../tests/test_generation_count.py) |
| 8bc46ff、e8c3b0e、6d5971e | 两个选区预览后一起保存；开放底边输入框、不同输入区高度和草稿边界 | [原生校准](../probe/calibration_smoke.py)、[输入区域](../tests/test_input_region.py)、[草稿排除](../tests/test_draft_exclusion.py) |
| a28cb9e、9d891d8、91c1b13 | 切换 App、空 OCR、自己发言时，旧判断、候选与回调失效 | [HUD 回复生命周期](../tests/test_hud_reply.py)、[空帧序列](../tests/test_context_properties.py) |
| 45f1eee、a834386、ada4784 | 读屏占用时仍能定位；面板高度跟随内容；各风险等级的标签、颜色和选中档一致 | [HUD 定位](../tests/test_hud_reply.py)、[位置与风险](../tests/test_runtime_contracts.py) |
| c13bf38 | 源码启动和 stdout 已重定向到日志时，每条事件恰好写入一次 | [日志目的地](../tests/test_runtime_contracts.py) |
| e4356a2、51e752f、6903a8d、833a1d5、5814df8 | NOTICE、图标、原生启动器、完整 target SHA 和 20 条发布说明随实际构建验证；上传端由本地替身接收参数 | [发版回归](../probe/release_regression.sh) |
| f1293cf、153efc8 | Intel/Rosetta 拒载；安装输出、超时、失败后备和已有 uv 的入口行为 | [启动器回归](../probe/bootstrap_regression.py) |

另覆盖非 `fix` 标题的已知修复：`b1c2160` 的当前消息只入模一次、`bea5ecf` 的过期候选和消失的目标窗、`5c51d82` 的 Accurate OCR 回退、三次版本锁不同步、`2e77b05` 的 release runner 缺 uv，以及 Pullfrog 的空 env、dispatch 输入和并发组。对应入口包括 [实际请求](../tests/test_chat_context_requests.py)、[回复生命周期](../tests/test_hud_reply.py) 和 [运行约束](../tests/test_runtime_contracts.py)。

从 issue 反查还覆盖了以下行为。

- #4、#42、#95、#109、#116、#132、#133 涉及思考模型、端点、缓存离线加载、预热异常栈、网络诊断及本机配置隔离。[生成](../tests/test_generation_count.py)、[端点](../tests/test_jev_base_url.py)、[模型门控](../tests/test_model_gate.py)、[连接诊断](../tests/test_settings.py)、[预热异常](../tests/test_runtime_contracts.py)
- #11、#14、#17、#29、#48、#50、#54、#58、#60、#62、#66、#83、#91、#93、#110、#130 涉及短标题、分栏、草稿、降低透明度、空帧和定位。[窗口](../tests/test_chat_window_identity.py)、[读屏入口](../tests/test_draft_exclusion.py)、[草稿与引用](../tests/test_recognition.py)、[状态机](../tests/test_hud_reply.py)、[显示样式](../tests/test_runtime_contracts.py)
- #23、#25、#105、#126、#139、#142、#145 涉及输入框归属、安全填入和编辑快捷键。[输入目标](../tests/test_input_target.py)、[校准模式](../tests/test_calibrated_ax_fill.py)、[快捷键](../tests/test_edit_menu.py)
- #12、#13、#19、#31、#37、#39、#82、#120 涉及依赖安装、授权主体、CPU 架构、内存保护与发布。原生进程测试验证父进程身份，系统 TCC 授权仍需实机确认。[启动](../probe/bootstrap_regression.py)、[原生包](../probe/release_regression.sh)、[内存门控](../tests/test_runtime_contracts.py)
- #40 的打开报错和 #131 的加载停滞都已关闭，公开记录里没有关联的修复提交或可核对的根因。安装产物、加载失败提示都有回归，仍无法据此断言重现了这两位报告者的问题。[打开报错](https://github.com/jev-chat/jev-chat-jarvis-mac/issues/40)、[加载停滞](https://github.com/jev-chat/jev-chat-jarvis-mac/issues/131)

## 验证边界

本机通过 386 项单元与属性测试、13 项启动器测试、两个原生窗口流程和一次完整的离线发版回归。总语句覆盖率 80%，基于 `d9547c8` 的本次增量覆盖率 96%，相对 `origin/master` 为 82%。全局 CI 门槛由 49% 调至 77%。数据完全来自本机运行。

同一标题可指向两位真人，新的联系人也可能恰好只与一个旧标题高度相似。单靠 OCR 读数无法证明身份。指纹同样会忽略细微变化。在 600×600 合成图的聊天区加入 2×2 黑点，指纹只有四格变化超过阈值，仍被判为同帧。实际账号风控、系统授权弹窗、Gatekeeper、GitHub dispatch 及线上模型延迟需要各自的真实环境。构建回归使用本地上传替身。
