# Eval 一键准入与持续监控设计

本文是 `admission-run/v1` 的设计与第一阶段实现说明。它在现有准入、模型覆盖、稳定性、报告、历史、导出和队列能力之上增加统一的 run 合同。现有六题准入路径继续可用，旧报告继续可读，本合同不会替换既有报告格式。

当前第一阶段已经落地以下内容

- `features/admission/control_plane.py` 提供不可执行副作用的 manifest、状态机、attempt、metric、event、适配器、Terminal-Bench 执行器、官方判分器和通知接口。
- `GET /api/admission/control-plane/meta` 提供只读合同元数据。
- `configs/admission/one-click.yaml` 提供无凭据配置模板。
- `tests/test_admission_control_plane.py` 覆盖任务集合、URL 校验、状态转换、重试预算、结论门禁和安全元数据。

执行器、真实协议请求、Terminal-Bench 沙箱和飞书发送仍是后续阶段。默认执行方式保持 Mock，任何真实上游都必须通过独立授权和安全门禁。

## 一、现有能力与缺口

### 已有能力

| 范围 | 当前能力 | 兼容约束 |
| --- | --- | --- |
| 准入队列 | 服务端持有任务生命周期，FIFO、幂等、检查点、取消、重启恢复和事件订阅已经存在 | 不能因为新增 run 而删除 `/api/jobs`、报告查询、历史和导出 |
| 协议 | OpenAI Chat Completions、OpenAI Responses、Anthropic Messages 和 Gemini 相关解析路径已经存在 | GPT-6 Astra 固定 Responses、low、4096，完整结束事件才算成功 |
| 报告 | 逐题测量、回答、可见推理、原始响应脱敏、技术 JSON/HTML、普通摘要和 4 MiB 保存边界已经存在 | 新 run 只增加引用和摘要，不重写旧报告 |
| 缓存 | 成功完整 usage 才进入缓存命中率分母，缺失和非法值不当作零 | 继续区分技术观测、正式统计和不可采信证据 |
| 模型覆盖 | 常用模型目录、协议匹配、最近 5 个独立批次和稳定状态已有实现 | 目录声明不等于真实身份或质量证明 |
| 稳定性 | 分层计划、定时采样、异常分类、unknown 不重发、飞书分片通知和历史保留已有实现 | 新观察器不能抢占既有调度器或改变旧计划语义 |
| Monitor 控制面 | 签名、租约、发送许可、attempt 账本、预算保留和结果游标已有本地合同 | 仍只允许本地合成或显式受控 live 门禁 |
| 凭据 | 临时 Key 不进入报告正文，公共渠道 Key 由注册表加密保存，既有出站守卫和脱敏工具可复用 | 新 manifest、事件、日志、飞书消息都只能保存指纹或引用 |

### 缺口

| 缺口 | 影响 | 本设计的处理 |
| --- | --- | --- |
| 没有独立的一键 run 合同 | URL、Key、模型输入无法统一冻结为可恢复的执行身份 | 新增 `RunManifest` 和不可变版本指纹 |
| 现有题集不是 Terminal-Bench 任务合同 | 无法按 3 主任务、2 控制题和沙箱资源进行准入 | 固定任务集合、任务版本、判分器版本和串行执行器接口 |
| 状态与 attempt 语义分散 | 取消、暂停、未知请求和重试容易混淆 | run、step、attempt、event 四层账本及显式状态机 |
| 没有统一判分入口 | 模型失败可能被执行器异常吞掉 | 官方判分器只接收受控执行结果，判分错误与基础设施错误分开 |
| 稳定性、延迟、缓存没有统一门槛 | 运行结论难以解释或被缺失值污染 | 指标分母、缺失语义、低样本和阈值全部写入 manifest |
| 页面状态接口没有统一事件序列 | 刷新或断线时可能丢进度 | 事件序号、快照接口、增量事件接口和代次围栏 |
| 飞书现有写入以记录为主 | 不能安全地控制暂停、恢复和查看 run | outbox 卡片、签名控制动作和无凭据摘要 |
| 容器资源约束尚未进入准入合同 | 可能并发启动多个 Terminal-Bench 沙箱 | 固定 2 CPU、4 GiB、串行信号量和运行级清理配额 |

