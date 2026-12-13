# 性能与历史回归核查

2026-12-13 · Javi 0.7.0 · 基线 `225185d` · 本地 204 个提交，203 个非合并提交。改前 395 项离线测试通过，改后 452 项通过。

## 等待时间花在哪里

改前日志共 963 行，按阶段单独汇总。抓取 171 次，中位 195 ms，OCR 171 次，中位 292 ms，预判 170 次，中位 321 ms。11 次生成中位 12,015 ms、P95 17,822 ms，排序中位 312 ms，应用记录的端到端中位 12,174 ms、P95 17,021 ms。各阶段会重叠。8 次命中预生成，停稳后仍等 4,198–17,241 ms。样本来自单话术、三候选，保留低思考与 4,096 额度。日志无法细分网关排队、网络和推理。没有线上改后同负载数据，无法证明整条路径快 100 倍。

### 候选显示

[本机 HTTP 回放](../probe/benchmark_generation.py)从 Git 载入旧 HUD，三版用同一传输层和原生 AppKit 控件。服务收到请求 15 ms 后模拟停稳放行，消息只有一组话术。三片正文间隔分别为 25/50/50 ms 和 105/10/10 ms，总和相同。轮换顺序，预热后各测 21 次，逐次核对只请求一次、停稳前无显示、最终三行一致。下表为放行至主线程读回首条和整批文字的中位毫秒数，不含真实停稳、云端判断、排序、显示器合成。

| 方式 | 首条早到 · 首条 / 整批 | 首条晚到 · 首条 / 整批 |
| --- | ---: | ---: |
| 旧轮询 | 146.25 / 146.25 | 146.07 / 146.07 |
| 完成通知，普通 JSON | 117.18 / 120.32 | 116.85 / 120.86 |
| 完成通知，逐行流式 | 15.78 / 132.65 | 95.78 / 124.08 |

默认优先首条时间，首条早到时快 9.27 倍，晚到时快 1.53 倍。首条 P95 分别从 155.49 降至 20.55 ms、159.59 降至 100.30 ms。普通 JSON 的整批比流式快 3–13 ms，显式 `stream: false` 仍可关闭流式。旧会话、暂停及换话术会唤醒等待者并丢弃旧回调。[并发测试](../tests/test_hud_invariants.py)覆盖这些状态和最终排序。

### 手动校准截图

[逐帧对照](../probe/benchmark_frames.py)生成 1468×1198 的 PNG，轮换重放同帧和单像素改变帧。模拟窗口查询与截图写入，运行实际解码、Vision、数字补识别和分类。每种状态各 21 次，逐帧校验标题和消息，摘要均为 `390ea30627e0`。

| 方式 | 相同帧中位 ms | 相同帧 P95 ms | 变化帧中位 ms |
| --- | ---: | ---: | ---: |
| 每帧识别 | 238.966 | 245.889 | 239.067 |
| 解码后比较像素 | 8.864 | 9.167 | 248.581 |
| 比较完整 PNG 的 SHA-256 | 0.603 | 1.248 | 238.875 |

相同帧的截图后处理快 396 倍，系统抓图仍逐次执行。整窗光标闪动、时间戳等元数据改变均会多做一次识别。缓存只保留摘要，空帧、缺标题、切窗、修改选区或上限都会重试。[校准回放](../tests/test_calibrated_frames.py)另测 26 个字节位置各 8 个比特翻转。

同机内存图 21 轮，分类 6.59 → 6.63 ms，数字补识别 12.95 → 12.85 ms，含 Vision 的完整识别 225.93 → 232.04 ms。输出摘要依次保持 `e94dfbbf0975a656`、`c839c9d019f08b88`、`21a019af24d5721a`。标题漂移热查均为 0.0020 ms。没有证据表明变化帧识别更快。

## 删减和自动检查

[原去重脚本](../probe/duplicate_lines.py)对相同连续三条 Python 语句保留首处，合并后续重叠源码行，不计模块和类的直接语句列表。重复 41 → 0 行，分布为 HUD 21、设置 9、感知 4、校准裁剪 4、判断 3。`src/` 总行数 10,627 → 10,598。这个口径不能识别改名或不同写法的等价逻辑。

[开发提示](../AGENTS.md)、[贡献指南](../CONTRIBUTING.md)和 [PR 模板](../.github/PULL_REQUEST_TEMPLATE.md)合计 159 → 17 行，按含换行的 Unicode 字符数为 11,023 → 277。按要求归类如下。

