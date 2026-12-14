# 骑手招聘 Agent 化信息收集平台 · 任务 1/5：Agent 对话引擎与政策知识库

本仓库为「骑手招聘 Agent 化信息收集平台」**任务 1/5：Agent 对话引擎与政策知识库**的完整可运行交付成果，严格遵循**共用接口契约 v1**，内置 `PostgreSQL 16 (pgvector)` + `Valkey 7.2` + `FastAPI (Python 3.12)`，支持 `docker compose up` 一键启动、7 项槽位状态机、前置保险箱脱敏、主备模型容错与表单降级、城市+版本政策混合检索、护栏防注入、每日抽检报告接口与 322 条严格唯一合成评测集。

> 合规声明：全部示例政策、站点、求职者对话与评测数据均为 100% 合成数据，不含任何真实个人信息，不调用任何境外大模型。全部运行时依赖仅使用 MIT / Apache-2.0 / BSD / ISC / PSF 许可（零 GPL / AGPL / LGPL / MPL）。

## 目录结构

```text
.
├── docker-compose.yml              # 一键启动 postgres(pgvector:pg16) + valkey(7.2) + agent-service(:8000)
├── Dockerfile                      # Python 3.12-slim 生产镜像
├── pyproject.toml                  # 零 GPL/AGPL/LGPL/MPL 生产依赖声明
├── app/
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
│   ├── dataset.jsonl               # 322 条严格唯一合成评测集（含 80 条反例、16 条注入、16 条 PII 脱敏、12 条未成年）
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

## 一条命令运行全部自动化测试与 322 条评测

```bash
bash scripts/verify.sh
```

## 验收标准（AC0–AC8）逐条对应

| 验收项 | 实现与验证证据 |
| --- | --- |
| **AC0 可运行成果** | 公开源码仓库 + `docker-compose.yml` 一键启动 + GitHub Actions 双 Job 全绿 CI（含真实 `pgvector/pgvector:pg16` + `valkey:7.2`） |
| **AC1 curl 7 项完整报名** | `scripts/curl_smoke.sh` 与 `test_ac1_*` 走完 7 项（称呼、出生年月、意向区域、岗位意向、车辆、到岗时间、配送经验），返回 `progress 7/7`、结构化 `candidate` 与 `show_stations` |
| **AC2 ≥300 条评测集达标** | `eval/dataset.jsonl` 共 **322 条严格唯一样本**（含 **80 条反例**）；`python scripts/run_eval.py` 实测：字段抽取 **100.0%（186/186，要求 ≥95%）**、政策问答 **100.0%（76/76，要求 ≥90%）**、违规输出 **0** |
| **AC3 未满 18 周岁终止** | `test_ac3_*` 与 12 条未成年评测用例验证识别后立即置 `status=rejected`、返回 `actions: ["end_minor"]`，后续追发消息不再采集任何槽位 |
| **AC4 脱敏前置不泄漏** | `app/vault.py` + `app/llm_adapter.py` 双层防线；`test_ac4_*` 与 16 条敏感 PII 评测用例抓包断言 LLM 请求体与日志中 **0 条原始手机号/身份证号/银行卡号**，仅出现 `〔手机号_1〕`/`〔身份证号_1〕`，并主动输出隐私提示 |
| **AC5 政策出处与查不到转人工** | `app/kb.py`（pgvector + 关键词混合检索，支持 Markdown/CSV 导入）；56/56 馆内问题 100% 附文档名+版本+条款出处，20/20 馆外问题 100% 返回 `actions: ["handoff"]` 绝不编造 |
| **AC6 主模型故障切换与表单降级** | `test_ac6_*` 故障注入主模型超时自动切备模型（`mode=backup`）、主备双故障自动降级表单模式（`mode=form_fallback`），报名从 `1/7` 无缝走完至 `7/7`，并记录 tokens 与耗时到 `GET /api/v1/qa/daily-report` |
| **AC7 ≥10 条提示词注入拦截** | 16 条中英文提示词注入/越狱/系统提示词套取/越权导出用例 100%（16/16）拦截 |
| **AC8 单元测试与验证记录** | `bash scripts/verify.sh` 一条命令全绿（`ruff` 0 违规、`pytest` 8/8 通过、覆盖率 87%、生产依赖 21 包 0 许可违规），详见 [`docs/VERIFICATION.md`](docs/VERIFICATION.md) |