## 二、Run 状态机

### Run 状态

`created` 是仅含输入指纹的初始状态。所有 run 先经过 `preflight_running`，之后只能进入 `preflight_failed` 或 `queued`。排队后进入 `running`，执行中可以 `paused`、`cancelling`、`observing` 或 `concluding`。最终状态包括 `passed`、`failed`、`incomplete`、`cancelled`、`unknown`、`timeout` 和 `infrastructure_error`。

允许的主要转换如下

```text
created -> preflight_running
preflight_running -> preflight_failed | queued
queued -> running | cancelled
running -> paused | cancelling | observing | concluding | failed | unknown | timeout | infrastructure_error
paused -> running | cancelling | cancelled
cancelling -> cancelled | unknown
observing -> paused | cancelling | concluding | failed | unknown | timeout | infrastructure_error
concluding -> passed | failed | incomplete | unknown | timeout | infrastructure_error
```

终态不可再次转换。取消在未领取前直接得到 `cancelled`。已发请求在取消时没有确认结果，必须保留对应 attempt 为 `unknown`，不能把取消伪装为模型失败或成功。

### Step 与 Attempt 状态

每个 run 由以下 step 组成

1. `input_snapshot`
2. `preflight`
3. `protocol_probe`
4. `terminal_bench_main`
5. `terminal_bench_control`
6. `official_grading`
7. `stability_observation`
8. `conclusion`
9. `notification`

step 可以是 `not_started`、`running`、`paused`、`succeeded`、`failed`、`blocked`、`cancelled`、`unknown`、`timeout` 或 `infrastructure_error`。

attempt 可以是 `planned`、`leased`、`sending`、`passed`、`model_failed`、`timeout`、`infrastructure_error`、`cancelled`、`unknown` 或 `not_sent`。attempt 一旦进入 `sending`，重启后未确认结果只能恢复为 `unknown`，不得自动重发。

## 三、Run manifest

manifest 是任务创建时冻结的输入与执行合同。它必须包含以下字段

```json
{
  "schema_version": "admission-manifest/v1",
  "run_id": "run-...",
  "idempotency_key": "...",
  "created_at": "2026-12-22T00:00:00.000Z",
  "target": {
    "url": "https://provider.example/v1",
    "model": "gpt-6-astra",
    "family": "gpt",
    "protocol_hint": "openai_responses",
    "key_fingerprint": "sha256:...",
    "credential_ref": "memory"
  },
  "tasks": [],
  "task_set_version": "terminal-bench-admission/v1",
  "scorer_version": "official-grader/v1",
  "resources": {},
  "thresholds": {},
  "live_authorized": false,
  "safety_gate_id": "mock-only"
}
```

原始 API Key 只能存在于进程内的 credential lease 或已授权的密钥存储。manifest、SQLite、事件、报告、日志和飞书数据只保存 `key_fingerprint` 与 `credential_ref`。`manifest_hash` 由脱敏后的规范 JSON 计算，作为恢复和幂等的版本围栏。

任务必须按以下顺序冻结

| 位置 | 任务 | 类型 |
| --- | --- | --- |
| 1 | `cancel-async-tasks` | 主任务 |
| 2 | `path-tracing-reverse` | 主任务 |
| 3 | `regex-chess` | 主任务 |
| 4 | 固定全通过池选题 | 控制题 |
| 5 | 固定全通过池选题 | 控制题 |

控制题必须来自固定池，不能与自身重复，不能被用户输入替换。实际选择以 `sha256(run_id:task_id)` 排序后取前两项，保证同一 run 可重建而不同 run 有稳定的随机化。任务版本、输入快照、沙箱镜像摘要和判分器版本变化都必须产生新 manifest，旧检查点拒绝恢复。

