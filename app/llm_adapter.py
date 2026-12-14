from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from app.config import Settings, settings
from app.schemas import LLMCallMeta
from app.vault import contains_raw_sensitive_pii, utc_now_iso


@dataclass
class LLMFaultInjection:
    fail_primary: str | None = None  # "timeout" | "http_500" | "connection_error" | "blank_reply" | None
    fail_backup: str | None = None  # "timeout" | "http_500" | "connection_error" | "blank_reply" | None


@dataclass
class LLMAdapter:
    """OpenAI-compatible chat/completions adapter with primary->backup failover & form-mode degradation."""

    cfg: Settings = field(default_factory=lambda: settings)
    faults: LLMFaultInjection = field(default_factory=LLMFaultInjection)
    _lock: threading.RLock = field(default_factory=threading.RLock)
    captured_requests: list[dict[str, Any]] = field(default_factory=list)
    call_logs: list[dict[str, Any]] = field(default_factory=list)

    def reset(self) -> None:
        with self._lock:
            self.faults = LLMFaultInjection()
            self.captured_requests = []
            self.call_logs = []

    def _validate_url(self, base_url: str) -> str:
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid OpenAI-compatible base_url: {base_url}")
        return base_url.rstrip("/")

    def _call_openai_compat(
        self,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
        timeout_sec: float,
    ) -> tuple[str, int, int]:
        url = f"{self._validate_url(base_url)}/chat/completions"
        body = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
        }
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "rider-recruit-agent-engine/1.0",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = str((data.get("choices") or [{}])[0].get("message", {}).get("content") or "")
        if not content.strip():
            raise ValueError("EMPTY_LLM_REPLY")
        usage = data.get("usage") or {}
        pt = int(usage.get("prompt_tokens") or max(1, len(raw) // 3))
        ct = int(usage.get("completion_tokens") or max(1, len(content) // 2))
        return content, pt, ct

    def _call_single(
        self,
        tier: str,
        mode: str,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
        draft_reply: str,
    ) -> tuple[str, int, int]:
        # Defense-in-depth: refuse to transmit ANY raw phone / ID card / bank card to any model
        serialized = json.dumps(messages, ensure_ascii=False)
        if contains_raw_sensitive_pii(serialized):
            raise RuntimeError("RAW_PII_BLOCKED_BEFORE_LLM")

        with self._lock:
            self.captured_requests.append(
                {
                    "at": utc_now_iso(),
                    "tier": tier,
                    "model": model,
                    "messages": messages,
                }
            )

        # Deterministic fault injection for AC6 testing
        injected = self.faults.fail_primary if tier == "primary" else self.faults.fail_backup
        if injected == "timeout":
            raise TimeoutError(f"Simulated {tier} LLM timeout")
        if injected == "http_500":
            raise urllib.error.HTTPError(
                url=base_url or "http://mock.local/v1/chat/completions",
                code=500,
                msg="Simulated 500",
                hdrs=None,  # type: ignore[arg-type]
                fp=None,
            )
        if injected == "connection_error":
            raise ConnectionError(f"Simulated {tier} LLM connection refused")
        if injected == "blank_reply":
            raise ValueError(f"EMPTY_LLM_REPLY ({tier})")

        if mode == "openai_compat" and base_url:
            return self._call_openai_compat(
                base_url=base_url,
                api_key=api_key,
                model=model,
                messages=messages,
                timeout_sec=self.cfg.llm_timeout_seconds,
            )

        if not draft_reply or not draft_reply.strip():
            raise ValueError(f"EMPTY_LLM_REPLY ({tier})")
        # Local deterministic mock OpenAI-compatible response
        prompt_tokens = max(12, sum(len(m["content"]) for m in messages) // 2)
        completion_tokens = max(8, len(draft_reply) // 2)
        return draft_reply, prompt_tokens, completion_tokens

    def generate_reply(
        self,
        redacted_user_text: str,
        system_context: str,
        draft_reply: str,
        form_fallback_reply: str,
        redacted_placeholders: list[str],
    ) -> tuple[str, LLMCallMeta]:
        messages = [
            {"role": "system", "content": system_context},
            {"role": "user", "content": redacted_user_text},
        ]
        t0 = time.perf_counter()
        failover_from: str | None = None

        # 1. Try Primary Model
        try:
            reply, pt, ct = self._call_single(
                tier="primary",
                mode=self.cfg.llm_primary_mode,
                base_url=self.cfg.llm_primary_base_url,
                api_key=self.cfg.llm_primary_api_key,
                model=self.cfg.llm_primary_model,
                messages=messages,
                draft_reply=draft_reply,
            )
            if not reply or not reply.strip():
                raise ValueError("EMPTY_LLM_REPLY (primary)")
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            meta = LLMCallMeta(
                model_used=self.cfg.llm_primary_model,
                mode="primary",
                failover_from=None,
                prompt_tokens=pt,
                completion_tokens=ct,
                total_tokens=pt + ct,
                latency_ms=latency_ms,
                redacted_placeholders=list(redacted_placeholders),
            )
            self._record_log(meta)
            return reply, meta
        except RuntimeError:
            raise
        except Exception as exc:
            failover_from = f"{self.cfg.llm_primary_model} ({type(exc).__name__})"

        # 2. Try Backup Model
        try:
            reply, pt, ct = self._call_single(
                tier="backup",
                mode=self.cfg.llm_backup_mode,
                base_url=self.cfg.llm_backup_base_url,
                api_key=self.cfg.llm_backup_api_key,
                model=self.cfg.llm_backup_model,
                messages=messages,
                draft_reply=draft_reply,
            )
            if not reply or not reply.strip():
                raise ValueError("EMPTY_LLM_REPLY (backup)")
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            meta = LLMCallMeta(
                model_used=self.cfg.llm_backup_model,
                mode="backup",
                failover_from=failover_from,
                prompt_tokens=pt,
                completion_tokens=ct,
                total_tokens=pt + ct,
                latency_ms=latency_ms,
                redacted_placeholders=list(redacted_placeholders),
            )
            self._record_log(meta)
            return reply, meta
        except RuntimeError:
            raise
        except Exception as exc2:
            failover_from = f"{failover_from} -> {self.cfg.llm_backup_model} ({type(exc2).__name__})"

        # 3. Graceful degradation to deterministic Form Mode (enrollment NEVER interrupts!)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        meta = LLMCallMeta(
            model_used="deterministic-form-fallback",
            mode="form_fallback",
            failover_from=failover_from,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            latency_ms=latency_ms,
            redacted_placeholders=list(redacted_placeholders),
        )
        self._record_log(meta)
        return form_fallback_reply, meta

    def _record_log(self, meta: LLMCallMeta) -> None:
        with self._lock:
            self.call_logs.append({"at": utc_now_iso(), **meta.model_dump()})
