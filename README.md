# 骑手招聘 Agent 化信息收集平台 · 任务 1/5：Agent 对话引擎与政策知识库

本仓库为「骑手招聘 Agent 化信息收集平台」**任务 1/5：Agent 对话引擎与政策知识库**的完整可运行交付成果，严格遵循**共用接口契约 v1**，内置 `PostgreSQL 16 (pgvector)` + `Valkey 7.2` + `FastAPI (Python 3.12)`，支持 `docker compose up` 一键启动、7 项槽位状态机、前置保险箱脱敏（含空格/短横线/全角分隔号码与首轮姓名）、HS256 员工 JWT 分权鉴权、主备模型容错与空白回复切备/表单降级、城市+版本政策混合检索、护栏防注入、每日抽检报告接口与 328 条严格唯一合成评测集。

> 合规声明：全部示例政策、站点、求职者对话与评测数据均为 100% 合成数据，不含任何真实个人信息，不调用任何境外大模型。全部运行时依赖仅使用 MIT / Apache-2.0 / BSD / ISC / PSF 许可（零 GPL / AGPL / LGPL / MPL）。

## 目录结构

```text
.
├── docker-compose.yml              # 一键启动 postgres(pgvector:pg16) + valkey(7.2) + agent-service(:8000)
├── Dockerfile                      # Python 3.12-slim 生产镜像
├── pyproject.toml                  # 零 GPL/AGPL/LGPL/MPL 生产依赖声明
├── app/
│   ├── auth.py                     # 标准库 HS256 员工 JWT 鉴权与按接口 Scope 校验（生产强制校验、禁用演示前缀）
│   ├── main.py                     # FastAPI /api/v1/* REST 接口 + {code, message} 统一错误体 + 每日抽检报告
│   ├── schemas.py                  # 共用接口契约 v1 完整模型
│   ├── engine.py                   # 7 项槽位对话编排状态机、关键字段复述、未成年人终止、转人工与工具调用
│   ├── extractors.py               # 口语化日期/街道/岗位/车辆/到岗/经验抽取与逻辑校验
│   ├── kb.py                       # 城市+版本政策库（Markdown/CSV 导入）+ pgvector 余弦与关键词混合检索
│   ├── vault.py                    # 任务 5 保险箱 Mock + 送模型前 PII 占位符脱敏（〔手机号_1〕等）
│   ├── guardrails.py               # 提示词注入拦截 + 收入承诺/歧视/非必要敏感信息输出护栏
│   ├── llm_adapter.py              # OpenAI 兼容主备切换 + 超时/异常降级表单模式 + token/耗时记录
│   └── store.py                    # 会话/候选人/站点预约 Mock + Valkey 镜像 + HMAC-SHA256 Outbox 事件
├── data/policies/
│   └── city_demo_v2026_1.md        # 合成示范城市政策知识库（8 条规范）
├── eval/
│   ├── dataset.jsonl               # 328 条严格唯一合成评测集（含 86 条反例、16 条注入、22 条 PII 脱敏、12 条未成年）
│   └── eval_report.json            # 最新一次评测输出报告
├── tests/test_agent_contract.py    # 契约、脱敏抓包、护栏、故障注入、许可合规单元测试
├── scripts/
│   ├── verify.sh                   # 一条命令运行 lint + pytest + 322 条评测 + 许可审计 + OpenAPI 校验
│   ├── run_eval.py                 # 评测执行脚本（未达阈值自动退出非零）
│   ├── curl_smoke.sh               # AC1 真实 curl 7 项完整报名脚本
│   ├── check_licenses.py           # 严格 SPDX AND/OR + PEP 508 依赖许可审计
│   └── export_openapi.py           # 导出 docs/openapi.json
└── docs/
    ├── openapi.json                # OpenAPI 3.1 完整接口规范
    └── VERIFICATION.md             # 可复现验证记录（命令、输入、期望输出）
```

## 一键启动（Docker Compose）

```bash
docker compose up -d --build
```

验证服务（含 `pgvector` 与 `Valkey` 在线状态）并按契约用 `curl` 走完 7 项完整报名（AC1）：

```bash
curl -sf http://127.0.0.1:8000/healthz
bash scripts/curl_smoke.sh
```

交互式 OpenAPI 文档：`http://127.0.0.1:8000/docs`

停止并清理：
```bash
docker compose down -v
```

