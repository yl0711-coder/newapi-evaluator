# 生图模型质量测试

工作台路径为 `/image-quality/`。也可用 `python run.py --app image-quality` 单独启动，默认端口 8097。运行数据目录按根正式规则设置在仓库外的隔离目录。

## 单渠道与多渠道

1. 选择 GPT Images 或 Gemini，选预设或点“手动填写”输入模型 ID。填入渠道地址，也可点“填入官方地址”。更换地址或协议会清空 Key。预设来自本地建议列表，未验证渠道权限或型号可用性。
2. 填写提示词、规格和临时 Key，逐次勾选费用确认。点“生成样本”只执行当前表单。若渠道只返回图片链接，可在提交前另选允许读取链接。
3. 点“增加渠道”创建另一套表单。新表单复制渠道 1 的模型、规格、提示词和高清设置，地址、Key 和授权留空。每组可选不同协议、模型和渠道。默认同步提示词，关闭后可分别填写。重新开启时采用渠道 1 的内容。改动提示词会取消受影响表单的确认。
4. 各组均填妥并确认后，点“同时生成”。浏览器先检查所有表单，再为每组并发提交一次独立请求，各自可能计费。单路失败或取消不会重试或撤回其他路。停止等待不等于上游停算或退费。提交后立即清空对应 Key 和两项确认。
5. 每页最多 6 个渠道，本轮最多 6 个样本，等待中的任务也占位。结果按提交顺序排列，同批按渠道顺序。移除表单不删除已出样本。有两张成功图片时可切到“只看图片”，点图在新标签页查看原尺寸。下载前可按提示词遵循、构图、细节打 1 到 5 分。清空本轮会释放图片，刷新清空全部样本和评分。后端不提供历史。

## 地址与请求

GET `/image-quality/api/options` 返回静态模型建议、Gemini 规格和解码默认值。该操作不访问上游。POST `/image-quality/api/generate` 每次提交一个渠道的 JSON，未传协议与型号时保留原有 GPT Images 行为。

| 字段 | 取值与用途 |
| --- | --- |
| `protocol` | `openai-images`（默认）或 `gemini` |
| `base_url`、`url_mode` | HTTP(S) 根地址、版本前缀或完整地址。默认 `auto` 补全常用路径，`exact` 保留自定义路径及末尾斜杠。禁止在地址中包含用户信息、查询或片段 |
| `model` | 预设与手填同等处理。GPT 默认 `gpt-image-2`，支持带渠道前缀的 ID。Gemini 默认 `gemini-3.1-flash-image`，允许前置 `models/`，实际 ID 必须是单个安全路径段。ID 最长 160 字符 |
| `api_key`、`prompt` | 临时 Key 和非空提示词。仅在本次请求内使用 |
| `size`、`quality` | 仅 GPT。尺寸支持 1024x1536（默认）、1536x1024、1024x1024、3840x2160、2160x3840、auto。质量支持 high（默认）、medium、low、xhigh、max、auto，部分模型仅支持其中几项 |
| `aspect_ratio`、`image_size` | 仅 Gemini。可选宽高比和 512、1K、2K、4K 档位，留空由模型决定 |
| `timeout_seconds` | 每个渠道总等待上限 1 至 600 秒，默认 600 秒，含可选取图和解码 |
| `confirm_live` | 每次必须显式传布尔值 true |
| `fetch_image_url` | 默认 false。仅原生响应只返回链接时，true 允许额外一次图片 GET |
| `decode_limits` | 可选本地接收和解码预算，不影响请求模型和生成规格，不传给上游 |