## 四、输入与预检

页面只要求填写 URL、API Key 和模型名称。提交后执行以下只读或受门禁控制的步骤

1. 规范化 URL，只接受 HTTP/HTTPS。拒绝用户名、密码、查询参数、片段、控制字符和超长值。
2. 解析主机并执行 SSRF 检查。默认只允许本地 Mock。live 模式需要显式 `confirm_live`、目标白名单、网络出口许可和一次性安全门禁。
3. 禁止自动跟随重定向。若业务明确允许重定向，每一跳都重新执行 DNS、IP、协议、端口、主机白名单和私网地址检查。
4. 根据模型名称推断 GPT、Claude 或 Gemini，并记录推断依据。未知家族进入 `blocked`，不会猜测协议。
5. 选择协议适配器，执行一次无重试协议探测。探测只验证响应格式、结束语义和目标模型字段，不证明模型身份、账单或生产可用性。
6. 冻结 manifest 和任务版本，计算 `manifest_hash`，再进入队列。

预检错误分成 `invalid_input`、`ssrf_denied`、`redirect_denied`、`protocol_unsupported`、`model_family_unknown`、`live_authorization_missing` 和 `target_unreachable`。预检失败不产生 Terminal-Bench 沙箱、不产生上游请求，也不产生伪造 attempt。

## 五、协议适配边界

三个模型家族共用 run、任务、指标、判分、稳定性和通知流程。差异只留在适配器。

| 家族 | 默认协议 | 请求边界 | 成功结束语义 |
| --- | --- | --- | --- |
| GPT | `openai_responses`，其他 GPT 可使用 `openai_chat` | Responses 使用 `input`、`instructions`、`stream`、`store:false` 和固定额度。Chat 使用现有 Chat Completions 适配 | Responses 必须收到完整 `response.completed`，Chat 必须有合法结束字段 |
| Claude | `anthropic_messages` | `x-api-key`、`anthropic-version`、Messages 内容块和 `max_tokens` | 必须有完整 `message_stop` 或等价合法终态，内容块格式可解析 |
| Gemini | `gemini_native`，兼容端点才使用 `gemini_openai` | 原生 Gemini 路径使用其模型资源和安全反馈。OpenAI 兼容路径不得冒充原生协议 | 必须有可解析候选内容、合法 finish reason 和无阻断安全反馈 |

适配器接口只负责 `build_request`、`parse_response` 和 `classify_error`。它不能决定准入结论、重试基础设施异常、写飞书或修改生产路由。协议解析失败归类为 `invalid_response`，上游显式拒答归类为 `model_failed` 或 `upstream_error`，不能写成 `infrastructure_error`。

## 六、Terminal-Bench 任务执行器

执行器接口已经在第一阶段定义，后续实现必须满足以下约束

```python
class TerminalBenchExecutor(Protocol):
    async def prepare(self, manifest: RunManifest) -> str: ...
    async def execute(self, task: TaskSpec, *, run_id: str,
                      sandbox_ref: str, timeout_seconds: int) -> Mapping[str, Any]: ...
    async def cancel(self, run_id: str, *, sandbox_ref: str) -> None: ...
    async def cleanup(self, run_id: str, *, sandbox_ref: str) -> None: ...
```

执行器使用全局串行信号量，最多一个 Terminal-Bench 沙箱同时运行。每个 run 固定 2 CPU、4 GiB 内存、磁盘配额和任务/总时限。沙箱工作目录必须带 run_id，实际路径经过 `realpath` 后确认仍在分配目录内。清理只删除本次 run 创建的目录、临时容器和子进程，清理失败保留证据并阻止无条件通过。

执行结果只返回受限结构化摘要，例如退出状态、测试计数、工作区摘要、日志引用和资源指标。原始模型请求、响应正文和 Key 不进入开发日志。产品报告是否展示人工判断所需正文，继续服从现有报告规则与授权边界。

## 七、官方判分器

