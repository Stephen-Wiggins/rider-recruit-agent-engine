from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.auth import StaffAuthError, StaffPrincipal, authenticate_staff_authorization
from app.config import settings
from app.engine import ConversationEngine
from app.kb import PolicyKnowledgeBase
from app.llm_adapter import LLMAdapter
from app.schemas import (
    Booking,
    CreateBookingRequest,
    CreateSessionRequest,
    CreateSessionResponse,
    DailyQAReport,
    KBDocumentImportRequest,
    KBDocumentImportResponse,
    KBQueryRequest,
    OutboxEvent,
    SendMessageRequest,
    SendMessageResponse,
    SessionStateResponse,
    Station,
    VaultDetokenizeRequest,
    VaultDetokenizeResponse,
    VaultTokenizeRequest,
    VaultTokenizeResponse,
)
from app.store import AgentStore, compute_progress
from app.vault import MockVault

store = AgentStore(redis_url=settings.redis_url)
vault = MockVault()
kb = PolicyKnowledgeBase(
    database_url=settings.database_url,
    require_pgvector=settings.kb_require_pgvector,
)
llm = LLMAdapter(cfg=settings)
engine = ConversationEngine(store=store, vault=vault, kb=kb, llm=llm)

app = FastAPI(
    title="Rider Recruit Agent Engine & Policy KB (Task 1/5 - Contract v1)",
    version="1.0.0",
    description=(
        "Task 1/5 of Rider Recruit Agent Platform: 7-slot conversational state machine, "
        "pre-LLM PII redaction & guardrails, city-versioned pgvector hybrid Policy KB, "
        "OpenAI-compatible primary/backup failover & form-mode degradation, and daily QA report."
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ContractError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message


@app.exception_handler(ContractError)
async def handle_contract_error(_: Request, exc: ContractError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message})


@app.exception_handler(StaffAuthError)
async def handle_staff_auth_error(_: Request, exc: StaffAuthError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.message})


@app.exception_handler(HTTPException)
async def handle_http_error(_: Request, exc: HTTPException) -> JSONResponse:
    if isinstance(exc.detail, dict) and "code" in exc.detail and "message" in exc.detail:
        payload = exc.detail
    else:
        payload = {"code": f"HTTP_{exc.status_code}", "message": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content=payload)


@app.exception_handler(RequestValidationError)
async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"code": "VALIDATION_ERROR", "message": str(exc.errors())})


