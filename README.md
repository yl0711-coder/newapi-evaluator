# 模型测试工作台

一份公共渠道库，七个可分别运行的测试工具：准入快测、定时稳定性测试、非流式回答测试、中转站极限测试、请求特征诊断、生图模型质量测试和火山新 Key 验收。

完整模式提供 [AI HTTP API 与批量准入](docs/ai-api.md)，工作台首页可打开 OpenAPI。

在已登录的上游个人密钥页，可用 [Edge 扩展](docs/edge-key-creator.md) 按分组新建测试 Key，发起临时准入（默认参照占位），核对报告后再勾选要同步到 Eval 的分组。

## 启动

需要 Python 3.10+。首次安装：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run.py
```

打开 http://127.0.0.1:8090 。macOS 安装依赖后也可以双击 `start.command`。Windows 使用 `.venv\Scripts\python.exe` 执行相同命令。

可分别启动一个工具，默认读取同一个公共渠道库：

| 命令 | 地址 | 功能 |
| --- | --- | --- |
| `python run.py` | 8090 | 工作台与七个工具 |
| `python run.py --app admission` | 8091 | 公共渠道与准入测试 |
| `python run.py --app stability` | 8092 | 公共渠道与定时测试 |
| `python run.py --app reasoning` | 8093 | 公共渠道与非流式测试 |
| `python run.py --app channels` | 8094 | 仅管理公共渠道 |
| `python run.py --app capacity` | 8095 | 中转站极限测试 |
| `python run.py --app diagnosis` | 8096 | 请求特征诊断；需设置仓库外 PLATFORM_DATA_DIR |
| `python run.py --app image-quality` | 8097 | 生图模型质量测试 |
| `python run.py --app volcengine-admission` | 8099 | 火山新 Key 一次性验收 |

单独启动准入或非流式工具时，不启动定时调度器。相同数据目录只允许一个调度器实例；同时启动工作台和独立定时工具会明确拒绝第二个实例。

请求特征诊断的推荐独立入口为 `python -B scripts/start_diagnosis.py --data-dir /absolute/external/diagnosis-data`，由启动器校验数据位于仓库外。同一诊断数据目录也只允许一个实例。

## 使用流程

准入流中的 `type:ping`（包括经 Sub2API 转发的任意模型）不计入正文、首次输出或速度。完整 `type:message` 可补全增量回答且不重复；冲突或未完成响应标记异常。仅收到保活时提示未收到最终回答，原始响应继续沿用技术证据展示和保存。消息事件中的正文、思考、usage、缓存指标和结束原因按上游实际字段保留，不依据模型名称判断。

1. **准入测试**：粘贴或填写候选端 URL、Key，临时使用且不入库；选择数据库中的参照端；选择模型预设或手动填模型与协议，默认执行 2 轮 6 题双端流式测试，首轮预热、第二轮进入报告。报告先展示运行结论和逐题摘要；异常题直接展开渠道原始回复及上游错误码，正常题可展开查看，真实空正文留空；能力由人员直接阅读回答后判断，系统不增加评审录入或准入标记。后端接受有效提交后，会把归一化候选渠道作为“渠道”、把候选模型家族作为“测试分组”异步写入已配置的飞书多维表格；“人工评判结果”列完全由表格操作人填写，程序不读也不写。可以停止、打开历史报告，并分别下载普通版 HTML、技术版 HTML 和技术版 JSON。报告由后端保存且不含 API Key，滚动保留最近 100 条。
   勾选“Claude 注入保真专项”后，额外执行 6 组双端合成探针，其中 3 组测试严格回显和指令优先级，3 组测试身份提示影响。专项要求至少两个身份探针、至少两轮重复、双端响应完整，并且候选端出现独有且同方向的身份或指令偏离，才报告 `micro_injection_evidence`；重复探针未发现候选端独有偏离时报告 `zero_injection_evidence`，证据不足报告 `indeterminate`。Token、耗时或缓存差异单独不能判为微注入；专项分类也不覆盖普通准入结论。它只能证明可观察的行为证据，不能证明绝对不存在隐藏提示。
2. **公共渠道**：前端支持新增已上线渠道、编辑地址/倍率/分类/状态、替换密钥、停用渠道。保存后密钥不回显；编辑时留空保留旧密钥。导入的资料默认只标记为“已记录”。候选端通过准入后，由使用者自行决定是否新增为已上线渠道。
3. **定时测试**：从公共库选择渠道，填写模型和协议，保存为巡检目标。再创建计划，明确选择目标与开始时刻；v3 采样以倍率分组目标为并发单位，同一采样时刻最多同时推进 8 个分组，分组结果独立保存，旧版普通巡检仍使用原有全局请求上限。“报告延迟”以每次计划开始时刻为基准，测试提前完成时会等到该时刻再通知，测试超时则在完成后尽快通知。速度可使用自适应阈值：每个“渠道 + 模型”先收集至少 5 个全部请求成功的定时批次，以各批成功请求 P95 的历史中位数为基线，当前 P95 超过基线的 1.5 倍时判为速度缓慢。采样期只判定成功率、超时和断流，不会因速度将渠道误报为异常。保存公共渠道、标记上线均不会自动创建目标或计划。飞书报告分组独立引用公共渠道 ID，同一批实测结果可以复用于多个上线倍率分组；免测分组可以固定显示正常。报告会单独列出速度缓慢渠道和不稳定渠道，包含 P95、历史中位数、慢速线、TTFT、输出速度、成功/超时/断流的比率与计数。每次运行会保存当时的配置快照，后续调整不会改变历史运行。已完成且通知处理完毕的报告和探测明细滚动保留 5 天；运行中或待通知记录不会被清理。
4. **非流式测试**：选择公共渠道、模型及协议，每次执行 4 道推理题和 1 道短答基线，展示答案、可见推理、usage、截断信号和原始响应，可下载 JSON 报告。
5. **中转站极限测试**：作为工作台的 `/capacity/` 模块运行，覆盖单号、号池、网关、长任务恢复和故障注入。默认只使用本地 Mock；真实接口每次都必须填写临时 Key 并勾选确认，Key 不写入报告或磁盘。支持固定混合批次、持续并发和短／中／长三路实时负载推子。Mock 结果不能解释为真实账号或真实网关容量。

**[满血检测与准入绘图](docs/fullblood.md)** 使用公共渠道与模型。完整工作台在 `/fullblood/` 提供定时巡查、准入复测和测试台账。巡查须预览并确认，每半小时依次测两道绘图题与糖果题，默认显示 48 轮，保留 7 天。绘图质量与推理过程由人核验。准入勾选绘图后每轮每端 8 题，新任务每幅图最多 32768 个输出 Token。主画布与只读网页布局可分开查看，截断画作标明未完成。勾选复测提醒后，完成时可另行确认 30 分钟后复测候选端。已收录型号先用 ModelTrace v6 核对，严格判定偏离即停止绘图。其余情况继续两道绘图题。每幅图最长 300 秒，复测含断线重试最多 11 次请求。飞书卡片和独立多维表可选，审核后仍由用户手选同步。

准入基础题库为六题，包含糖果测试，题意及参考来源见 [准入契约](docs/admission-gpt6.md)。准入测试延续原工具的速度测量和回答展示；它不自动给出完整的业务准入结论。非流式工具检查接口返回的可见文本及结束信号，不能证明模型未公开的内部推理完整性。准入报告在服务器滚动保留最近 100 条，也可主动下载；非流式报告仍只保留在本轮页面中，刷新清空。

准入报告中的缓存命中率只采用上游上报字段，四种协议的字段、分母和缺失值口径见 [准入缓存命中率](docs/admission-cache-hit-rate.md)。

准入预设新增 **GPT-6 Astra**（`gpt-6-astra`），固定使用 Responses；推理强度 low，每题 `max_output_tokens=4096`（含推理）。技术报告展示推理用量与完成状态。[参数与验证说明](docs/admission-gpt6.md)。

**Gemini 家族准入**默认沿用六题双端流式对照。在“测试模型”选择 Gemini 4 Carbon、Neon、Hydrogen、Argon，或 Gemini 3 的 Pro、Flash、Flash-Lite 预设。预设默认使用 Chat Completions，双端使用各自的兼容接口地址和相同的模型 ID。Google 官方参照端可使用 `https://generativelanguage.googleapis.com/v1beta/openai`。Gemini Chat 请求给每题至少 4096 个输出 Token，给上游默认思考和正文留出空间。报告区分内容过滤、截断和异常结束。上游明确报告零推理 Token 且流中只有正文时，才计算正文 Token/s。模型清单和接口见 [Google 模型文档](https://aistudio.google.com/docs/models) 与 [OpenAI 兼容接口](https://aistudio.google.com/docs/openai)。