- [GPT Images](https://developers.openai.com/api/reference/resources/images/methods/generate/) 的根地址补全为 `/v1/images/generations`，已有版本前缀时追加 `/images/generations`。完整路径可直接使用。采用 Bearer 鉴权，发送 model、prompt、size、quality、output_format=png、n=1。
- [Gemini generateContent](https://aistudio.google.com/api-reference/generate-content) 的根地址补全为 `/v1beta/models/{model}:generateContent`，已有版本前缀时沿用该前缀。使用 `x-goog-api-key`，提示词进入 `contents[].parts[].text`，`generationConfig.responseModalities` 为 TEXT 和 IMAGE，按需设置 `imageConfig.aspectRatio` 和 `imageConfig.imageSize`。[模型规格](https://aistudio.google.com/docs/image-generation) 因型号而异。完整路径中的模型须与选择一致，也可在路径里使用一次 `{model}`，例如 `/proxy/v2/models/{model}:generateContent`。不把 Key 放进查询串。

内网及回环生成端点须由部署者在 `PLATFORM_EGRESS_ALLOWLIST` 中明确放行。生产连接均在实际建连时校验解析地址并固定 IP。禁止代理、重定向和重试。开发验证只用隔离 Mock。

## 上游返回与高清原图

- GPT 读取唯一的 `data[].b64_json`，仅有 `data[].url` 时标记为链接。Gemini 在唯一候选的 `content.parts` 中读取 `inlineData.data` 或 `fileData.fileUri`，也兼容下划线字段名。忽略文本及思考图片。明确拦截、生成未完成、未返回唯一图片均不会当作成功。
- 链接默认返回 `image_url_only`。另行允许时只向 443 端口上的公网 HTTPS 地址发送一次 GET。独立客户端不继承生成凭据、Cookie、Referer 或部署内网白名单。拒绝私网、混合 DNS、携带调用凭据或提示词的链接及重定向。上游链接和签名不进页面或指标。
- 在“高清图片设置”按渠道调整接收保护。默认最长边 12288 像素、2500 万像素、原图 96 MiB，允许 5504×3072、5440×3060、3840×2161 等实际尺寸。配置 `decode_limits.max_edge`、`max_megapixels`、`max_image_mib` 分别为整数 1 至 16384、1 至 40、1 至 160。JSON 上限为原图字节数按 Base64 展开后加 2 MiB，默认 130 MiB。调高会增加内存使用，工作进程同时最多执行两份图片解码。
- 文件大小、总像素和最长边分别检查。超出像素或长边时，诊断附带图片尺寸和触发项。只要通过安全检查，规格差异不影响出图。保留解码像素和宽高，不缩放、不裁切。GPT 指定像素时报告是否精确匹配，自动尺寸及 Gemini 档位的 `size_matches` 为 null。
- 仅接收静态 PNG 和声明为 JPEG 的 RGB 或灰度图，校验文件类型、清除元数据后输出 PNG。JPEG 按 EXIF 方向纠正，保留解码后的像素。PNG 支持 1/2/4/8 位及 16 位灰度，保留透明度和安全的 gAMA/cHRM/sRGB 数值色彩参数，去除文本、压缩流尾随内容和未使用调色板。明确拒绝不支持的 16 位彩色、ICC/HDR、动画、sBIT/bKGD 等特征。

## 状态和证据

输入无效返回 422，未确认返回 400。工作台 HTTP 200 只表示完成处理，实际结果看 `status`、`http_status` 和 `error_code`。非成功上游 HTTP 状态在收到头部后即分类，不读取错误正文。意外的 SSE、JSON 语法错误、传输中断、无图及链接读取失败分别报告。发现 JSON 文档边界时立即用标准解析器检查并结束读取。已收到的额外非空内容会报错，不等待 HTTP 分块尾标或后续文档。`json_complete` 只表示 JSON 已收齐，`transport_eof` 表示读到传输结束。

`upstream_seconds` 截至收到待解析 JSON，`total_seconds` 包括本地校验与处理，均以秒计，不含页面渲染。诊断分别记录生成响应和可选取图的状态与字节数。响应证据仅列已识别的字段名、有限规格、计数、图片来源、实际像素、清洗前后各自的 SHA256 等白名单信息。Gemini 的 promptTokenCount、candidatesTokenCount、totalTokenCount 分别对应输入、候选输出和总 token，未报告时不推算。上游型号、请求编号与用量仅作自报证据，不能据此认证模型身份或账单。

导出指标包含本地渠道序号和人工评分，不含 Key、地址、提示词、图片载荷、改写文本、任务 ID 或上游原文。编号仅用于本页对照。图片只在内存中处理，可单独下载去元数据的 PNG。

## 运行诊断

image_quality.progress 日志仅输出服务端生成的 sample_id、UTC 开始时间、固定事件与阶段、HTTP 状态、字节数、耗时和固定错误分类。正常完成、超时和客户端取消均记录最后阶段；不输出输入、原始响应、图片、返回模型名或上游请求编号。默认写标准错误，部署者可将该命名 logger 接到仓库外有界滚动日志。日志用于定位接收/解析/图片处理卡点，不提供图片恢复或后端样本历史。此前未记录的请求不能事后还原。

## 只读检查

在本项目解释器和仓库外隔离环境中执行：

    python -m features.image_quality inspect-config --config tests/fixtures/image_quality/config.json

输出协议、所选模型、脱敏主机别名、配置指纹、参数与时间，不读取凭据、不发请求、不创建计划。用户配置文件也只接受 Settings 字段；不要在该配置中保存 Key 或 Prompt。

开发与独立验收入口及全部测试清单见 ../../docs/image-quality-testing.md。
