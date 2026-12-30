# 生图质量子项目：测试清单与交接入口

适用规范：根 AGENTS.md 引用的 docs/ai-rules v1.0。测试清单版本 image-quality-5。

## 范围

工作台独有模块 features/image_quality 覆盖 GPT Images 和 Gemini 原生请求、模型建议与手填、可配置地址、高清图片、多渠道对比及浏览器自动插值检测。共享网络层仅新增可选的纯公网建连策略，默认调用方保持原白名单行为。极限测试引擎、公共渠道、准入、通知和业务数据均不属于本次改动。正式规范由仓内 docs/ai-rules 提供，按 manifest 与本机 AI_RULES 核对。具体分支、基线、候选 SHA 和本轮证据记录在外置交接单。

## 环境准备与入口

新建仓库外隔离环境，不加载业务 .env、渠道库、通知配置或密钥。macOS 的环境、临时文件、结果与依赖全部放在统一测试数据目录下：

    export IMAGE_TEST_ROOT="/Users/lmurder/Desktop/api中转站/中转站极限测试数据/生图质量测试/本轮独立目录"
    export PYTHONDONTWRITEBYTECODE=1
    export TMPDIR="$IMAGE_TEST_ROOT/tmp"
    export PLATFORM_DATA_DIR="$IMAGE_TEST_ROOT/platform"
    export RELAY_LAB_DATA_DIR="$IMAGE_TEST_ROOT/relay-lab"
    "$IMAGE_TEST_ROOT/venv/bin/python" -m pip install -r requirements.txt

venv 由 python3 -m venv 创建在上述 IMAGE_TEST_ROOT/venv；tmp 需预先创建。Playwright 安装在仓库外目录，通过 PLAYWRIGHT_MODULE 指定模块绝对路径，浏览器安装缓存用 PLAYWRIGHT_BROWSERS_PATH 指向仓库外。可使用本机 Edge 时指定 PLAYWRIGHT_CHANNEL=msedge。新设备/CI 须显式映射一个仓库外隔离根，不回落源码目录。

一键只读配置检查（不触网、不读取 Key）：

    "$IMAGE_TEST_ROOT/venv/bin/python" -m features.image_quality inspect-config --config tests/fixtures/image_quality/config.json

生图原有八组验证（output 必须全新；主项目整合执行下节并集）：

    "$IMAGE_TEST_ROOT/venv/bin/python" scripts/verify_image_quality.py --output "$IMAGE_TEST_ROOT/evidence/full-01"

独立验收使用指定完整 SHA 的干净 detached worktree、单独 venv/浏览器依赖和全新 output。候选存在未提交改动时，用 HEAD 加 source_sha256 绑定实际快照。正式交接在外置证据中记录候选完整 SHA、规则与依赖指纹、逐组状态、发现问题及复核结果。

## 主项目整合验证

主项目同时包含请求特征诊断和生图。整合验收使用两份清单的并集，共享组在同一候选 SHA 下执行一次即可对应两份清单，不减少任何必需场景：

1. 执行 `scripts/verify_diagnosis.py --output 全新外置目录` 的九组：工作台 Python、Web、安全、全量语法、五模式 E2E、工作台浏览器、诊断浏览器、诊断只读检查、诊断容器。工作台浏览器覆盖首页导航、宽窄屏以及生图返回与下载。Python 包含全部生图与诊断测试，验证同时挂载与分别启动。
2. 另执行下表的 `image-inspect` 与 `build-container` 生图专属组；证据分别登记为 image-inspect、image-container，后者覆盖 all/image-quality 两种模式。直接入口分别为 `python -m features.image_quality inspect-config --config tests/fixtures/image_quality/config.json` 和 `python scripts/image_quality_container.py --output 全新外置目录`，仍实施 60s/900s 上限、退出码/结构化结果与资源审计。
3. 独立验收在干净 detached SHA 上给诊断统一入口加 `--sha 完整SHA`，按原诊断清单额外执行 legacy-acceptance 十组；保留该既有契约所需的重复项。生图专属两组同样独立执行。

