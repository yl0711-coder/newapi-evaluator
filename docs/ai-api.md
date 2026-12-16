# Eval AI HTTP API v1

在完整工作台首页打开「AI 接口 · OpenAPI」，或读取 `GET /api/ai/v1/openapi.json`。下文路径相对 `/api/ai/v1`。继承工作台 HTTP Basic 和跨站限制，仅向受信任客户端授予工作台权限。通过安全凭据存储注入登录信息，不把密码、上游 Key、敏感地址写进模型上下文、日志或 URL。Monitor 签名独立。单模块启动不挂载此接口。

## 新模型并发准入

先调用 `GET /catalog` 查看启用的渠道、常用模型和已有计划。准入接受手填新模型名，无需预先登记。核实用户授权的渠道、模型、请求量和参照设置后，向 `POST /admission/batches` 提交 JSON。未授权时不要设置确认字段。下例是合成参数，仅用于说明。

```json
{
  "channel_ids": "all",
  "model": "example-new-model",
  "protocol": "responses",
  "rounds": 2,
  "concurrency": 4,
  "idempotency_key": "example-batch-001",
  "confirm_live": true
}
```

- 只测已上线的 39 条参照渠道时，用 `"target_side":"reference", "channel_ids":"online", "expected_channels":39, "concurrency":"all"` 替换上例中的渠道及并发选择。保持 model、protocol、rounds、幂等键和确认字段。此时不传 reference_channel_id 或 reference_protocol，候选不发送。指标归属 metrics.side=reference。两轮共计划 468 次参照请求。online 限启用且已上线，执行前复核状态。expected_channels 可选，数量不符返回 409，不会提交本批。
- `channel_ids` 也接受不重复的正整数数组或 `"all"`。后者冻结首次提交时的全部启用渠道，含未标记上线的渠道。指定参照时自动从全部候选中排除它。显式列表不能同时含参照 ID。
- 在默认的 `target_side=candidate` 下，不填 `reference_channel_id` 时只发候选请求，参照仅作为旧报告的显示占位，跳过双端 Token 专项。指定该字段则每个候选都与同一真实参照独立成对，按既有可信绑定规则执行 Token 专项。可另传 `reference_protocol`，默认跟随候选。参照不可用不会静默降为单端。批量不写入飞书准入登记。
- 默认 2 轮，首轮预热。1 轮时全部计入结果。每轮同批各渠道收到相同的六道题及变体。N 个渠道、R 轮时，单端计划 6×N×R 次，双端为 12×N×R 次，另有符合条件的 Token 专项。注意参照端也可能同时收到 N 路请求。
- `concurrency` 默认为 4，正整数限制本批在运行的候选任务数，`"all"` 让全部目标渠道并发运行。各渠道内部仍按轮次依次出题。可选进程环境变量 `EVAL_ADMISSION_BATCH_LIMIT` 缺省或 0 表示不额外限制，正整数限制所有批次共享的运行槽位。单批要求超过上限返回 422，多批合计超限时等空位。并发启动不保证网络同时到达。普通双端 FIFO 独立于批量执行。
- 一批一个唯一幂等键。网络中断按完全相同参数、同一键重试，改变请求需换键。相同键不同参数返回 409。已提交的任务不会重发。进程重启时重新核验请求合同和渠道连接，已发未确认步骤记 unknown。连接变化需新建任务。
- 返回 202 和 `batch_id`。每 2–5 秒调用 `GET /admission/batches/{batch_id}` 直到 `done=true`。检查 counts 和每个 item 的 state。rejected 表示渠道无法入队，not_submitted 表示提交中断尚未创建，按原键重试或取消。succeeded 仅表示执行结束，逐题看 metrics 的 planned、observed、ok 和 questions。双端另看 metrics.reference，候选与参照分开判断。时间单位毫秒，缺失不代表零。成功返回不保证答对。
- `POST /admission/batches/{batch_id}/cancel` 停止整批，已发送的请求可能计费。单项使用 `POST /runs/admission/{task_id}/cancel`。普通、已存渠道批量和临时分组准入合计保留最近 100 份完整报告。第 101 份保存时移除最早一份，不影响活跃任务。删除或移除后，批次仍保留无正文的逐题指标和历史编号，`report_removed=true` 表示正文不可再打开。授权查看原有报告使用 `/admission/api/reports/{report_id}`（相对站点根），不要把报告正文复制到开发日志。

