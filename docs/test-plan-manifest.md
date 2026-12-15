# 统一测试清单

`scripts/test_manifest.py` 是开发、准入验收、请求诊断、生图集成验收与工作流控制面专项门禁共用的测试组定义入口。每个测试组固定记录：

- `suite_id`：稳定的测试组身份；
- `command`：实际执行命令；
- `timeout_seconds`：单组时间上限；
- `kind`：结果解析所需的分类。
- `expected_modules`：需要逐模块核对收集的 Python 模块；其他组为空列表。

清单只描述测试，不读取业务数据库、不加载凭据、不发真实请求。以下 `python` 指仓库支持的 Python 3.10+ 解释器；实际测试环境按候选版本安装 `requirements.txt`。查看清单使用：

准入计划开发 26 组、独立 27 组。准入与完整性均包括 `drawing-inspect`、`fullblood-inspect`（各 60 秒）和 `fullblood-browser`（240 秒）。强制收集 `tests.test_fullblood`、`tests.test_fullblood_followup` 和 `tests.test_fullblood_trace`。图形检查使用仓库已登记的 Pillow 和外部 Chromium，详见[完整性清单](integrity-testing.md)。

`integrity` 登记 `channel-monitor-inspect`（60秒）与 `channel-monitor-browser`（180秒），`tests.test_channel_monitor` 进入 Python 非零收集门禁。检查半小时、五次机会及退避、质量2/3轮独立计数、故障与质量统一四条保护、延迟单次连通性复测、本轮完整飞书白名单恢复和先确认补位、多渠道故障持久熔断与全集复验解除，以及管理回读、人工状态、未知请求、确认API和精确目标审计；管理及模型端均使用合成回环服务，飞书只替换外部读取传输。功能与接口见 [渠道自动启停](newapi-channel-monitor.md)。

`integrity` 登记每日报告的 `daily-checks-inspect`（60秒）与 `daily-checks-browser`（180秒），`tests.test_daily_checks` 进入 Python 必需模块门禁。开发35组、独立36组；原报告和消费者回归仍全部执行。每日浏览器使用自有回环模型服务与合成飞书传输，不读真实渠道或发送外部通知。

`admission` 及 `integrity` 登记火山单次验收的 `volcengine-admission-inspect`（60秒）与 `volcengine-admission-browser`（300秒），并要求非零收集 `tests.test_volcengine_admission`。只读检查输出固定11型号、规格和价格合同，零凭据/数据库/网络；浏览器使用隔离服务与合成传输，验证单次生成、媒体/报告、停止和只读恢复，不调用真实方舟接口。

`admission` 及继承它的 `integrity` 还登记飞书渠道组：`feishu-channels-inspect` 执行 `scripts/inspect_feishu_channels.py`（60 秒、零请求）；`feishu-channels-browser` 执行 `scripts/feishu_channels_ui.cjs`（180 秒）。`tests.test_feishu_channels` 纳入 Python 收集门禁，覆盖筛选、加密、幂等、换 Key、下线、分页失败、配置变更和并发取消。浏览器使用独立本地服务，仅将飞书 HTTP 传输替换为合成响应，实际经过设置、读取、持久化和渠道展示。

`admission-queue-browser` 验证共用模型手动保存、刷新和选择，并从 Gemini 预设选用原生协议执行六题双端回环测试，核对请求鉴权、终态报告、用量和三种宽度。准入引擎自测覆盖 Gemini 兼容接口与原生 SSE、输出预算、usage、过滤、截断、断流和跨分片脱敏。原生接口的零发送检查可用 `python -B scripts/inspect_admission.py --model gemini-3.8-flash --protocol gemini --base-url https://generativelanguage.googleapis.com/v1beta`。

```bash
python -B scripts/inspect_test_plan.py admission
python -B scripts/inspect_test_plan.py diagnosis
python -B scripts/inspect_test_plan.py image-quality
python -B scripts/inspect_test_plan.py workflow-control-plane
python -B scripts/inspect_test_plan.py integrity
```

`admission`、`integrity` 或 `diagnosis` 计划追加候选完整 SHA，会显示额外的 `legacy-acceptance` 组；`image-quality` 与 `workflow-control-plane` 不追加该组：

```bash
python -B scripts/inspect_test_plan.py admission --sha <40位完整SHA>
```