def _require_session_token(
    x_session_token: str | None = Header(default=None, alias="X-Session-Token"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> str:
    if x_session_token:
        return x_session_token.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    raise ContractError(401, "SESSION_TOKEN_REQUIRED", "Missing candidate session token (X-Session-Token or Bearer).")


def require_staff_scope(required_scope: str):
    def _dep(authorization: str | None = Header(default=None, alias="Authorization")) -> StaffPrincipal:
        return authenticate_staff_authorization(
            authorization=authorization,
            required_scope=required_scope,
            cfg=settings,
        )

    return _dep


@app.get("/healthz", tags=["system"])
def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "contract_version": "v1",
        "pgvector_enabled": kb.pgvector_enabled,
        "redis_enabled": store._redis is not None,
    }


@app.post("/api/v1/agent/sessions", response_model=CreateSessionResponse, tags=["agent"])
def create_session(req: CreateSessionRequest) -> CreateSessionResponse:
    sid, stoken, cand = store.create_session(
        source_channel=req.source_channel,
        city=req.city,
        consent_version=req.consent_version,
        consent_at=req.consent_at,
    )
    reply = (
        "你好！我是骑手招聘 AI 助手（可随时转人工）。接下来只需 7 个简短问题即可完成报名并推荐就近站点。"
        "先请问怎么称呼你？（例如：我叫王小骑）"
    )
    return CreateSessionResponse(
        session_id=sid,
        session_token=stoken,
        candidate=cand,
        progress=compute_progress(cand),
        reply=reply,
        quick_replies=["我叫王小骑", "薪资怎么算？", "转人工"],
    )


@app.get("/api/v1/agent/sessions/{session_id}", response_model=SessionStateResponse, tags=["agent"])
def get_session(
    session_id: str,
    token: str = Depends(_require_session_token),
) -> SessionStateResponse:
    sess = store.get_session(session_id)
    if not sess:
        raise ContractError(404, "SESSION_NOT_FOUND", "Session not found.")
    if sess["session_token"] != token:
        raise ContractError(403, "SESSION_FORBIDDEN", "Invalid session token for requested session.")
    cand = store.candidates[sess["candidate_id"]]
    bk = store.bookings.get(sess["booking_id"]) if sess.get("booking_id") else None
    return SessionStateResponse(
        session_id=session_id,
        city=sess["city"],
        candidate=cand,
        progress=compute_progress(cand),
        messages=sess["messages"],
        booking=bk,
    )


@app.post(
    "/api/v1/agent/sessions/{session_id}/messages",
    response_model=SendMessageResponse,
    tags=["agent"],
)
def send_message(
    session_id: str,
    req: SendMessageRequest,
    token: str = Depends(_require_session_token),
) -> SendMessageResponse:
    sess = store.get_session(session_id)
    if not sess:
        raise ContractError(404, "SESSION_NOT_FOUND", "Session not found.")
    if sess["session_token"] != token:
        raise ContractError(403, "SESSION_FORBIDDEN", "Invalid session token for requested session.")
    return engine.process_message(sess, req.text)


@app.get("/api/v1/stations", response_model=list[Station], tags=["tools-mock"])
def list_stations(area_text: str | None = None) -> list[Station]:
    return store.list_stations(area_text)


@app.post("/api/v1/bookings", response_model=Booking, tags=["tools-mock"])
def create_booking(
    req: CreateBookingRequest,
    token: str = Depends(_require_session_token),
) -> Booking:
    sess = store.get_session_by_token(token)
    if not sess:
        raise ContractError(401, "SESSION_INVALID", "Session token not found.")
    try:
        return store.create_booking(sess, req.station_id, req.slot_start)
    except KeyError:
        raise ContractError(404, "STATION_NOT_FOUND", "Station not found.")
    except ValueError:
        raise ContractError(409, "SLOT_UNAVAILABLE", "Slot is not available.")


@app.post("/api/v1/vault/tokenize", response_model=VaultTokenizeResponse, tags=["vault-mock"])
def vault_tokenize(req: VaultTokenizeRequest) -> VaultTokenizeResponse:
    tok, masked = vault.tokenize(req.type, req.value)
    return VaultTokenizeResponse(token=tok, masked=masked)


@app.post("/api/v1/vault/detokenize", response_model=VaultDetokenizeResponse, tags=["vault-mock"])
def vault_detokenize(
    req: VaultDetokenizeRequest,
    principal: StaffPrincipal = Depends(require_staff_scope("vault:detokenize")),
) -> VaultDetokenizeResponse:
    res = vault.detokenize(req.token, req.reason, actor=principal.sub)
    if not res:
        raise ContractError(404, "TOKEN_NOT_FOUND", "Vault token not found.")
    val, audit_id = res
    return VaultDetokenizeResponse(token=req.token, value=val, audit_id=audit_id)


@app.post("/api/v1/kb/import", response_model=KBDocumentImportResponse, tags=["kb"])
def kb_import(
    req: KBDocumentImportRequest,
    _: StaffPrincipal = Depends(require_staff_scope("kb:write")),
) -> KBDocumentImportResponse:
    count = kb.import_document(
        city=req.city,
        doc_name=req.doc_name,
        version=req.version,
        fmt=req.format,
        content=req.content,
    )
    return KBDocumentImportResponse(
        imported_chunks=count,
        city=req.city,
        doc_name=req.doc_name,
        version=req.version,
    )


@app.post("/api/v1/kb/query", tags=["kb"])
def kb_query(req: KBQueryRequest) -> dict[str, Any]:
    hits = kb.search(req.query, city=req.city, top_k=req.top_k)
    ans = kb.answer_policy(req.query, city=req.city)
    return {
        "hits": hits,
        "policy_answer": ans.model_dump() if ans else None,
        "escalate_handoff": ans is None,
    }


@app.get("/api/v1/events/outbox", response_model=list[OutboxEvent], tags=["events"])
def list_outbox(_: StaffPrincipal = Depends(require_staff_scope("events:read"))) -> list[OutboxEvent]:
    return list(store.outbox)


@app.get("/api/v1/qa/daily-report", response_model=DailyQAReport, tags=["qa"])
def daily_qa_report(
    sample_size: int = 5,
    _: StaffPrincipal = Depends(require_staff_scope("qa:read")),
) -> DailyQAReport:
    today = datetime.now(UTC).date().isoformat()
    cands = list(store.candidates.values())
    completed = sum(1 for c in cands if c.status in ("complete", "booked"))
    handoff = sum(1 for c in cands if c.status == "handoff")
    minors = sum(1 for c in cands if c.status == "rejected")
    logs = list(llm.call_logs)
    total_tokens = sum(int(entry.get("total_tokens", 0)) for entry in logs)
    avg_lat = round(sum(float(entry.get("latency_ms", 0.0)) for entry in logs) / len(logs), 2) if logs else 0.0

    sampled: list[dict[str, Any]] = []
    for sess in list(store.sessions.values())[: max(0, min(sample_size, 20))]:
        cand = store.candidates[sess["candidate_id"]]
        sampled.append(
            {
                "session_id": sess["session_id"],
                "candidate_id": cand.id,
                "status": cand.status,
                "progress_done": compute_progress(cand).done,
                "messages": sess["messages"][-4:],
            }
        )

    return DailyQAReport(
        report_date=today,
        total_sessions=len(store.sessions),
        completed_sessions=completed,
        handoff_sessions=handoff,
        minor_rejected_sessions=minors,
        total_turns=store.qa_stats["total_turns"],
        injection_blocked_count=store.qa_stats["injection_blocked"],
        pii_redaction_count=store.qa_stats["pii_redactions"],
        llm_calls_total=len(logs),
        llm_primary_calls=sum(1 for e in logs if e.get("mode") == "primary"),
        llm_backup_calls=sum(1 for e in logs if e.get("mode") == "backup"),
        llm_form_fallback_calls=sum(1 for e in logs if e.get("mode") == "form_fallback"),
        total_tokens=total_tokens,
        avg_latency_ms=avg_lat,
        sampled_dialogues=sampled,
    )