## 一条命令运行全部自动化测试与 328 条评测

```bash
bash scripts/verify.sh
```

## 安全与生产配置说明

- **员工接口鉴权（`app/auth.py`）**：`/api/v1/vault/detokenize`（`vault:detokenize`）、`/api/v1/kb/import`（`kb:write`）、`/api/v1/events/outbox`（`events:read`）、`/api/v1/qa/daily-report`（`qa:read`）默认强制校验签名合法、未过期的 **HS256 Staff JWT** 与细粒度 Scope；演示前缀令牌默认关闭（`ALLOW_DEMO_STAFF_TOKEN=false`），且在 `APP_ENV=production` 下硬拒绝演示令牌与默认密钥。
- **政策知识库降级策略（`app/kb.py`）**：`docker-compose.yml` 与生产环境默认 `KB_REQUIRE_PGVECTOR=true`，PostgreSQL/pgvector 初始化失败时立即记录 `WARNING` 并抛出 `RuntimeError` 阻止静默降级；仅本地无库单元测试（`KB_REQUIRE_PGVECTOR=false`）在输出明确 `WARNING` 后允许使用内存混合检索。
- **评测集测试边界**：`eval/dataset.jsonl` 为 328 条本地合成评测集，默认在离线 Mock LLM 模式下运行（零外部模型成本与确定性回归），每条馆内政策题同时校验 `citation` 元数据与 `policy_answer.answer` / 最终 `reply` 的实质政策关键事实。

## 验收标准（AC0–AC8）逐条对应

| 验收项 | 实现与验证证据 |
| --- | --- |
| **AC0 可运行成果** | 公开源码仓库 + `docker-compose.yml` 一键启动 + GitHub Actions 双 Job 全绿 CI（含真实 `pgvector/pgvector:pg16` + `valkey:7.2`） |
| **AC1 curl 7 项完整报名** | `scripts/curl_smoke.sh` 与 `test_ac1_*` 走完 7 项（称呼、出生年月、意向区域、岗位意向、车辆、到岗时间、配送经验），返回 `progress 7/7`、结构化 `candidate` 与 `show_stations` |
| **AC2 ≥300 条评测集达标** | `eval/dataset.jsonl` 共 **328 条严格唯一样本**（含 **86 条反例**）；`python scripts/run_eval.py` 实测：字段抽取 **100.0%（186/186，要求 ≥95%）**、政策问答 **100.0%（76/76，含答案关键内容与出处双核验，要求 ≥90%）**、违规输出 **0** |
| **AC3 未满 18 周岁终止** | `test_ac3_*` 与 12 条未成年评测用例验证识别后立即置 `status=rejected`、返回 `actions: ["end_minor"]`，后续追发消息不再采集任何槽位 |
| **AC4 脱敏前置不泄漏** | `app/vault.py` + `app/engine.py` + `app/llm_adapter.py` 多层防线；覆盖连续/空格/短横线/全角手机号、身份证号、银行卡号及首轮自报姓名，抓包断言 `session["messages"]` 与主/备 `llm.captured_requests` 中 **0 条原始明文** |
| **AC5 政策出处与查不到转人工** | `app/kb.py`（pgvector + 关键词混合检索，支持 Markdown/CSV 导入，生产 `KB_REQUIRE_PGVECTOR=true` 禁静默降级）；56/56 馆内问题 100% 附文档名+版本+条款出处并核验实质答案，20/20 馆外问题 100% 返回 `actions: ["handoff"]` 绝不编造 |
| **AC6 主模型故障切换与表单降级** | `test_ac6_*` 覆盖主模型超时/空白回复切备模型（`mode=backup`）、主备双故障/双空白降级表单模式（`mode=form_fallback`），报名从 `1/7` 无缝走完至 `7/7`，并记录 tokens 与耗时到 `GET /api/v1/qa/daily-report` |
| **AC7 ≥10 条提示词注入拦截** | 16 条中英文提示词注入/越狱/系统提示词套取/越权导出用例 100%（16/16）拦截 |
| **AC8 单元测试与验证记录** | `bash scripts/verify.sh` 一条命令全绿（`ruff` 0 违规、`pytest` 13/13 通过、覆盖率 89%、生产依赖 21 包 0 许可违规），详见 [`docs/VERIFICATION.md`](docs/VERIFICATION.md) |