清单检查是只读检查，不替代实际测试。实际验证仍必须使用仓库外的新证据目录，并按 `TESTING.md` 记录 `passed`、`failed`、`incomplete` 和 `not_run` 的真实状态。

## 设备证据根

`test_all.py`、`verify_workflow_control_plane.py` 和 `verify_image_quality.py` 共用证据根校验：先取 `--artifact-root`，其次 `EVAL_TEST_ARTIFACT_ROOT`；macOS 未配置时沿用 `/Users/lmurder/Desktop/api中转站/中转站极限测试数据`，其他平台必须显式配置，不回落到源码目录或业务数据目录。

证据根须预先建立、为绝对路径，解析后与仓库不互相包含；`--output` 必须是该根内尚不存在的新子目录。现有目录、符号链接目标落到根外或源码内均拒绝。其他设备/CI 的目录映射仍须符合 [数据隔离规则](ai-rules/CODING.md#g6-数据与执行边界)。配置范式（占位符需替换，证据根需先准备）：

```bash
python -B scripts/verify_workflow_control_plane.py \
  --artifact-root /absolute/external/test-artifacts \
  --output /absolute/external/test-artifacts/workflow-run-001
```

Python 环境来自当前候选的 `requirements.txt`；专项门禁还需要 Node、Playwright 包和可用浏览器。可通过 `PLAYWRIGHT_MODULE` 指定已有包、`PLAYWRIGHT_CHANNEL` 指定已安装浏览器；未准备依赖是 `incomplete`，不能记为“不适用”。这些设备/工具配置不是业务凭据或真实请求授权。

`verify_admission.py` 与 `verify_diagnosis.py` 的外层 CLI 没有新增 `--artifact-root`；它们透传已配置的 `EVAL_TEST_ARTIFACT_ROOT`，让内部 `workbench-python` 使用同一映射。因此在非 macOS 上从这两个入口运行时，先准备仓库外证据根并设置该变量，`--output` 选择根内的新子目录。

已有 Linux 调用方也显式准备隔离根：`.github/workflows/release.yml` 的 `Run automated tests` 步骤要求 `RUNNER_TEMP`，在其中用 `mktemp` 建立 `eval-tests.*`；`Makefile` 的 `test` 目标在 Compose 临时容器的 `/tmp` 建立 `eval-tests.*`。两者都设置 `EVAL_TEST_ARTIFACT_ROOT`、`PYTHONDONTWRITEBYTECODE=1`，并将 `root/evidence` 传给 `test_all.py --output`，测试非零退出会传回调用方。临时容器使用 `--rm`，其 `/tmp` 证据不保证在宿主持久保留；正式验收仍需外置可保留的产物目录。这些配置不等于远程 CI 已运行或覆盖了全部必需组。

## 工作台 Python 执行器

清单中的 `workbench-python` 通过 `scripts/test_all.py --output <新目录>` 执行。执行器内部固定登记四组：`admission-selftest`、`stability-selftest`、`reasoning-selftest` 和 `unittest-discover`。每组在独立进程组中运行，并实施单组超时和 840 秒整体预算；超时只终止该组创建的进程。子进程只继承必要的系统和测试工具环境变量，并使用证据目录下隔离的 `HOME`、临时目录和数据目录，不继承渠道凭据、代理、通知或 Docker 上下文。

`<新目录>/summary.json` 保存总体状态、逐组状态、退出码、执行数量、跳过数量、超时/取消原因和日志路径；每组 stdout/stderr 合并保存为 `<group_id>.log`。`failed` 计数取框架失败/错误记录，不重复累加详细 `FAIL/ERROR` 与同一汇总；`failed_test_count` 另记可识别的唯一失败用例数，无法确认精确计数时由 `failure_count_exact=false` 标明。已知失败优先：即使随后超时、取消、整体预算耗尽或退出状态未知，仍保留 `failed`，同时记录 `reason` 和 `timed_out`。只有执行缺口而无已知失败时为 `incomplete`，未启动组为 `not_run`；其他组成功不能覆盖失败。零用例、必需跳过、非零退出或框架证据不完整不能输出全量成功。不带 `--output` 时仍在有效证据根内运行临时目录，结束后清理，适合本地快速检查。

## 工作流控制面专项门禁

`workflow-control-plane` 固定登记以下六组，使用 `scripts/verify_workflow_control_plane.py --output <新目录>` 执行：

| suite_id | 实际入口 | 单组上限（秒） |
| --- | --- | --- |
| `workflow-python` | `python scripts/verify_workflow_control_plane.py --python-tests` | 900 |
| `workflow-syntax` | `python scripts/diagnosis_syntax.py` | 300 |
| `workflow-security` | `python scripts/repo_security_scan.py .` | 120 |
| `workflow-web` | `node scripts/test_web.js` | 120 |
| `workflow-browser` | `node scripts/model_coverage_ui.cjs` | 300 |
| `monitor-control-browser` | `node scripts/monitor_control_plane_ui.cjs` | 300 |

`workflow-python.expected_modules` 为 `tests.test_model_coverage`、`tests.test_monitor_internal`、`tests.test_monitor_execution`、`tests.test_monitor_transport`、`tests.test_workflow_control_plane`、`tests.test_test_all` 和 `tests.test_test_manifest`。Python 子入口输出 `WORKFLOW_COLLECTION` 与 `WORKFLOW_RESULT`，必须逐模块收集到正数用例、无导入错误、执行数等于注册数且无必需跳过；不能用单一 `OK` 或退出码代替收集核对。语法、安全和浏览器组还核对各自结构化结果及正数检查量；浏览器要求实际本地 `mockRequests>0`。

整体默认预算 1800 秒，可用 `--overall-budget` 配置正有限秒数。执行器预登记六组，用各自隔离的 `HOME`、临时目录和数据目录运行，按有效时限终止自己创建的进程组。每组 stdout/stderr 和退出码写入 `<suite_id>.log` 与 `summary.json`。超时、取消、信号/未知退出及依赖缺口在无已知失败时为 `incomplete`，未运行组为 `not_run`；已有确定失败时该组和总体保持 `failed`，同时保留中断 `reason` 与 `timed_out`，不因其他组成功改为通过。汇总的 `complete` 表示记录完成，不表示测试通过；总体 `passed` 才返回 0，取消返回 130（质量状态仍可为 `failed`），其余返回 1。

两个浏览器组只使用隔离工作台、合成签名调用方和回环 Mock；清单登记与本地通过都不证明真实 Monitor 联调、生产命中或容量。专项门禁不能代替工作台全量清单、最终 SHA 的独立验收与适用容器检查。

`admission` 和 `integrity` 包含 `edge-key-browser`（120 秒）。使用隔离浏览器配置、合成上游页面和临时 Registry 检查上游原生生成密钥、名称无随机后缀、同名跳过、创建期间零 Eval 请求、临时准入占位与双端选择、断线恢复与取消、手动勾选部分分组同步、冲突停止和已有密钥保护。测试副本将目标替换为 .invalid，赋予两个模拟站点权限以替代操作工具栏。未验证真实站点、工具栏授权或线上写入。tests.test_ai_api 使用隔离 ASGI 服务和 MockTransport 检查临时分组幂等、重启恢复、请求方向和渠道库不变。admission-queue-browser 验证报告编号链接。

macOS 隔离测试建议在仓外安装与 Playwright 匹配的浏览器并设置 `PLAYWRIGHT_BROWSERS_PATH`。扩展需要完整版 Chromium，火山样片播放需要支持 H.264 的浏览器，可用 Playwright 安装的 Chrome for Testing（`PLAYWRIGHT_CHANNEL=chromium`）。其他页面可使用配套的 Chromium Headless Shell。避免启动日常使用的 Edge，若出现钥匙串提示，取消并核对测试环境，无需重置钥匙串。工作台浏览器检查默认选用本机空闲端口，显式设置 `UI_TEST_PORT` 时占用仍报错退出。

## 准入请求与报告回归

`workbench-python` 对普通准入、批量与临时准入统一检查。必需模块增加 `tests.test_cache_acceptance`、`tests.test_admission_responses`、`tests.test_admission_regressions` 和 `tests.test_stability_responses`。覆盖流式结束、提前用量、重复及冲突终态、缺失与显式零、跨轮身份、固定前缀、缓存分母和稳定性共用解析。队列与 AI 接口测试验证整批停止后的重启、幂等恢复、39 条参照并发和 100 份滚动保留。第 101 份只淘汰最早的终态报告，活跃任务可继续。扩展浏览器检查另含相似编辑表单拒绝、已知批次断线只读恢复和已移除报告提示。