两端也可以选择 **Gemini 原生**。官方渠道的 Base URL 用 `https://generativelanguage.googleapis.com/v1beta`，代理渠道填写自身的版本化 Gemini API 根地址。Eval 通过 `x-goog-api-key` 传递密钥，向 `/models/{model}:streamGenerateContent?alt=sse` 发送同题请求。报告展示正文、上游提供的思考摘要、结束原因和用量。原生流以 `STOP` 和非空正文确认正常返回，缓存命中率使用 `cachedContentTokenCount / promptTokenCount`。任一端使用原生协议时跳过独立的输入 Token 专项，六题仍记录上游上报的用量。 [Google 原生流式接口](https://aistudio.google.com/api-reference/generate-content/stream-generate-content)

## 共用测试模型

在公共渠道页的“共用测试模型”选择一个来源渠道，点击“获取该渠道模型”。获取后选择新增型号，核对家族与默认协议后加入列表，也可手动添加。每日检测、Token监测、完整性参考复核、准入、非流式、普通定时目标、协议检测、请求特征诊断和极限测试共用此目录，各页可刷新选项。工具仅展示支持协议的型号，固定 Astra 的指纹计划与 Canary 保持原约束。生图模块独立提供预设和手填模型。更新目录不改已有计划、可信参照或渠道映射，也不代表所有渠道均支持。

在准入页点“刷新共用模型”，即可在“测试模型”的“共用模型”分组选择已保存型号，自动填写双端模型 ID 和默认协议。与内置预设的模型 ID 和协议完全相同的选项显示一次。两个请求模型输入框仍可手动填写。

## 模型与协议检测

普通准入使用服务器 FIFO 队列，切页、刷新或关闭浏览器后继续；服务重启后等待补临时 Key，队首等待时阻塞后续。准入及定时监控共用输入 Token 双端对照，固定可信参照需先在 `/token-usage/` 配置。定时默认半小时，Monitor 可通过签名接口立即发起复测并消费持久结果事件；重大异常首次即发布。没有账单证据时只认定用量上报异常。详见 [功能、接口与验收](docs/token-usage-queue.md)。

准入队列、报告和导出显示候选及参照渠道名称、模型、协议与任务编号，创建时冻结名称；历史缺名会明确标注。页面区分排队、队首等原 Key、常规题和可选专项进度、未完成快照与最终结论，停止按钮标明具体任务。恢复遇到请求构造变化会拒绝继续，已确认及 unknown 不重发。Token 页面空闲每15秒刷新；主动消费者关闭时立即测试不可用，启用的半小时计划独立执行。

从公共渠道或准入页面进入 `/admission/protocol/`，选择已有渠道或填写 URL 和 Key，手动获取上游模型，再勾选最多5个模型检测。模型列表与常用模型覆盖共用缓存；也可手动输入模型。结果以“模型 × Chat Completions / Responses / Claude Messages”展示，分别查看普通调用、流式、工具及搜索。无需供应商、NewAPI类型或分组配置，不输出配置建议。默认Mock；真实请求需本次明确确认，先预览请求数量。历史报告及JSON/HTML下载保留。详见 [功能说明](docs/protocol-admission.md) 与 [测试清单](docs/protocol-admission-testing.md)。

## 常用模型覆盖

公共渠道页面内置 GPT/Claude 12 个常用模型，每个渠道完整展示“上游提供 / 定时测试接入 / 实测状态”。厂商发布新模型时，人工添加常用模型并点击单个或批量“获取模型”；没有定时获取任务，成功清单只显示上次获取时间。支持精确模型映射、单次验证、筛选漏测模型、预览新增请求量后批量加入已有定时计划，自动跳过重复目标。

每次测试完成自动记录同一连接、模型和协议的观测；多批次达标显示稳定，旧结果显示过期，获取失败保留历史清单。GPT-6 Astra 的定时测试支持 Responses。详情、接口与状态口径见 [子模块说明](features/model_coverage/README.md)，验证入口见 [测试清单](docs/model-coverage-testing.md)。

## 分层巡检与模型完整性复核

`/daily-checks/` 提供已上线渠道的每日四批检测：北京时间09:30、13:00、14:30、17:00开始，10:30、14:00、15:30、18:00汇总并向飞书群机器人推送。按 GPT/codex 与 Claude 分别配置模型和可信参照，执行 ModelTrace、输入 Token 异常对照，记录本轮速度与稳定性。先手动同步表格，再预览预算并启用；缺测列出原因，到时不延窗。保存 Webhook 不发送消息，报告与送达状态均可在页面查看、导出。详见 [设置与运行合同](features/daily_checks/README.md)。

定时计划默认使用能力题双轨半小时采样 v3：能力题·推理与能力题·结构化同轮各自一题，糖果题作为固定锚点，默认整点和半点，每天 48 轮；保留十分钟刻度供自定义。移除定时 Canary 与共享探活。断联、超时或断流最多再重试三次，成功停止；未确认请求记 unknown 不重发，其他错误不重试。每倍率分组默认首次 96 请求/天，含全部断联重试最多 384。所有倍率分组进入持续 worker 池，最多 8 个分组并发，一个分组完成当前题后立即补下一题，不等待其他分组回归。原 600 秒窗口不延长，保存之后的新时刻才采样；已有 v3 计划的显式时刻保留，点击“恢复默认”后保存可改为半小时。用户的时间总览和明细按分组、家族和倍率展示；能力题正确率、速度、稳定性从同一批请求分析，每轮直接显示两题结果，未完整判分时单列原因；技术证据保留导出。

旧 v1/v2 定时配置启动时升级到 v3，保留启用状态和冻结绑定；仅旧 v2 的 MT 与 Canary 两集合均空时保持空，其余升级全天半小时。旧未完成采样停止发送，许可未确认记 unknown，已提交结果重建，历史及导出保留。ins-v2 普通稳定性计划继续可用。演示是合成结论，零 API、零计划和零出站。

十分钟计划保持固定 low 条件。当前 Messages 适配器不支持这一条件，不能创建这种定时目标；已有不兼容发生项保留记录并在发送前标明原因，不自动换档。受支持的旧 v3 请求按原题集、身份和截止时间继续；不能验证的发生项独立停发，不影响其他计划。

`/integrity/` 新增主动 Canary：用户确认后执行健康1次加完整192题，零重试，36000秒总窗；支持取消、原窗恢复、历史与导出。完整无异常结果可显式锁定可信参照，再在下一轮同条件比较，不兼容参照在发送前拒绝。三项 API 首测、授权 HLwY/KBF 复核、账号白名单离线分析及 [Monitor HMAC v2](docs/integrity-monitor-api.md) 保留。启用定时计划自动运行；`EVAL_INTEGRITY_EXECUTOR` 仅控制主动消费者，默认off、显式live消费。费用与 token 预估只记账，不延窗或截停固定题集。

普通 API 指纹未校准，不能认证实际模型权重。TraceOne/ModelTrace/HLwY不算独立多票。fpverify reference齐备后才是后续审计；Modivue旁路不安装/改客户端，不引入Meow。详见 [功能与边界](features/integrity/README.md)、[测试清单](docs/integrity-testing.md) 与 [来源许可](features/integrity/NOTICE.md)。

## New API 渠道自动启停

`/channel-monitor/` 提供 New API `v1.0.0-rc.26` 的半小时监控。每题最多五次机会并退避；糖果完成后检测三个 ModelTrace 探针。连续两轮糖果答错且 MT 明确偏离，或连续三轮糖果答对但 MT 明确偏离，申请质量停用；两条路径独立按相邻半小时轮次计数。所有自动停用均保留各受影响分组及模型至少四条启用渠道；故障耗尽且临近底线时，60秒后仅复测一次连通性，有效响应则保留。候补来自本轮完整飞书上线白名单中、本监控自行确认停用且当前仍禁用的渠道；糖果答对且3个有效MT探针明确匹配后，先恢复回读，再重新计数并停用故障渠道。无合格补位则保留告警。同轮至少两条渠道耗尽请求机会，持久熔断全部自动停用；合格恢复继续，后续完整健康定时轮次或暂停后人工确认可解除。名单失败不恢复，不启用弃用或人工锁定渠道。

默认暂停，保存连接不发送请求；管理令牌与模型 Key 分开加密。监控复用现有调度器及共享发送容量，New API 停用不影响 Eval 原上游直测。支持单密钥、无额外转换的 type=1 OpenAI 兼容渠道；指纹仅为未校准的行为线索。操作记录保留冻结目标，人工接管、未知写入与恢复边界见 [配置与运行说明](docs/newapi-channel-monitor.md)。只读检查：`python -B -m features.channel_monitor inspect-config`。

## 生图模型质量测试

从工作台导航进入 `/image-quality/`，选择 GPT Images 或 Gemini 原生接口、预设或手填模型，填写地址、临时 Key 和提示词。用“增加渠道”并排配置多组，逐组确认后可同时生成，也能单独生成或停止等待。“高清图片设置”可调整非标准 4K 原图的接收和解码上限。

出图后浏览器自动检测普通插值放大痕迹，按渠道并排显示图片、实际尺寸和重建指标。可评分、下载去元数据 PNG 和脱敏指标。检测结果无法证明原生分辨率或模型身份。此模块不读取公共渠道凭据、不创建计划，也不保存后端历史，刷新清空本轮样本。详见 [子项目说明](features/image_quality/README.md) 和 [开发验收清单](docs/image-quality-testing.md)。

## 火山新 Key 一次性验收

进入 `/volcengine-admission/`，先做不会创建生成任务的只读鉴权检查，再选择型号和规格、预览费用并确认一次生成。默认选择 6 款，另有 5 款存量兼容型号；按默认最低规格刊例价估算分别为 7.1784 元和全选 8.07112 元，实际账单未核实。每款仅生成一张图片或一条视频，结果含本地样片和可下载报告；单次通过仅证明本次规格可用，不能证明 Key 来源或全部权限。

默认 Mock。真实模式固定方舟北京官方端点，Key 只留进程内存、提交后清空输入框。视频异步任务停止或重启后，补原 Key 只查询已有 task ID；未知提交不重发，未发送项不补发。详见 [功能与接口](features/volcengine_admission/README.md) 和 [测试清单](docs/volcengine-admission-testing.md)。

## 数据

```text
data/
  channels.db             公共连接资料、常用模型清单、人工获取快照及渠道自动启停配置与账本
  channels.key            渠道密钥的加密主密钥
  admission/
    reports.db            准入任务 FIFO、请求检查点、最近 100 条报告及飞书待写队列，不含 API Key
  stability/
    stability.db          巡检目标、计划、结果、通知设置
    secret.key            飞书 Webhook 的加密主密钥（配置后生成）
  relay-lab/
    console/runs/         极限测试脱敏请求指标、汇总和报告
  diagnosis/
    diagnosis.db          请求特征案例、计划快照和测量指标，不含请求/响应正文
  token-usage/
    token-usage.db        可信参照、半小时配置、双端请求许可及 Monitor 结果事件，不含 API Key 或正文
  volcengine-admission/
    admission.db          一次性验收的脱敏任务、视频 task ID 与报告，不含 Key、提示词或签名链接
    media/                本地样片，通过工作台鉴权后查看和下载
```

`PLATFORM_DATA_DIR` 可指定其他数据目录；准入、定时和非流式工具使用相同值即可共享公共渠道。极限测试共用工作台的登录和进程，但不会自动读取公共渠道密钥。定时目标只引用公共渠道 ID，执行时读取最新地址和密钥。停用公共渠道会阻止后续使用；已发出的请求不被强制中断。模型名、协议、频率、轮次归各测试任务配置，导入模板模型名不会写入公共渠道资料。公共渠道页面另维护常用模型目录和精确映射，通过人工获取更新上游清单；实测状态复用定时测试结果。

极限测试默认使用 `PLATFORM_DATA_DIR/relay-lab`；原生启动时可通过 `RELAY_LAB_DATA_DIR` 指向专用磁盘。Docker 部署如需独立磁盘，应在 Compose 中同时增加容器挂载与容器内路径；默认仍使用同一 `./data` 挂载下的隔离子目录。输出目录由服务端生成，浏览器不能指定任意文件路径。命令行的一键脱敏配置检查为：

```bash
python -m relay_lab inspect-config --config configs/relay-lab/example.yaml
```

数据库和主密钥的权限分别为 0600，目录为 0700。SQLite 自身不提供密钥隔离，Fernet 加密和文件权限负责保护；具有服务器文件读取权限的人仍可访问密钥。因此数据目录和备份都不能提交到 Git。工作台没有下载数据库密钥或回显已保存 API Key 的接口。

旧版准入飞书写入与[满血检测独立多维表](docs/fullblood.md)分别配置。旧版写入通过 `ADMISSION_FEISHU_APP_ID`、`ADMISSION_FEISHU_APP_SECRET`、`ADMISSION_FEISHU_APP_TOKEN` 和 `ADMISSION_FEISHU_TABLE_ID` 配置；四项齐全时启用。默认只写入标题为“渠道”和“测试分组”的两列，标题不同时使用 `ADMISSION_FEISHU_CHANNEL_FIELD`、`ADMISSION_FEISHU_GROUP_FIELD` 调整。外部写入失败不会中断准入测试，记录会留在本地队列并在服务重启后重试。准入写入使用的飞书凭据只允许写入未纳入 Git 的 `.env` 或部署平台密钥配置；公共渠道读表的应用设置在页面单独配置并加密保存。

同一渠道的 `/chat/completions`、`/responses`、`/messages` 等兼容接口地址在写入前会归一为同一个渠道值。飞书多维表格的既有视图按“渠道”字段分组并保存折叠状态后，后续记录会自动进入对应渠道分组；程序不需要额外权限，也不会覆盖历史记录。

旧资料可重复迁入，重复项跳过；源数据库仅以只读方式打开：

```bash
.venv/bin/python scripts/migrate_inventory.py --source-db ../定时稳定性测试/data/stability.db --source-key ../定时稳定性测试/data/secret.key
```

迁移只处理 `channel_inventory`，旧项目运行历史和计划不迁移。批量导入入口支持原先的混合配置文本，也支持 `base_url/api_key/multiplier` 的 JSON 数组。缺少必需字段的记录需补全；不会把模板模型名当成实际测试模型。

公共渠道页也支持[从飞书手动同步渠道](docs/feishu-channel-sync.md)：配置自建应用及表格链接后，点击“手动同步”，读取“已上线且 apikey 非空”的记录。baseurl 和采购倍率必须有效；重复同步不会重复建渠道，换 Key 更新原渠道，明确下线会停用对应连接并保留历史。同步失败保留上次资料，不自动创建测试目标或计划。

备份：`python scripts/backup.py`。备份包含公共渠道、准入报告、稳定性记录及配套主密钥，保存在忽略 Git 的 `backups/`。恢复时先停止服务，将同一份备份内的数据库和密钥成套放回数据目录。跨库备份不是同一事务，在线备份适用于连接资料和运行记录分别恢复；迁移或整库恢复建议停机操作。

## 部署

开发、独立验收、OrbStack 容器测试、Tag 发布和清理流程见[开发、验收、发布与清理流程](docs/development-release-flow.md)。

设置 `PLATFORM_USERNAME` 和至少 12 位的 `PLATFORM_PASSWORD` 后，才可使用 `--host 0.0.0.0`。所有页面、接口统一鉴权，修改接口检查跨站请求。`/internal/v1/*` 例外：只接受 Monitor 专用签名（`EVAL_MONITOR_KEY_ID`/`EVAL_MONITOR_SECRET`），不接受工作台登录，未配置时关闭，见 [Monitor 内部接口](docs/monitor-internal-api.md)。公网接入使用 HTTPS 反向代理；代理应保留 Host，关闭准入流响应缓冲，并允许非流式长请求（最多 5 × 600 秒）。

Eval 的 Monitor 控制面也通过这个服务端口提供。`compose.yml` 和 `compose.prod.yml` 当前都使用以下端口映射：

```yaml
ports:
  - "${PLATFORM_BIND_ADDRESS:-127.0.0.1}:${PLATFORM_PORT:-8090}:8090"
```

因此默认地址 `http://127.0.0.1:8090` 只对同一台主机可达，远程 Monitor 不能直接读取；同机 Monitor 可以把 Eval Base URL 设为该地址。后续部署远程 Monitor 时，应把 `PLATFORM_BIND_ADDRESS` 改为受防火墙保护的内网地址，或通过 HTTPS 反向代理提供内网域名，并在 Monitor 中使用代理地址。本次只在 README 标记这个部署边界，Compose 默认绑定方式留待后续部署调整。

Monitor 访问 `/internal/v1/*` 时必须同时配置 `EVAL_MONITOR_KEY_ID` 和至少 32 位的 `EVAL_MONITOR_SECRET`，按 [Monitor 内部接口](docs/monitor-internal-api.md) 的 HMAC 规则签名；这组凭据不授予工作台页面或普通 `/api/*` 权限。`EVAL_MONITOR_EXECUTOR=off`（默认）只开放控制面读写，任务不会执行真实上游请求；只有在受控环境明确设为 `EVAL_MONITOR_EXECUTOR=live` 时，Eval 才会执行复测。远程可达、签名通过与执行器开启是三个独立条件。

Docker 默认以稳定模式运行，容器端口只发布到本机 8090，`./data` 挂载到容器中，因此重建镜像不会丢失渠道、密钥、计划和历史。稳定性报告默认保留 5 天，可通过 `STABILITY_RETENTION_DAYS` 调整；容器 JSON 日志按 10 MiB、最多 5 个文件轮转。先从 `.env.example` 创建 `.env` 并设置至少 12 个字符的密码，然后使用：

```bash
make up       # 构建/重建并后台启动
make ps       # 查看健康状态
make logs     # 跟踪日志
make restart  # 只重启服务
make down     # 停止容器
```

服务器也可以直接使用 GitHub Container Registry 中已经测试通过的镜像，省去本机编译时间：

```bash
cp .env.example .env
# 编辑 .env，至少更换 PLATFORM_PASSWORD；需要固定版本时把 WORKBENCH_IMAGE 改为对应的 v* 标签。
make prod-up
make prod-ps
```

`compose.prod.yml` 会拉取 `WORKBENCH_IMAGE`，默认是 `ghcr.io/yl0711-coder/newapi-evaluator:latest`。如果容器包保持私有，服务器需要先执行 `docker login ghcr.io`；设为公开后可匿名拉取。更新时再次执行 `make prod-up`，数据仍保存在宿主机的 `./data`。

仓库的版本标签触发 `.github/workflows/release.yml`。形如 `v1.1.0` 的标签会先运行全部自动测试，再构建并启动一次临时容器验证健康状态；全部通过后才发布 `linux/amd64`、`linux/arm64` 镜像，并生成版本号、提交 SHA 和 `latest` 三类镜像标签。GitHub Actions 使用仓库自带的 `GITHUB_TOKEN` 发布，不需要在仓库中保存个人访问令牌。

需要边改代码边看效果时运行 `make dev`。它会把 `features/`、`relay_lab/`、`configs/`、`shared/`、`web/` 和入口文件挂载到容器；Python 代码保存后自动重启，HTML/CSS/JS 保存后刷新浏览器即可。依赖或 Dockerfile 变更后重新执行 `make dev`。稳定模式下代码变更后执行 `make up` 重建。Linux 宿主机需保证容器 UID 10001 可读写 `./data`。

上游连接默认禁止内网、回环和保留地址，并在实际建连时校验和固定解析出的 IP，保留原始 TLS SNI。确有内部测试服务时，由部署者设置 `PLATFORM_EGRESS_ALLOWLIST` 为逗号分隔的主机名或 CIDR。测试请求不读取系统代理、不跟随重定向、不自动重试。

## 验证和来源

九个工作台页面共用公共主题，保留各测试工具的专用布局与报告能力。前端样式约定、宽窄屏回归和发布验证入口见 [前端统一清单](docs/frontend-style.md)。

运行 `python scripts/test_all.py` 执行原有引擎自测和共享渠道集成测试；模拟上游不会消耗真实渠道额度。新集成测试覆盖临时候选端不入库、密钥不下发、共用凭据更新、独立启动、定时选择、导入幂等、鉴权和跨站限制。

准入测量引擎来自 `国产模型速度快测/main.py`；定时引擎来自 `定时稳定性测试/app`；第三项来自 `newapi-evaluator` 的 `feature/single-channel-reasoning-integrity` 分支提交 `be5cc982bd435d3aa00a2496311cd2b3695483bd` 下的 `tools/thinking-integrity-test`。

`features/` 中保留引擎代码与离线自测，通过 `run.py --app ...` 独立使用；实际工作台只暴露引用公共渠道的适配接口，准入候选端保留临时输入接口。没有合入大仓库中的其他业务模块。

## 请求特征诊断子项目

根据历史 Token、耗时、状态码和流式标记，在本地 Mock 或经确认的公共渠道做合成请求对照。支持独立启动与工作台入口。详见 [使用说明](docs/请求特征诊断.md) 和 [测试清单](docs/请求特征诊断测试清单.md)。

定时两题为准入糖果题及算法策略题。配置稳定性页飞书机器人后，每个新采样时刻的目标全部结束时汇总 Markdown 卡片；超过消息上限时分页。
