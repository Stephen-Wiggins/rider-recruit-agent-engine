from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

_FULLWIDTH_TRANS = str.maketrans(
    "０１２３４５６７８９Ｘｘ－—–‑\u3000\u00a0",
    "0123456789Xx----  ",
)
_SEP = r"[\s-]?"

PHONE_RE = re.compile(
    rf"(?<!\d)1{_SEP}[3-9](?:{_SEP}\d){{9}}(?!\d)"
)
ID_CARD_18_RE = re.compile(
    rf"(?<!\d)[1-9](?:{_SEP}\d){{5}}"
    rf"{_SEP}(?:1{_SEP}9|2{_SEP}0){_SEP}\d{_SEP}\d"
    rf"{_SEP}(?:0{_SEP}[1-9]|1{_SEP}[0-2])"
    rf"{_SEP}(?:0{_SEP}[1-9]|[12]{_SEP}\d|3{_SEP}[01])"
    rf"(?:{_SEP}\d){{3}}{_SEP}[\dXx](?!\d)"
)
BANK_CARD_RE = re.compile(
    rf"(?<!\d)(?:"
    rf"6{_SEP}2(?:{_SEP}\d){{14,17}}"
    rf"|4(?:{_SEP}\d){{15}}"
    rf"|5{_SEP}[1-5](?:{_SEP}\d){{14}}"
    rf")(?!\d)"
)


def normalize_digits_and_separators(text: str) -> str:
    return text.translate(_FULLWIDTH_TRANS)


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def mask_pii(pii_type: str, value: str) -> str:
    s = value.strip()
    compact = re.sub(r"[\s-]", "", s)
    if pii_type == "phone":
        digits = "".join(ch for ch in compact if ch.isdigit())
        if len(digits) >= 7:
            return f"{digits[:3]}****{digits[-4:]}"
        return "***"
    if pii_type == "id_card":
        if len(compact) >= 8:
            return f"{compact[:3]}***********{compact[-4:]}"
        return "****"
    if pii_type == "bank_card":
        if len(compact) >= 8:
            return f"{compact[:4]}********{compact[-4:]}"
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
        redacted = normalize_digits_and_separators(text)
        placeholders: list[str] = []
        mapping: dict[str, str] = {}
        sensitive_types: list[str] = []
        phone_token: str | None = None
        phone_masked: str | None = None

        # 1. ID cards (18-digit, including space/hyphen/full-width separated forms) - run before bank/phone
        id_counter = 0

        def _rep_id(m: re.Match[str]) -> str:
            nonlocal id_counter
            id_counter += 1
            normalized = re.sub(r"[\s-]", "", m.group(0)).upper()
            tok, _ = self.tokenize("id_card", normalized)
            ph = f"〔身份证号_{id_counter}〕"
            placeholders.append(ph)
            mapping[ph] = tok
            if "id_card" not in sensitive_types:
                sensitive_types.append("id_card")
            return ph

        redacted = ID_CARD_18_RE.sub(_rep_id, redacted)

        # 2. Bank cards (16-19 digits, including separated forms)
        bank_counter = 0

        def _rep_bank(m: re.Match[str]) -> str:
            nonlocal bank_counter
            bank_counter += 1
            normalized = re.sub(r"[\s-]", "", m.group(0))
            tok, _ = self.tokenize("bank_card", normalized)
            ph = f"〔银行卡号_{bank_counter}〕"
            placeholders.append(ph)
            mapping[ph] = tok
            if "bank_card" not in sensitive_types:
                sensitive_types.append("bank_card")
            return ph

        redacted = BANK_CARD_RE.sub(_rep_bank, redacted)

        # 3. Mobile phones (11-digit CN mobile, including space/hyphen/full-width separated forms)
        phone_counter = 0

        def _rep_phone(m: re.Match[str]) -> str:
            nonlocal phone_counter, phone_token, phone_masked
            phone_counter += 1
            normalized = re.sub(r"[\s-]", "", m.group(0))
            tok, masked = self.tokenize("phone", normalized)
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

        # 4. Candidate name: redact known_name OR explicit self-introduction (e.g. "我叫张小川") even on Turn 1
        target_name = known_name.strip() if known_name else None
        if not target_name:
            from app.extractors import extract_name

            target_name = extract_name(redacted, expect_name=False)

        if target_name and len(target_name) >= 2 and target_name in redacted:
            tok, _ = self.tokenize("name", target_name)
            ph = "〔姓名_1〕"
            placeholders.append(ph)
            mapping[ph] = tok
            redacted = redacted.replace(target_name, ph)

        return RedactionResult(
            redacted_text=redacted,
            placeholders=placeholders,
            mapping=mapping,
            sensitive_types=sensitive_types,
            phone_token=phone_token,
            phone_masked=phone_masked,
        )


def contains_raw_sensitive_pii(text: str) -> bool:
    normalized = normalize_digits_and_separators(text)
    return bool(
        PHONE_RE.search(normalized)
        or ID_CARD_18_RE.search(normalized)
        or BANK_CARD_RE.search(normalized)
    )
