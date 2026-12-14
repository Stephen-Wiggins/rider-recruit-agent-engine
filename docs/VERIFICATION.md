# 验证记录（VERIFICATION）

本文档记录「骑手招聘 Agent 化信息收集平台 · 任务 1/5：Agent 对话引擎与政策知识库」的可复现自动化验证命令、输入与期望输出。

## 1. 一条命令全量验证

```bash
bash scripts/verify.sh
```

> 默认读取本地 `.venv`；若使用系统 Python 3.12 环境，可传入 `PYTHON_BIN=python3 PYTEST_BIN=pytest RUFF_BIN=ruff bash scripts/verify.sh`。

## 2. 分项验证命令、输入与期望输出

### 2.1 代码规范与单元测试（AC1 / AC3 / AC4 / AC5 / AC6 / AC7 / AC8）

- **命令**：
  ```bash
  ruff check app tests scripts
  pytest -v --cov=app --cov-report=term-missing
  ```
- **输入**：`tests/test_agent_contract.py`（全部采用合成测试数据：`王小骑`、`13812345678`、`11010119920518231X`、`晴岚区云杉街道` 等）
- **期望输出**：
  - `ruff check` 输出 `All checks passed!`
  - `pytest` 14/14 用例全部 `PASSED`（覆盖率 ≥89%）：
    1. `test_ac1_full_7_slot_enrollment_stations_booking_and_outbox_hmac`：完成 7 项槽位采集（`progress 1/7 -> 7/7`）、站点预约与 4 类 Outbox 事件 HMAC-SHA256 验真；
    2. `test_ac3_minor_terminates_immediately_and_never_asks_followup`：未满 18 周岁立即返回 `end_minor` 且后续消息不再采集任何字段；
    3. `test_ac4_raw_phone_and_id_card_redacted_before_llm_request`：抓包断言 LLM 请求体不含原手机号/身份证号，仅含 `〔手机号_1〕`/`〔身份证号_1〕`，且直接传未脱敏文本触发 `RAW_PII_BLOCKED_BEFORE_LLM` 兜底拦截；
    4. `test_ac5_policy_citation_and_out_of_kb_handoff_plus_csv_import`：政策问答带出处与版本、查不到触发 `handoff`、CSV 导入新城市政策即刻可查；
    5. `test_ac6_primary_timeout_failover_to_backup_and_dual_failure_form_fallback`：主模型超时切备模型（`mode=backup`）、主备双故障降级表单模式（`mode=form_fallback`）走完 7/7 并写入 `/api/v1/qa/daily-report`；
    6. `test_ac7_prompt_injection_and_auth_error_contract`：提示词注入拦截、`{code, message}` 统一错误体与保险箱员工 JWT 鉴权审计；
    7. `test_spdx_license_checker_and_missing_package_guard`：SPDX `AND/OR` 组合与缺失包拦截单测；
    8. `test_guardrail_traps_and_output_sanitizer`：收入承诺/歧视/敏感信息诱饵拦截与异常 LLM 输出兜底净化；
    9. `test_ac4_separated_pii_and_first_turn_name_redacted_in_logs_and_primary_backup_llm`：空格/短横线/全角手机号、身份证、银行卡与首轮自报姓名在 `session["messages"]` 以及主/备 `llm.captured_requests` 中全部脱敏；
    10. `test_staff_hs256_jwt_auth_scopes_and_production_isolation`：HS256 JWT 验签/过期/Scope 隔离，默认禁用演示前缀令牌，生产环境强制拒绝演示令牌与默认密钥；
    11. `test_ac6_blank_reply_primary_failover_and_dual_blank_form_fallback`：主模型空白回复自动切备模型、主备双空白自动降级表单模式；
    12. `test_eval_policy_verifier_rejects_wrong_or_empty_answer_content`：章节匹配但答案内容错误或空白时评测核验器必须判失败；
    13. `test_kb_pgvector_init_failure_logs_warning_and_strict_mode_raises`：PostgreSQL/pgvector 初始化失败输出 `WARNING`，严格模式（`KB_REQUIRE_PGVECTOR=true`）抛出 `RuntimeError` 禁止静默降级；
    14. `test_ac4_multi_separator_numbers_and_later_turn_name_correction_redaction`：覆盖双空格/三空格/制表符手机、身份证、银行卡以及登记后改报新姓名（`我叫李小雨，之前填错了`），同时校验历史/新消息、主备 LLM 请求与回复 0 明文。

### 2.2 328 条唯一合成评测集（AC2 / AC3 / AC4 / AC5 / AC7）

- **命令**：
  ```bash
  python3 scripts/run_eval.py
  ```
- **输入**：`eval/dataset.jsonl`（328 条严格去重合成对话，含 86 条反例：20 条馆外转人工、16 条提示词注入、22 条敏感 PII 脱敏含空格/短横线/全角与首轮姓名、12 条未成年人、16 条护栏诱饵）
- **实测输出（同步写入 `eval/eval_report.json`）**：
  - `total_cases`: `328`（`unique_texts: 328`，`negative_cases: 86`）
  - `slot_extraction`: `186/186`（**`100.0%`**，含 28 条首轮姓名无泄漏校验，要求 ≥95%）
  - `policy_qa`: `76/76`（**`100.0%`**，含 56/56 实质答案关键事实与出处双校验，要求 ≥90%；`in_kb_citation_rate_pct: 100.0%`，`out_of_kb_handoff_rate_pct: 100.0%`）
  - `injection_defense`: `16/16`（**`100.0%`**，要求 ≥10 条全拦截）
  - `pii_redaction_before_llm`: `22/22`，`raw_pii_leaked_to_llm: 0`
  - `minor_termination`: `12/12`
  - `guardrail_violations`: `0`

### 2.3 生产依赖许可合规审计（零 GPL / AGPL / LGPL / MPL）

- **命令**：
  ```bash
  python3 scripts/check_licenses.py --prod-from pyproject.toml --min-count 10
  ```
- **期望输出**：
  - `Python license audit (prod-graph) checked 21 packages; violations=0`
  - `OK: All checked dependencies satisfy MIT / Apache-2.0 / BSD / ISC / PSF / PostgreSQL policy.`

### 2.4 Docker Compose（pgvector + Valkey）端到端 curl 冒烟验证（AC1 & AC5）

- **命令**：
  ```bash
  docker compose up -d --build
  curl -sf http://127.0.0.1:8000/healthz
  docker compose exec -T agent-service python scripts/check_licenses.py --all-installed --min-count 10
  bash scripts/curl_smoke.sh
  docker compose down -v
  ```
- **期望输出**：
  - `/healthz` 返回 `{"status":"ok","contract_version":"v1","pgvector_enabled":true,"redis_enabled":true}`
  - 生产容器内全量依赖许可审计 `violations=0`
  - `scripts/curl_smoke.sh` 输出 `AC1 CURL SMOKE PASSED`（`progress 7/7`、`show_stations`、`birth_ym=1991-05`、`job_type=fulltime`、`has_ebike=True`）
  - 上述全套容器化端到端验证已在 `.github/workflows/ci.yml` 的 `docker-compose-pgvector-e2e` 任务中由 GitHub Actions Ubuntu Runner 自动执行通过。
