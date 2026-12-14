# 准入测试缓存命中率

准入测试只展示上游响应明确报告的缓存字段。Gemini 原生协议读取 `usageMetadata`，其他协议读取 `usage`。缺失值保持 `null`，不解释为 0%。缓存信息是技术证据，不参与自动准入结论。

## 各协议的字段口径

| 协议 | 输入 Token | 缓存命中 | 缓存写入 | 命中率分母 |
| --- | --- | --- | --- | --- |
| OpenAI Chat Completions | `prompt_tokens` | `prompt_tokens_details.cached_tokens` | 未使用 | `prompt_tokens`（已包含缓存命中 Token） |
| OpenAI Responses | `input_tokens` | `input_tokens_details.cached_tokens` | 兼容网关可选的 `input_tokens_details.cache_write_tokens` | `input_tokens`（已包含缓存命中 Token） |
| Anthropic Messages | `input_tokens`（未缓存输入） | `cache_read_input_tokens` | `cache_creation_input_tokens` | `input_tokens + cache_read_input_tokens + cache_creation_input_tokens` |
| Gemini 原生 | `promptTokenCount` | `cachedContentTokenCount` | 未提供 | `promptTokenCount`（已包含缓存命中 Token） |

公式为：

- OpenAI Chat/Responses：`cached_tokens / input_tokens`。
- Anthropic Messages：`cache_read_input_tokens / (input_tokens + cache_read_input_tokens + cache_creation_input_tokens)`。
- Gemini 原生的命中率为 `cachedContentTokenCount / promptTokenCount`。

Anthropic 的 `cache_creation_input_tokens` 是缓存写入，不计入命中 Token；它只进入分母。OpenAI 的输入总量已包含缓存 Token，命中和可选写入均不再加回分母。Responses 兼容网关若明确上报写入量，按同一输入总量计算写入占比，未上报时保持 `null`。

## 报告展示

- 技术证据保留上游报告的命中、写入、分母、比率和字段状态。汇总仅计入正式轮正常完成且有正文的请求。还需满足 `cache_status=reported`、分母为正整数、命中与可选写入均合法且合计不超过分母。同端同题同轮的重复记录、用量冲突、拒答、截断、断流、失败和未确认请求均不计入。
- `observed_requests` 是正式轮观测记录数，`reported_requests` 是实际计入数，`excluded_requests` 是有上报值但未通过上述检查的数量。仅有被排除的上报值时，汇总状态为 `excluded`，各比率保持 `null`。历史报告重新读取时会核对已有的结束原因、用量和回答。含回答列表的报告要求同端同题同轮有且仅有一份非空正文，回答不能标为预热，双方提供的题对编号和题目变体必须一致。旧的纯测量投影按保留字段检查，原始记录不回写。
- Chat 流式文本需同时收到 `finish_reason=stop` 和 `[DONE]`，非流式完整消息需有正常结束原因。Messages 流需有 `end_turn` 或 `stop_sequence` 及 `message_stop`，兼容有结束原因的完整消息快照。Responses 只从终态的 `response.usage` 取数，前置事件的用量保留在技术原文中。响应 ID 冲突、重复终态和结束后的数据均会使本次结果失效。所有准入协议都拒绝 HTTP 跳转。
- 历史重算按记录中的实际响应格式核对结束原因和输入分母。例如旧版 Messages 把单独的 `message_stop` 记为 `stop`，这类记录可查原文，但不计入缓存汇总。未保存格式的旧投影只核对已有字段。正式轮先按端、轮次和题号查重，重复项即使漏填轮次角色或错标为预热也不能计入。
- 上游明确提供输出角色时，Chat、Messages 和 Responses 的消息应来自 `assistant`，Gemini 原生应来自 `model`。省略角色的兼容响应仍按其余证据判定。单个事件内和跨事件的用量都要核对，重复上报不累加，只有输出量的补充事件不会清空已有输入量。
- 概览和普通版报告按候选端、参照端分别展示；多题汇总使用输入 Token 加权，而不是简单平均每题百分比。首轮预热不计入汇总。
- `difference` 是候选端命中率减去参照端命中率；任一端缺失时保持 `null`。
- 报告同时提供请求级缓存复用率：上述汇总样本中 `cache_request_hit=true` 的请求数 / 上述汇总样本请求数；`cache_read=0` 明确表示该请求未命中，不是缺失。
- 报告同时提供缓存写入占比：`cache_write_input_tokens / cache_total_input_tokens`。OpenAI 未报告写入字段时保持 `null`；Anthropic 按 `cache_creation_input_tokens / 完整分母` 计算。汇总样本存在缺失写入量时，写入总量及占比保持 `null`。
- `cache_status=not_reported` 表示没有可读的输入 usage；`unavailable` 表示有输入 Token 但上游没有缓存字段；`invalid` 表示字段非法、超界、缓存字段不成对或分母为零；这些状态都不能转成 0%。

缓存命中率只说明上游本次响应报告了什么，不能证明缓存实际生效、计费金额或供应商内部路由。真实供应商验证仍须单独授权并保留原始上游证据边界。

## Responses 续接验收

这一专项与普通准入报告分开。页面仅显示模式说明；`POST /admission/api/cache-acceptance/evaluate` 只评估已采集、去敏证据，不发请求、不接收凭据、不修改渠道。旧的平铺事件可计算诊断统计，但因缺会话、参照与续接证据，一律只返回「待复测」。

每组 `candidate_sessions` / `reference_sessions` 按模式提交完整事件。事件需有不重复的会话标识 `session_id` 和响应标识 `response.id`（投影可用 `response_id`）。每个非首轮需给一条 `prefix_evidence`：`side`、从零开始的 `session_index` 与 `turn_index`、`response_id`、`previous_response_id`、前后请求的有序前缀片段及固定配置指纹。片段可用按相同规则计算的摘要，不需上传原文。固定配置指纹排除账号与地址，在对照端使用相同协议、模型、请求参数和采样条件。首轮不算续接；来源和采样过程仍需独立留证，评估器不会把上报数据当作供应商身份认证。

需要参照的模式中，参照须达到普通档命中线并且没有异常零命中，固定账号模式仍不需要参照。参照明细 `reference_samples` 继续返回数组，数量另见 `reference_sample_count`。

原生事件与投影同时提供时，两者的终态、标识、用量和已提供的最终正文必须相符。解析器用 `final_content=null` 表示没有终态正文快照，显式空白正文不可计入。原生事件带有 `output` 时，拒答、空正文和未完成的消息都不会纳入。

会话、轮次、前后响应 ID 和固定配置必须连贯，前缀比对保留 JSON 类型和对象字段顺序。每个续接都须提供指向上一轮的前缀证据。网关可省略 `previous_response_id` 或返回 `null`。如果事件外层或 `response` 内部给出该字段，所有非空值都必须是与上一轮响应 ID 一致的非空白字符串。空字符串、字段冲突或断链在解析后仍会导致待复测。

计划、观测和用量有效的续接数量分别由 `planned_continuations`、`observed_continuations` 和 `valid_continuations` 返回。`continuation_rate` 供诊断使用，证据齐全且参照合格时才返回 `admitted_continuation_rate`，否则该值为 `null` 且结论为「待复测」。