开发合计 11 组，独立合计 12 组；legacy-acceptance 内部另记录十项。`scripts/verify_image_quality.py` 仍为生图原有八组入口，单独运行它不能宣称整合后的全部模块已通过。整合时采用上述并集以复用同 SHA 的公共组证据；语法组 `diagnosis_syntax.py` 同样覆盖全部 Python、JS/CJS/MJS 和 HTML 内联脚本。未配置类型/格式工具。

工作台浏览器通过 UI_TEST_PORT 指定本轮独立端口，诊断统一执行器保留该设置。启动前先确认端口空闲，启动失败立即退出，清理能够处理已退出或无法启动的子进程；对应端口占用、创建失败和提前退出回归在 tests/test_image_quality_verification.py。

整合环境沿用仓库外已核对依赖的开发/独立环境，所有执行数据、日志和截图使用本轮全新根；完整 argv、依赖指纹、逐组状态与映射保存在外置交接。本轮证据与独立验收使用各自新目录。

完整工作台也可按当前 `scripts/test_manifest.py` 的 integrity 计划执行 `python scripts/verify_integrity.py --output 全新外置目录`，独立验收追加 `--sha 完整SHA`。其中 build-container 对应生图容器，还须单独执行 `python scripts/diagnosis_container.py --output 全新外置目录` 补齐诊断容器，限时 900 秒，核对退出、结果及自有容器清理。映射共用证据前须核对实际收集与执行结果。

## 生图八组清单

以下是生图模块原有八组；主项目整合须同时满足上节并集。统一执行器中的同名组为实际注册入口；总预算 30 分钟，每组上限由执行器实施。超时、依赖缺失、零用例、缺失框架结果或必需跳过为 incomplete；已确认断言失败为 failed，逐组记录 failure_count。后续预算耗尽的组为 not_run，不覆盖为通过。容器阶段收到预算终止信号时，在外层 5 秒清理宽限内清理登记的专属容器及镜像；每个清理命令最多 1.5 秒，失败保留资源身份与证据。执行器收到 SIGINT/SIGTERM 时也终止所属进程组，记录当前组取消与剩余组 not_run；确定失败数量和失败状态不会被取消或源码指纹变化覆盖。

| suite_id | 验证内容与入口 | 依赖 | 上限 | 结果 |
| --- | --- | --- | --- | --- |
| syntax | verify_image_quality.py --syntax-only：全部 Python AST、JS/CJS/MJS 与 HTML 内联脚本 | Python / Node | 5 分钟 | syntax.log |
| image-inspect | python -m features.image_quality inspect-config --config tests/fixtures/image_quality/config.json | 项目依赖 | 1 分钟 | image-inspect.log |
| workbench-python | python scripts/test_all.py：三个原引擎 + tests 下全部 unittest；含生图领域、API、取消与验证执行器回归 | 项目依赖 | 15 分钟 | workbench-python.log |
| workbench-web | node scripts/test_web.js：既有页面行为契约 | Node | 2 分钟 | workbench-web.log |
| workbench-security | python scripts/repo_security_scan.py .：源码与新增夹具、规范文件的安全和语法扫描 | Git / Python | 2 分钟 | workbench-security.log |
| workbench-e2e | python scripts/e2e.py --output 本轮/e2e：原有五模式真实本地 Mock HTTP 链路 | 项目依赖 | 10 分钟 | workbench-e2e.log 与 e2e/ |
| workbench-browser | node scripts/ui_smoke.cjs：原页面 + 生图本地 HTTP、逐次确认、双原生协议、模型与地址切换、并发对比、高清上限、PNG/JPEG、评分、导出、401、停止等待、清空与窄屏 | 项目依赖 / Playwright / 浏览器 | 10 分钟 | workbench-browser.log 与本轮 tmp/ 下截图 |
| build-container | python scripts/image_quality_container.py --output 本轮/container：构建及 all/image-quality 两种模式的健康、静态资源、双协议选项、检查入口、鉴权访问 | Docker | 15 分钟 | build-container.log 与 container/ |

