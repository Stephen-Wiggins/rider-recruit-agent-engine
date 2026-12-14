from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
ID_CARD_18_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")
BANK_CARD_RE = re.compile(r"(?<!\d)(?:62\d{14,17}|4\d{15}|5[1-5]\d{14})(?!\d)")


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def mask_pii(pii_type: str, value: str) -> str:
    s = value.strip()
    if pii_type == "phone":
        digits = "".join(ch for ch in s if ch.isdigit())
        if len(digits) >= 7:
            return f"{digits[:3]}****{digits[-4:]}"
        return "***"
    if pii_type == "id_card":
        if len(s) >= 8:
            return f"{s[:3]}***********{s[-4:]}"
        return "****"
    if pii_type == "bank_card":
        if len(s) >= 8:
            return f"{s[:4]}********{s[-4:]}"
        return "****"
    if len(s) <= 1:
        return "*"
    return f"{s[0]}{'*' * max(2, len(s) - 1)}"


@dataclass
class RedactionResult:
    redacted_text: str
    placeholders: list[str]
    mapping: dict[str, str]  # placeholder -> vault token
    sensitive_types: list[str]  # e.g. ["phone", "id_card", "bank_card"]
    phone_token: str | None = None
    phone_masked: str | None = None


class MockVault:
    """Contract-v1 Task 5 Vault mock with tokenization, masking, and audited detokenization."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._records: dict[str, dict[str, str]] = {}
            self.audit_logs: list[dict[str, str]] = []

    def tokenize(self, pii_type: str, value: str) -> tuple[str, str]:
        cleaned = value.strip()
        token = f"tok_{pii_type}_{uuid.uuid4().hex[:12]}"
        masked = mask_pii(pii_type, cleaned)
        with self._lock:
            self._records[token] = {"type": pii_type, "value": cleaned, "masked": masked}
        return token, masked

    def detokenize(self, token: str, reason: str, actor: str) -> tuple[str, str] | None:
        with self._lock:
            rec = self._records.get(token)
            if not rec:
                return None
            audit_id = f"aud_{uuid.uuid4().hex[:10]}"
            self.audit_logs.append(
                {
                    "audit_id": audit_id,
                    "token": token,
                    "reason": reason,
                    "actor": actor,
                    "at": utc_now_iso(),
                }
            )
            return rec["value"], audit_id

    def redact_for_llm(self, text: str, known_name: str | None = None) -> RedactionResult:
        """Replace all sensitive PII with 〔类型_N〕 placeholders BEFORE text ever reaches an LLM."""
        redacted = text
        placeholders: list[str] = []
        mapping: dict[str, str] = {}
        sensitive_types: list[str] = []
        phone_token: str | None = None
        phone_masked: str | None = None

        # 1. ID cards (18-digit) - must run before bank card/phone
        id_counter = 0

        def _rep_id(m: re.Match[str]) -> str:
            nonlocal id_counter
            id_counter += 1
            tok, _ = self.tokenize("id_card", m.group(0))
            ph = f"〔身份证号_{id_counter}〕"
            placeholders.append(ph)
            mapping[ph] = tok
            if "id_card" not in sensitive_types:
                sensitive_types.append("id_card")
            return ph

        redacted = ID_CARD_18_RE.sub(_rep_id, redacted)

        # 2. Bank cards (16-19 digits)
        bank_counter = 0

        def _rep_bank(m: re.Match[str]) -> str:
            nonlocal bank_counter
            bank_counter += 1
            tok, _ = self.tokenize("bank_card", m.group(0))
            ph = f"〔银行卡号_{bank_counter}〕"
            placeholders.append(ph)
            mapping[ph] = tok
            if "bank_card" not in sensitive_types:
                sensitive_types.append("bank_card")
            return ph

        redacted = BANK_CARD_RE.sub(_rep_bank, redacted)

        # 3. Mobile phones (11-digit CN mobile)
        phone_counter = 0

        def _rep_phone(m: re.Match[str]) -> str:
            nonlocal phone_counter, phone_token, phone_masked
            phone_counter += 1
            tok, masked = self.tokenize("phone", m.group(0))
            if phone_token is None:
                phone_token = tok
                phone_masked = masked
            ph = f"〔手机号_{phone_counter}〕"
            placeholders.append(ph)
            mapping[ph] = tok
            if "phone" not in sensitive_types:
                sensitive_types.append("phone")
            return ph

        redacted = PHONE_RE.sub(_rep_phone, redacted)

        # 4. Known candidate name if present in text
        if known_name and len(known_name.strip()) >= 2 and known_name.strip() in redacted:
            tok, _ = self.tokenize("name", known_name.strip())
            ph = "〔姓名_1〕"
            placeholders.append(ph)
            mapping[ph] = tok
            redacted = redacted.replace(known_name.strip(), ph)

        return RedactionResult(
            redacted_text=redacted,
            placeholders=placeholders,
            mapping=mapping,
            sensitive_types=sensitive_types,
            phone_token=phone_token,
            phone_masked=phone_masked,
        )


def contains_raw_sensitive_pii(text: str) -> bool:
    return bool(
        PHONE_RE.search(text)
        or ID_CARD_18_RE.search(text)
        or BANK_CARD_RE.search(text)
    )
