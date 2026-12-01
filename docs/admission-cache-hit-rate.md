# 准入测试缓存命中率

准入测试只展示上游响应明确报告的缓存字段。Gemini 原生协议读取 `usageMetadata`，其他协议读取 `usage`。缺失值保持 `null`，不解释为 0%。缓存信息是技术证据，不参与自动准入结论。

## 各协议的字段口径

| 协议 | 输入 Token | 缓存命中 | 缓存写入 | 命中率分母 |
| --- | --- | --- | --- | --- |
| OpenAI Chat Completions | `prompt_tokens` | `prompt_tokens_details.cached_tokens` | 未使用 | `prompt_tokens`（已包含缓存命中 Token） |
| OpenAI Responses | `input_tokens` | `input_tokens_details.cached_tokens` | 未使用 | `input_tokens`（已包含缓存命中 Token） |
| Anthropic Messages | `input_tokens`（未缓存输入） | `cache_read_input_tokens` | `cache_creation_input_tokens` | `input_tokens + cache_read_input_tokens + cache_creation_input_tokens` |
| Gemini 原生 | `promptTokenCount` | `cachedContentTokenCount` | 未提供 | `promptTokenCount`（已包含缓存命中 Token） |

公式为：

- OpenAI Chat/Responses：`cached_tokens / input_tokens`。
- Anthropic Messages：`cache_read_input_tokens / (input_tokens + cache_read_input_tokens + cache_creation_input_tokens)`。
- Gemini 原生的命中率为 `cachedContentTokenCount / promptTokenCount`。

Anthropic 的 `cache_creation_input_tokens` 是缓存写入，不计入命中 Token；它只进入分母。OpenAI 的 `input_tokens` 已包含缓存 Token，不再把 `cached_tokens` 加回分母。

## 报告展示

- 每个已观测请求的技术证据展示缓存命中 Token、缓存写入 Token、命中率分母、命中率、字段状态和口径。汇总样本限定为非预热（`round_role=evaluated`）、`cache_status=reported`、命中量有效且分母为正的已观测请求；字段有效不以 `ok=true` 为前提，失败请求若已采集到合法 usage 也可计入，业务失败状态不变。并非所有失败响应都能采集 usage；缺失字段及 `unknown` 未确认请求不补造缓存数据，也不按零命中计入。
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