## 绘图与复测

普通、批量、临时准入均可传严格布尔值 `drawing_probe`，默认 false。开启后每轮每端在原六题后追加两道绘图题，总时限分别为 300 秒。核对费用后，同时提交 `"drawing_probe": true` 和整数 `"drawing_max_output_tokens": 32768` 才使用每幅 32768 的上限。省略额度或传 null 时每幅保持 8192，其他数值、字符串、布尔值或未开启绘图却指定额度均返回 422。原六题的参数与幂等摘要不变。

临时批次可传 `offer_recheck` 请求在成功后暂存候选 Key 等待选择，该选项本身不预约。复测由工作台鉴权的独立预览与确认接口完成。预览给出 `requests`、`max_requests`、`max_output_limit`、`drawing_max_output_tokens` 与 `trace_requests`。确认须同时回传预算及原预览指纹。含 ModelTrace v6 和断线重试最多 11 次，详见 [满血检测](fullblood.md)。

新绘图批次在预留名单时绑定每题输出额度。升级前已预留的普通渠道批次和临时分组批次，使用原参数和幂等键补齐时仍按每幅 8192 个输出 Token 执行，即使当时尚未入队任何一项。原单任务也可按相同参数和幂等键取回。修改参数仍返回 HTTP 409。请勿换键尝试恢复原批次。

## 临时分组准入

[Edge 扩展](edge-key-creator.md) 使用 `POST /admission/temporary`。传入同一上游的 HTTPS `base_url`，以及 1 至 100 项 `candidates` 数组，每项包含非空 `name` 与 `api_key`，名称和密钥分别去重。真实凭据仅在受信任的运行环境中注入。另传 `model`、`protocol`、`rounds`、`concurrency`、`idempotency_key` 和明确授权的 `confirm_live`，语义与上述批量准入一致。不传 `channel_ids`。默认参照占位不发送，不需要预先登记任何渠道。可选 `reference_channel_id` 使用已启用的真实参照，协议与候选相同。

返回 202，复用批次查询和取消接口。响应的 `items[].channel_id` 使用 -1、-2 等批内编号对应输入顺序，不可作为渠道库 ID。候选 Key 不写入渠道库或任务正文。重启后缺少凭据的任务等待原请求按相同幂等键恢复，变更密钥或参数会冲突。不要以新键重复发起结果不明的请求。报告链接为 `/admission/?report=<report_id>`，沿用工作台报告保留规则。

已选择登记分组的扩展传 `collection` 和每项的 `stock_id`（各 32 位小写十六进制标识），必须与已确认的来源、组名和倍率一致。未登记不传。测试不要求先写入公共渠道，审核也不会自动写入。

## 其他操作

| 方法与路径 | 行为 |
| --- | --- |
| POST /admission | 单个已存候选与必填参照，普通 FIFO，按原流程登记飞书，提交带唯一 idempotency_key |
| POST /candy | 单次同步糖果题，按已登记模型和渠道映射发送，不执行 ModelTrace 或启停。answer_correct 为空表示无法判断 |
| POST /protocol/preview | 提供 models 字符串列表和可选 channel_id，获取 fingerprint 和请求数量 |
| POST /protocol | 同一计划附 preview_fingerprint，默认 mock。live 须指定渠道并确认，预览过期则重新预览 |
| POST /stability | 以 schedule_id 触发已有计划，分层计划处理今日时段，可能发送原有通知，不创建计划 |
| GET /runs/{kind}/{run_id} | kind 为 admission、protocol 或 stability。按原模块状态轮询，detail=true 取摘要 |
| POST /runs/{kind}/{run_id}/cancel | 回读原模块状态，稳定性只支持可取消的分层计划 |

除准入外，提交超时请先核实原任务，避免重复消费。401 检查登录，403 检查访问来源，404 检查资源和工作台启动模式，409 检查幂等键或活动任务，422 检查字段、渠道、预览及确认。验证入口为隔离环境的 `python -m unittest tests.test_ai_api tests.test_admission_queue` 和 `python scripts/verify_admission.py --output <新建仓外目录>`，均只用本地夹具。