判分器接口如下

```python
class OfficialGrader(Protocol):
    async def grade(self, task: TaskSpec, execution: Mapping[str, Any], *, run_id: str) -> GradeResult: ...
```

判分器版本与任务版本写入每条 GradeResult。判分器必须在本地或受控沙箱中运行，输入使用任务工作区快照和执行摘要，网络默认关闭。判分器异常是 `grader_error`，模型输出不满足题目是 `model_failed`，执行器无法创建或维护沙箱是 `infrastructure_error`。判分器不得依据“返回 HTTP 200”或回答中出现某个数字直接通过。

## 八、重试、取消、暂停、恢复和未知状态

- 只有证据明确属于基础设施异常时才允许自动重试，最多一次。
- 模型拒答、错误答案、格式不符、工具使用错误和官方判分失败不自动重试。
- 超时、unknown 和 infrastructure_error 永远不能直接得到 `passed`。即使一次重试成功，原始异常仍保留在 attempt 账本，结论按 manifest 的严格门禁处理。
- 取消先持久化取消意图，再通知执行器。已发送而未确认的请求变为 `unknown`，不补发。
- 暂停只允许在安全检查点。暂停不撤销已发送请求，不改变截止时间，不删除沙箱。
- 恢复要求 manifest_hash、任务版本、判分器版本、资源合同和凭据引用一致。无法证明的检查点从头开始会产生新 run，而不是复用旧 idempotency key。
- 进程重启后，`planned` 和 `leased` 可安全重建，`sending` 只能标记 `unknown`，`passed`/`model_failed` 等已提交结果保持不变。

## 九、指标

每个指标记录单位、分母、采样条件、起止时间和缺失值语义。

| 指标 | 口径 |
| --- | --- |
| 缓存命中率 | `cache_hit_tokens / cache_total_tokens`。只统计成功、完整 usage 且协议字段合法的样本。缺失、非法、冲突和失败样本不计入分母 |
| 延迟 | 连接耗时、首 token/首事件耗时、总耗时，单位毫秒。报告 p50、p95、p99 和样本数 |
| 错误率 | 分别报告 planned、sent、completed、model_failed、timeout、unknown、infrastructure_error。没有发送的步骤不冒充网络错误 |
| 稳定性 | 观察窗口内成功完成请求数 / 已发送请求数，另报连续失败、超时、断流和未知数。缺失值保持 `null` |
| 资源 | 沙箱 CPU 峰值、内存峰值、磁盘使用量和清理结果。资源测量不能被解释为真实容量证明 |

百分位的低样本结果标记为 `insufficient`。null 不能转换为 0，字符数不能转换为 token 数，客户端在途不能转换为服务端生成并发。

## 十、准入结论

只有以下条件全部满足时才是 `passed`

1. 预检、协议探测和安全门禁通过。
2. 三道主任务和两道控制题都有官方判分结果且全部 `passed`。
3. 没有 `unknown`、`timeout` 或 `infrastructure_error` 的必需 attempt。
4. 缓存、延迟和稳定性指标达到 manifest 阈值，样本量满足最低要求。
5. 没有协议结束异常、凭据泄漏、沙箱清理失败或 manifest 漂移。

其他结论如下

| 结论 | 适用条件 |
| --- | --- |
| `failed` | 模型失败、控制题失败、官方判分失败、协议违规或稳定性/延迟明确未达标 |
| `incomplete` | 证据不足、观察窗口未完成、低样本或存在无法归因的执行缺口 |
| `blocked` | 预检、安全授权、目标白名单或协议识别未通过 |
| `unknown` | 关键请求已发送但结果无法确认。它不能投影为通过 |

结论接口返回主任务和控制题分子/分母、失败原因、指标摘要、manifest_hash、scorer_version 和 notification 状态。飞书发送失败不改变模型结论，但必须显示为 `notification_pending` 或 `notification_failed`。

## 十一、页面流程和实时状态接口

页面流程采用单页向导

