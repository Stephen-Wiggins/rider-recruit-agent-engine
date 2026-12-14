from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_env: str = os.getenv("APP_ENV", "dev")  # dev | production
    database_url: str = os.getenv("DATABASE_URL", "")
    kb_require_pgvector: bool = os.getenv("KB_REQUIRE_PGVECTOR", "false").lower() == "true"
    redis_url: str = os.getenv("REDIS_URL", "")
    webhook_hmac_secret: str = os.getenv("WEBHOOK_HMAC_SECRET", "demo-contract-v1-hmac-secret")
    staff_jwt_secret: str = os.getenv("STAFF_JWT_SECRET", "demo-staff-jwt-hs256-secret")
    allow_demo_staff_token: bool = os.getenv("ALLOW_DEMO_STAFF_TOKEN", "false").lower() == "true"
    llm_primary_mode: str = os.getenv("LLM_PRIMARY_MODE", "mock")  # mock | openai_compat
    llm_primary_base_url: str = os.getenv("LLM_PRIMARY_BASE_URL", "")
    llm_primary_api_key: str = os.getenv("LLM_PRIMARY_API_KEY", "")
    llm_primary_model: str = os.getenv("LLM_PRIMARY_MODEL", "local-mock-primary-v1")
    llm_backup_mode: str = os.getenv("LLM_BACKUP_MODE", "mock")  # mock | openai_compat
    llm_backup_base_url: str = os.getenv("LLM_BACKUP_BASE_URL", "")
    llm_backup_api_key: str = os.getenv("LLM_BACKUP_API_KEY", "")
    llm_backup_model: str = os.getenv("LLM_BACKUP_MODEL", "local-mock-backup-v1")
    llm_timeout_seconds: float = float(os.getenv("LLM_TIMEOUT_SECONDS", "5.0"))
    default_city: str = os.getenv("DEFAULT_CITY", "测试市")
    hotline_phone: str = os.getenv("HOTLINE_PHONE", "400-000-8899")


settings = Settings()