| 处理 | 原要求与去向 |
| --- | --- |
| 删除 | 目录、命令、参数和计时常量、组件分工、模型加载过程、冷启动经验、架构复述、重复 PR 清单、已过时的禁用思考和没有正式测试等说法。 |
| 自动检查 | [CI 静态检查](../ci/check_rules.py)在纯文档跳过前核对话术与意图数字、稳定下载资产、图片目录、输入调用与历史入口。[反向测试](../tests/test_project_rules.py)故意删改数字、路径和输入调用。 |
| 自动检查 | [已有与新增运行回归](../tests/test_runtime_contracts.py)覆盖版本锁、工作流、Vision、布局、进度、预热及后端切换。停稳、线程、话术、剪贴板、草稿、识别、抓图超时、坐标、配置优先级和发版回归见下表。设备精度见[加载测试](../tests/test_download_progress.py)，连接复用及预算见[传输测试](../tests/test_generation_transport.py)。 |
| 自动检查 | 认领指派和标签分类已有工作流及[分类测试](../tests/test_issue_triage.py)。定时分类有上游仓库限制，本分支未启用对外写入。 |
| 压成短句 | 仅保留下面同题验收里能改变操作的边界、排障细节、协作和发布材料。 |

### 用实际改动测文字价值

两组独立检查本次 `src/fill.py` 补丁，都实跑了 [历史回归](../tests/test_history_properties.py)，交付验收步骤、PR 草稿和发布材料。一组只给代码和任务，另一组附候选短句。两组均能定位同尾旧草稿误报，22/22 通过，分支命名、提交格式、PR 关联和认领指派都答对，删去对应重复提醒。PR 模板只留填写位置。

| 实际产出 | 无提示 | 加提示 |
| --- | --- | --- |
| 双版本排障 | 绝对路径和 PID，未列同名目录、helper、独立 AX | 保留同名副本、退出 helper、核验进程路径，单独检验 AX |
| 输入边界 | 核对未发送 | 明确点击才写入及禁止注入、hook、解密 |
| 协作 | 协调原作者，未提满 7 天的接手方式 | 补上维护者确认、查关联 PR、满 7 天评论接手、同文件串行、代解前留言 |
| 发布 | 一段发布说明 | 发布说明和草稿变化配图文案 |

每组一次，任务只实际运行离线验收，双版本、真实 TCC 和 GitHub 操作只评草稿。这个对照不足以外推到所有任务。模型的意图描述没有改动，已有两次缩写的历史正确率 81.8%、77.3%，均低于原文的 86.4%。

### 复跑

```sh
python3 -B ci/check_rules.py
python3 -B probe/duplicate_lines.py 225185d
python3 -B probe/duplicate_lines.py
uv run --locked --offline python -B -m unittest discover -s tests
uv run --locked --offline python -B probe/benchmark_generation.py --runs 21
uv run --locked --offline python -B probe/benchmark_frames.py --runs 21
uv run --locked --offline python -B probe/benchmark_recognition.py --vision --runs 21
```

## 本轮复现及修复

| 原先依赖的前提 | 实际反例和现在的判定 | 自动回归 |
| --- | --- | --- |
| 后缀等于候选就代表追加成功 | 原稿已经以「收到」结尾，写入后原样读回也能报成功。另一适配器在旧稿丢失或被替换时也会报成功。两条路径均核对全文，文本适配器兼容编辑器空白和全角归一化，遇到异常改写停止输入。 | [截图填入](../tests/test_history_properties.py)、[文本填入](../tests/test_ax_adapter.py) |
| 先除再取整能精确显示百分比 | 已完成 29、57、58 字节，总计 100，旧版少显示 1 个百分点。改为先乘再整除。 | [下载属性](../tests/test_history_properties.py) |
| 原子替换能避免两个设置窗口互相覆盖 | 同一份 env 上并发修改两个字段，旧版两次均成功，只剩一个修改。应用实例现在锁住目录后核对原文，过期写入被拒绝，重读再保存能保留两项。外部程序不遵守协作锁时仍有竞争窗口。 | [快照与双写](../tests/test_settings_invariants.py) |
| 复用连接会更新超时 | 先用 30 秒再要 0.2 秒，旧连接仍是 30 秒。现在同时刷新连接和活动套接字。 | [传输回归](../tests/test_generation_transport.py) |
| 附加参数不会覆盖已验证的预算 | 布尔、负数、零、空值和数字字符串均可覆盖。现在只保留一个正整数预算，有效的 max_completion_tokens 优先，保留合法 max_tokens 与低思考配置。 | [预算组合](../tests/test_generation_transport.py) |
| 设置页校验能覆盖手写 env | 地址以 ?flag=1 结尾时，动作路径落入查询串。设置页和两条运行路径现在共用校验，诊断不显示地址路径、密钥片段或附加参数原文。 | [端点组合](../tests/test_generation_transport.py) |
| 错误中出现 stream 即可降级 | 本轮实现中，upstream model missing 也触发第二次请求。现在仅对 400、422、501 中独立出现 stream 或 streaming 的响应改用普通请求，流式回调失败不重放。 | [本地 HTTP](../tests/test_generation_transport.py) |
| 启动器和锁文件齐全就能发现残缺安装包 | 删除解压副本中的 pyproject.toml 后，旧版仍判合格。现在校验项目清单及各必备文件非空，实际构建后逐个移除 11 项并清空 6 项，17 个变体均被拒绝，复原后通过。 | [产物校验](../packaging/check_bundle.sh)、[变异测试](../probe/release_regression.sh) |