生图原有组在开发和独立验收环境均适用，共享组按上节同 SHA 映射。类型/格式工具当前未配置，不宣称已执行类型检查。真实上游、实际模型身份、长期实测和生产部署不属于本次 Mock 验收。CI 当前只在版本标签触发部分组；本次不推送、不发 Tag，也不宣称已完成远端 CI。

## 关键场景与数据边界

合成内容独立编写在 tests/test_image_quality*.py、tests/fixtures/image_quality 与已登记的 UI Mock 内。不得使用实际海报、真实输入或客户数据做夹具。

- 保留默认 gpt-image-2 精确负载和旧只读夹具。检查手填新型号、协议专用鉴权和请求体、版本前缀、完整地址、Gemini 模型占位符、路径注入、跨协议字段、上游字段投影和缺失用量语义。
- 模拟内嵌 PNG、JPEG 方向与元数据、仅有链接、文本或思考图片、显式拦截及未完成。验证不带确认零请求、每次仅一次生成、图片另行授权、链接无凭据和 Cookie、混合 DNS 与部署白名单隔离、禁重试重定向、错误响应及日志脱敏。
- 检查最高像素、长边、原图和 JSON 各自的限制与设置，包含非标准 4K 尺寸、超限诊断、损坏数据、16 位灰度及色彩参数保真、拒绝不支持的色彩和动画、压缩流尾随数据和调色板清理。
- 真实回环 HTTP 检查两种原生协议、完整 JSON 不等分块尾标、断流与总超时、Unicode 与 BOM、SSE、HTTP 错误不等正文、取消后阶段诊断，以及平台鉴权和跨站防护。
- 浏览器分别检查单样本确认、评分下载与 401，双端用不同端口。通道一等待通道二显示后才结束，验证并发、顺序、独立取消、同步及独立提示词、移除渠道、六渠道上限、清理和三宽度图片对齐。截图遮蔽连接信息和提示词。
- 同一浏览器组以已知 418×235 两步双三次放大至 960×540 的合成 PNG 和 961×541 JPEG 验证自动检测、相邻网格、双线性对照、误差、保守提示、导出快照及无额外生图请求。另验纯色、透明、小图、损坏输入、队列取消和清空。容器须包含检测页面脚本和 Worker。合成数据仅用于检验特定数值过程，不能校准真实图像误报率或证明原生分辨率。
- 两种协议的合成 JPEG 分别携带保持和旋转方向的 EXIF。检查 Pillow 的 DEBUG 日志与清洗图片中均无描述字段的合成标记，并在解码失败时核对并发线程和线程池复用后的普通日志仍可用。
- 两个解码线程按进入顺序先后退出，检查解码中及结束后进程告警规则均未变化。即使忽略告警也须遵守更严格的 Pillow 像素上限。PNG 超限图头在交给解码器前拒绝。

出站保护沿用 shared.network，现有共享集成用例验证 DNS 重绑定与实际固定 IP；生图浏览器 E2E 仅对白名单中的 127.0.0.1 本地 Mock 发请求。脚本不自动配置通知或外部渠道。检查结果只含安全别名、指纹、状态、计数、耗时与合成验证摘要。

## 启动本次候选

先使用上述隔离环境，然后：

    "$IMAGE_TEST_ROOT/venv/bin/python" run.py --app image-quality --port 18096

访问 http://127.0.0.1:18096/image-quality/。以 all 启动可在统一工作台导航进入；使用独立新数据目录，避免启动已有业务库的调度器。

本地候选提交、完整开发验证与独立审查完成后才提出具体合并申请。开发及验收不自动授权写入目标交付分支、push、发布或真实渠道调用。