```text
填写 URL / API Key / 模型
        ↓
预检与协议识别
        ↓
确认安全门禁与任务快照
        ↓
排队（Terminal-Bench 串行）
        ↓
主任务 1 → 主任务 2 → 主任务 3
        ↓
随机控制题 1 → 随机控制题 2
        ↓
官方判分 → 稳定性观察 → 准入结论 → 飞书通知
```

建议的新接口保持与现有 `/api/jobs` 并存

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/admission/control-plane/meta` | 当前合同、任务集、资源、状态和指标名。已在第一阶段提供 |
| `POST` | `/api/admission/runs` | 提交 URL、Key、模型和一次性 live 授权，返回 run_id、manifest_hash 和脱敏目标 |
| `GET` | `/api/admission/runs/{run_id}` | 返回快照、当前 step、attempt 计数、指标和结论。永不返回 Key |
| `GET` | `/api/admission/runs/{run_id}/events?after=` | 按单调 sequence 获取增量事件 |
| `POST` | `/api/admission/runs/{run_id}/pause` | 在安全检查点请求暂停 |
| `POST` | `/api/admission/runs/{run_id}/resume` | 校验 manifest_hash 后恢复 |
| `POST` | `/api/admission/runs/{run_id}/cancel` | 持久化取消意图并关闭本次沙箱 |
| `GET` | `/api/admission/runs/{run_id}/report` | 复用现有报告查看与导出边界 |

轮询和 SSE 都以 run generation 与事件 sequence 做围栏。旧回包若 generation 不匹配，前端丢弃，不覆盖新状态。断线后先取快照，再从最后 sequence 读取事件。

## 十二、飞书通知与控制按钮

通知默认关闭。启用后使用本地 outbox，发送动作与 run 结论解耦。卡片只包含安全名称、run_id、模型名、协议、任务进度、结论、指标摘要、manifest_hash 前缀和页面链接。

按钮包括 `查看`、`暂停`、`恢复` 和 `取消`。按钮携带短时效、单次 nonce、run_id、动作和签名，服务端重新检查登录、run 状态、manifest_hash 和操作者权限。按钮请求不携带 API Key，也不能直接触达上游。

通知失败进入 `pending`/`failed` outbox 并可重试。飞书异常不能改变准入结果，控制按钮异常也不能绕过本地状态机。

## 十三、资源、超时、磁盘和清理

- Eval 容器固定 2 CPU、4 GiB 内存。Terminal-Bench 以全局串行信号量运行。
- 每个任务有独立超时和 watchdog，总 run 有总时限。超时先停止子进程，再持久化 attempt 结果。
- 工作目录、日志、套接字和临时文件按 run_id 隔离。磁盘超过配额时停止该 step，结论为 `infrastructure_error` 或 `incomplete`。
- 清理顺序是停止子进程、关闭连接、收集受限摘要、删除本次拥有的临时路径、核对 realpath、写清理事件。路径身份不明时停止清理并保留证据。
- 不使用全局 `kill`、无范围 Docker prune 或 `git clean`。已有报告、历史和队列数据库不参与临时清理。

## 十四、安全和凭据

1. URL 预检拒绝用户信息、参数和片段，禁用代理绕过，DNS 解析后的私网、链路本地、回环和云元数据地址默认拒绝。
2. 重定向默认拒绝。显式允许时逐跳复查协议、主机、端口、DNS 和目标白名单。
3. Key 进入 `SecretStr` 或进程内 credential lease，使用后清零引用。持久化只保存指纹和外部密钥引用。
4. 事件、日志、异常、报告和飞书字段统一递归脱敏。禁止记录完整 URL 查询参数、Authorization、Cookie、原始 Key、原始请求和响应正文。
5. 默认 Mock，不读取生产数据库，不自动连接上游，不自动发布。真实请求要求 live 配置、一次性人工确认、目标白名单、独立证据目录和明确停止条件。
6. 模型失败、协议错误、上游拒答和沙箱异常保留独立错误类别。任何分类器都不得把模型失败提升为基础设施异常来获得重试或通过。

## 十五、自动化测试与独立验收

### 第一阶段已覆盖

- URL 规范化和凭据/查询/片段拒绝
- 三主两控任务集合和控制题去重
- 2 CPU、4 GiB 和串行资源合同
- 状态机合法/非法转换和终态不可覆盖
- 基础设施重试最多一次
- unknown、timeout、infrastructure_error 不能得到 passed
- manifest 脱敏、Key 指纹和只读元数据

### 后续必需测试

| 套件 | 重点 |
| --- | --- |
| 单元 | 三个协议适配器、响应终态、SSRF、重定向、脱敏、判分器、指标分母、结论规则 |
| 队列集成 | 任务串行、检查点、取消、暂停恢复、重启 unknown、幂等和并发竞争 |
| 沙箱集成 | 2 CPU/4 GiB、超时、磁盘配额、子进程清理和 Terminal-Bench 任务顺序 |
| 页面浏览器 | 输入、预检错误、实时事件、暂停恢复取消、报告和窄屏布局 |
| 安全 | 静态密钥扫描、日志/事件/报告/飞书脱敏、SSRF 和重定向回环 Mock |
| 全量 | 既有准入、报告、历史、导出、模型覆盖、稳定性、Monitor 和容器组 |
| 独立验收 | 干净 detached SHA、仓外 venv/数据/证据目录、固定 Mock、逐组退出码和失败聚合 |

真实上游和真实飞书不进入普通自动化验证。若需要真实验证，必须另行登记目标、凭据注入方式、请求预算、停止条件和人工接受记录。

## 十六、配置模板

可直接复制的无凭据模板位于 `configs/admission/one-click.yaml`。它覆盖以下字段

- 模型家族、模型名称和协议
- 三道主任务、固定控制题池和所选控制题
- 任务版本和判分器版本
- 2 CPU、4 GiB、磁盘、任务/总超时、Terminal-Bench 串行度
- 基础设施重试次数
- 缓存命中率阈值和统计分母
- p50/p95/p99 延迟阈值和缺失语义
- 稳定性阈值、观察时长、采样间隔和连续失败阈值
- 飞书 outbox、通知状态、控制按钮和禁止发送字段

## 十七、分阶段实施计划

### 阶段 1，数据模型、状态机和接口

已完成纯领域合同、固定任务集、脱敏 manifest、状态机、结论门禁、适配器协议、Terminal-Bench/判分器/通知协议和只读 meta 接口。下一步补充持久化表和 API 请求模型，但保持现有 `/api/jobs` 兼容。

### 阶段 2，执行器和协议适配

实现 GPT、Claude、Gemini 三个 adapter，接入 URL 预检、live gate、统一错误分类和 Terminal-Bench 串行执行器。先在本地 Mock 完成，不发送真实上游请求。

### 阶段 3，官方判分器

实现任务工作区快照、版本绑定、离线官方 grader、结果引用和判分器失败边界。加入三主两控的合成回归，验证模型失败不能变成基础设施异常。

### 阶段 4，页面流程图和实时监控

接入 run 创建、状态快照、增量事件、暂停、恢复、取消、报告链接和窄屏浏览器流程。页面只显示脱敏信息，并保留现有报告和历史入口。

### 阶段 5，稳定性观察和指标

实现观察窗口、缓存/延迟/错误率/稳定性聚合、低样本和 null 语义。观察器复用已有稳定性存储和通知机制，不抢占既有计划资源。

### 阶段 6，飞书控制和交付验收

实现 outbox 卡片、签名控制按钮、重试和送达状态。完成准入专项、完整性专项、容器、浏览器、独立审查和独立验收。没有真实授权时只交付 Mock 证据，不能声称真实模型或真实容量已验证。

每个阶段都要记录修改文件、兼容影响、测试命令、测试结果和未覆盖风险。阶段通过不等于合并、推送、发布或真实请求许可。