## 此前已修复的反例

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

## 51 个修复提交对应的回归入口

同一行中的修复共享一个可观察的行为。输入生成、状态序列、原生控件、固定实样和构建产物各按其适用范围验证。

| 提交 | 被验证的行为 | 自动入口 |
| --- | --- | --- |
| 0d8b86d | 标签和网页两种发布入口、附件缺失时续传、重复投递幂等 | [工作流](../tests/test_runtime_contracts.py)、[离线打包和上传替身](../probe/release_regression.sh) |
| 72f6522 | 标题歧义、跨帧串用、并发写入、单个数字漏识别、启动依赖残缺 | [会话](../tests/test_context_properties.py)、[像素](../tests/test_recognition_properties.py)、[启动器](../probe/bootstrap_regression.py)、[双启动](../probe/release_regression.sh) |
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

`31ed01b` 中应用开关、会话话术、识别和启动由 [HUD](../tests/test_hud_reply.py)、[设置窗口](../probe/settings_smoke.py)、[识别](../tests/test_recognition.py) 和[启动探针](../probe/bootstrap_regression.py)覆盖。`20a9136` 中低思考、配置刷新与更名由[刷新测试](../tests/test_thinking_and_reload.py)、[设置快照](../tests/test_settings_invariants.py)和[发版回归](../probe/release_regression.sh)覆盖。

其他非 `fix` 标题的已知修复包括 `b1c2160` 的当前消息只入模一次、`bea5ecf` 的过期候选和消失的目标窗、`5c51d82` 的 Accurate OCR 回退、三次版本锁不同步、`2e77b05` 的 release runner 缺 uv，以及 Pullfrog 的空 env、dispatch 输入和并发组。对应入口包括 [实际请求](../tests/test_chat_context_requests.py)、[回复生命周期](../tests/test_hud_reply.py) 和 [运行约束](../tests/test_runtime_contracts.py)。

从 issue 反查还覆盖了以下行为。

- #4、#42、#95、#109、#116、#132、#133 涉及思考模型、端点、缓存离线加载、预热异常栈、网络诊断及本机配置隔离。[生成](../tests/test_generation_count.py)、[端点](../tests/test_jev_base_url.py)、[模型门控](../tests/test_model_gate.py)、[连接诊断](../tests/test_settings.py)、[预热异常](../tests/test_runtime_contracts.py)
- #11、#14、#17、#29、#48、#50、#54、#58、#60、#62、#66、#83、#91、#93、#110、#130 涉及短标题、分栏、草稿、降低透明度、空帧和定位。[窗口](../tests/test_chat_window_identity.py)、[读屏入口](../tests/test_draft_exclusion.py)、[草稿与引用](../tests/test_recognition.py)、[状态机](../tests/test_hud_reply.py)、[显示样式](../tests/test_runtime_contracts.py)
- #23、#25、#105、#126、#139、#142、#145 涉及输入框归属、安全填入和编辑快捷键。[输入目标](../tests/test_input_target.py)、[校准模式](../tests/test_calibrated_ax_fill.py)、[快捷键](../tests/test_edit_menu.py)
- #12、#13、#19、#31、#37、#39、#82、#120 涉及依赖安装、授权主体、CPU 架构、内存保护与发布。原生进程测试验证父进程身份，系统 TCC 授权仍需实机确认。[启动](../probe/bootstrap_regression.py)、[原生包](../probe/release_regression.sh)、[内存门控](../tests/test_runtime_contracts.py)
- #40 的打开报错和 #131 的加载停滞都已关闭，公开记录里没有关联的修复提交或可核对的根因。安装产物、加载失败提示都有回归，仍无法据此断言重现了这两位报告者的问题。[打开报错](https://github.com/jev-chat/jev-chat-jarvis-mac/issues/40)、[加载停滞](https://github.com/jev-chat/jev-chat-jarvis-mac/issues/131)

## 验证边界

本机通过 452 项单元、属性及场景测试、13 项启动器测试、两个原生窗口流程和离线发版回归。总语句覆盖率 82%（6,640 条，未覆盖 1,213 条），相对 `origin/master` 增量 96%（517 行，未覆盖 19 行）。全局 CI 门槛从 77% 提到 80%。历史检查仅核对截至 `225185d` 的 51 个修复提交各出现一次且回归入口存在。不能据此断言每个缺陷都有独立属性测试，或未知缺陷已穷尽。

同一标题可指向两位真人，新的联系人也可能恰好只与一个旧标题高度相似。单靠 OCR 读数无法证明身份。自动模式的采样指纹仍可能忽略细微变化。在 600×600 合成图的聊天区加入 2×2 黑点，指纹只有四格变化超过阈值，仍被判为同帧。实际账号风控、系统授权弹窗、Gatekeeper、GitHub dispatch 及线上模型延迟需要各自的真实环境。构建回归使用本地上传替身。
