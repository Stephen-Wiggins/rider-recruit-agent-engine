from __future__ import annotations

import hashlib
import hmac
import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from app.config import settings
from app.schemas import Booking, Candidate, OutboxEvent, ProgressInfo, Station
from app.vault import utc_now_iso


def compute_progress(cand: Candidate) -> ProgressInfo:
    fields: list[str] = []
    if cand.name_token:
        fields.append("称呼")
    if cand.birth_ym:
        fields.append("出生年月")
    if cand.area_text:
        fields.append("意向区域")
    if cand.job_type:
        fields.append("岗位意向")
    if cand.has_ebike is not None:
        fields.append("车辆")
    if cand.start_text:
        fields.append("到岗时间")
    if cand.experience_text:
        fields.append("配送经验")
    return ProgressInfo(done=len(fields), total=7, fields=fields)


def build_mock_stations() -> list[Station]:
    base = datetime.now(UTC).date() + timedelta(days=1)
    d1 = base.isoformat()
    d2 = (base + timedelta(days=1)).isoformat()
    return [
        Station(
            id="st_demo_01",
            name="云杉街道示范站",
            lat=31.2304,
            lng=121.4737,
            open_quota=12,
            distance_km=1.2,
            address="测试市晴岚区云杉街道示范路 88 号",
            virtual_phone="400-000-0101",
            slots=[f"{d1}T10:00:00+08:00", f"{d1}T14:30:00+08:00", f"{d2}T10:00:00+08:00"],
        ),
        Station(
            id="st_demo_02",
            name="滨河路中心站",
            lat=31.2198,
            lng=121.4892,
            open_quota=9,
            distance_km=2.5,
            address="测试市晴岚区滨河路 216 号 B 座",
            virtual_phone="400-000-0102",
            slots=[f"{d1}T11:00:00+08:00", f"{d1}T16:00:00+08:00", f"{d2}T14:00:00+08:00"],
        ),
        Station(
            id="st_demo_03",
            name="科创园北门站",
            lat=31.2441,
            lng=121.4566,
            open_quota=15,
            distance_km=3.8,
            address="测试市晴岚区科创大道 502 号北门",
            virtual_phone="400-000-0103",
            slots=[f"{d1}T09:30:00+08:00", f"{d1}T15:00:00+08:00", f"{d2}T11:00:00+08:00"],
        ),
    ]


class AgentStore:
    """Thread-safe state store with optional Redis/Valkey session mirror and HMAC-SHA256 outbox."""

    def __init__(self, redis_url: str = "") -> None:
        self._lock = threading.RLock()
        self._redis = None
        if redis_url:
            try:
                import redis

                client = redis.Redis.from_url(redis_url, decode_responses=True, socket_timeout=2)
                client.ping()
                self._redis = client
            except Exception:
                self._redis = None
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.candidates: dict[str, Candidate] = {}
            self.sessions: dict[str, dict[str, Any]] = {}
            self.token_to_session: dict[str, str] = {}
            self.bookings: dict[str, Booking] = {}
            self.outbox: list[OutboxEvent] = []
            self.stations: dict[str, Station] = {s.id: s for s in build_mock_stations()}
            self.qa_stats: dict[str, int] = {
                "total_turns": 0,
                "injection_blocked": 0,
                "pii_redactions": 0,
            }

    def _mirror_session(self, session: dict[str, Any]) -> None:
        if self._redis is None:
            return
        try:
            cand = self.candidates.get(session["candidate_id"])
            snap = {
                "session_id": session["session_id"],
                "candidate_id": session["candidate_id"],
                "city": session["city"],
                "status": cand.status if cand else "unknown",
                "turn_count": len(session["messages"]),
            }
            self._redis.setex(f"agent:session:{session['session_id']}", 86400, json.dumps(snap, ensure_ascii=False))
        except Exception:
            pass

    def emit_event(self, event_type: str, payload: dict[str, Any]) -> OutboxEvent:
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        sig = hmac.new(
            settings.webhook_hmac_secret.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        ev = OutboxEvent(
            event_id=f"evt_{uuid.uuid4().hex[:12]}",
            event_type=event_type,  # type: ignore[arg-type]
            occurred_at=utc_now_iso(),
            payload=payload,
            signature=sig,
        )
        with self._lock:
            self.outbox.append(ev)
        return ev

    def create_session(
        self,
        source_channel: str,
        city: str,
        consent_version: str,
        consent_at: str | None = None,
    ) -> tuple[str, str, Candidate]:
        now = utc_now_iso()
        c_at = consent_at or now
        retention = (datetime.now(UTC) + timedelta(days=180)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        cid = str(uuid.uuid4())
        sid = f"sess_{uuid.uuid4().hex[:12]}"
        stoken = f"st_{uuid.uuid4().hex}"
        cand = Candidate(
            id=cid,
            source_channel=source_channel or "direct",
            status="collecting",
            consent_version=consent_version,
            consent_at=c_at,
            retention_until=retention,
            created_at=now,
            updated_at=now,
        )
        sess = {
            "session_id": sid,
            "session_token": stoken,
            "candidate_id": cid,
            "city": city or settings.default_city,
            "known_name_raw": None,
            "messages": [],
            "booking_id": None,
        }
        with self._lock:
            self.candidates[cid] = cand
            self.sessions[sid] = sess
            self.token_to_session[stoken] = sid
        self._mirror_session(sess)
        self.emit_event(
            "candidate.created",
            {
                "candidate_id": cid,
                "source_channel": cand.source_channel,
                "consent_version": cand.consent_version,
                "consent_at": cand.consent_at,
            },
        )
        return sid, stoken, cand

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self.sessions.get(session_id)

    def get_session_by_token(self, token: str) -> dict[str, Any] | None:
        with self._lock:
            sid = self.token_to_session.get(token)
            return self.sessions.get(sid) if sid else None

    def list_stations(self, area_text: str | None = None) -> list[Station]:
        with self._lock:
            sts = list(self.stations.values())
        if area_text and "滨河" in area_text:
            sts.sort(key=lambda s: (0 if "滨河" in s.name else 1, s.distance_km, -s.open_quota))
        elif area_text and "科创" in area_text:
            sts.sort(key=lambda s: (0 if "科创" in s.name else 1, s.distance_km, -s.open_quota))
        else:
            sts.sort(key=lambda s: (s.distance_km, -s.open_quota))
        return sts

    def create_booking(self, session: dict[str, Any], station_id: str, slot_start: str) -> Booking:
        with self._lock:
            st = self.stations.get(station_id)
            if not st:
                raise KeyError("STATION_NOT_FOUND")
            if slot_start not in st.slots:
                raise ValueError("SLOT_UNAVAILABLE")
            cand = self.candidates[session["candidate_id"]]
            now = utc_now_iso()
            bk = Booking(
                id=f"bk_{uuid.uuid4().hex[:10]}",
                candidate_id=cand.id,
                station_id=st.id,
                slot_start=slot_start,
                status="booked",
                created_at=now,
                updated_at=now,
            )
            self.bookings[bk.id] = bk
            session["booking_id"] = bk.id
            cand.station_id = st.id
            cand.status = "booked"
            cand.updated_at = now
            self._mirror_session(session)
            self.emit_event(
                "booking.created",
                {
                    "booking_id": bk.id,
                    "candidate_id": cand.id,
                    "station_id": st.id,
                    "slot_start": slot_start,
                    "status": bk.status,
                },
            )
            return bk
