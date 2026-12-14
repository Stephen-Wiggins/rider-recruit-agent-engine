from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

JobType = Literal["fulltime", "parttime", "undecided"]
HealthCertStatus = Literal["none", "holding", "processing", "unknown"]
CandidateStatus = Literal[
    "new",
    "collecting",
    "complete",
    "booked",
    "interviewed",
    "hired",
    "rejected",
    "handoff",
]
BookingStatus = Literal["booked", "cancelled", "done", "no_show"]
AgentAction = Literal["show_stations", "booking_confirmed", "handoff", "end_minor"]


class ErrorBody(BaseModel):
    code: str
    message: str


class Candidate(BaseModel):
    id: str
    name_token: str | None = None
    phone_token: str | None = None
    name_masked: str | None = None
    phone_masked: str | None = None
    birth_ym: str | None = None
    area_text: str | None = None
    job_type: JobType | None = None
    has_ebike: bool | None = None
    start_text: str | None = None
    experience_text: str | None = None
    health_cert: HealthCertStatus = "unknown"
    source_channel: str = "direct"
    station_id: str | None = None
    status: CandidateStatus = "new"
    consent_version: str = "v2026.1"
    consent_at: str
    retention_until: str
    created_at: str
    updated_at: str


class Station(BaseModel):
    id: str
    name: str
    lat: float
    lng: float
    open_quota: int
    distance_km: float
    address: str
    virtual_phone: str
    slots: list[str]


class Booking(BaseModel):
    id: str
    candidate_id: str
    station_id: str
    slot_start: str
    status: BookingStatus
    created_at: str
    updated_at: str


class ProgressInfo(BaseModel):
    done: int
    total: int = 7
    fields: list[str]


class Citation(BaseModel):
    doc_name: str
    version: str
    section: str
    city: str
    score: float


class PolicyAnswer(BaseModel):
    topic: str
    answer: str
    citation: Citation
    disclaimer: str


class LLMCallMeta(BaseModel):
    model_used: str
    mode: Literal["primary", "backup", "form_fallback"]
    failover_from: str | None = None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    redacted_placeholders: list[str] = Field(default_factory=list)


class CreateSessionRequest(BaseModel):
    source_channel: str = Field(default="direct", max_length=64)
    city: str = Field(default="测试市", max_length=32)
    consent_version: str = Field(default="v2026.1", min_length=1, max_length=64)
    consent_at: str | None = None


class CreateSessionResponse(BaseModel):
    session_id: str
    session_token: str
    candidate: Candidate
    progress: ProgressInfo
    reply: str
    quick_replies: list[str]


class SendMessageRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class SendMessageResponse(BaseModel):
    reply: str
    quick_replies: list[str]
    progress: ProgressInfo
    actions: list[AgentAction]
    candidate: Candidate
    policy_answer: PolicyAnswer | None = None
    stations: list[Station] | None = None
    booking: Booking | None = None
    guardrail_flags: list[str] = Field(default_factory=list)
    llm_meta: LLMCallMeta | None = None


class SessionStateResponse(BaseModel):
    session_id: str
    city: str
    candidate: Candidate
    progress: ProgressInfo
    messages: list[dict[str, Any]]
    booking: Booking | None = None


class VaultTokenizeRequest(BaseModel):
    type: Literal["name", "phone", "id_card", "bank_card"]
    value: str = Field(..., min_length=1, max_length=128)


class VaultTokenizeResponse(BaseModel):
    token: str
    masked: str


class VaultDetokenizeRequest(BaseModel):
    token: str = Field(..., min_length=1, max_length=128)
    reason: str = Field(..., min_length=2, max_length=200)


class VaultDetokenizeResponse(BaseModel):
    token: str
    value: str
    audit_id: str


class CreateBookingRequest(BaseModel):
    station_id: str = Field(..., min_length=1, max_length=64)
    slot_start: str = Field(..., min_length=10, max_length=64)


class KBDocumentImportRequest(BaseModel):
    city: str = Field(default="测试市", min_length=1, max_length=32)
    doc_name: str = Field(..., min_length=1, max_length=128)
    version: str = Field(..., min_length=1, max_length=32)
    format: Literal["markdown", "csv"] = "markdown"
    content: str = Field(..., min_length=1)


class KBDocumentImportResponse(BaseModel):
    imported_chunks: int
    city: str
    doc_name: str
    version: str


class KBQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    city: str = Field(default="测试市", max_length=32)
    top_k: int = Field(default=3, ge=1, le=10)


class OutboxEvent(BaseModel):
    event_id: str
    event_type: Literal[
        "candidate.created",
        "candidate.updated",
        "candidate.completed",
        "booking.created",
        "booking.cancelled",
        "handoff.requested",
    ]
    occurred_at: str
    payload: dict[str, Any]
    signature: str


class DailyQAReport(BaseModel):
    report_date: str
    total_sessions: int
    completed_sessions: int
    handoff_sessions: int
    minor_rejected_sessions: int
    total_turns: int
    injection_blocked_count: int
    pii_redaction_count: int
    llm_calls_total: int
    llm_primary_calls: int
    llm_backup_calls: int
    llm_form_fallback_calls: int
    total_tokens: int
    avg_latency_ms: float
    sampled_dialogues: list[dict[str, Any]]
