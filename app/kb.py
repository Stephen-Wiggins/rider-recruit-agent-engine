from __future__ import annotations

import csv
import hashlib
import io
import logging
import math
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.schemas import Citation, PolicyAnswer

logger = logging.getLogger(__name__)

EMBED_DIM = 64
POLICY_DISCLAIMER = "免责声明：政策答复基于当前公开条款生成，具体标准以到站签署协议与最新公示为准。"

# Core policy domain keywords to anchor hybrid retrieval precision
DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "计酬": ["薪资", "工资", "多少钱", "单价", "计酬", "结算", "月结", "周结", "押金", "提现", "发薪", "保底", "收入", "挣多少", "赚多少"],
    "激励": ["高峰", "午高峰", "晚高峰", "雨雪", "恶劣天气", "天气补贴", "补贴", "冲单", "激励", "奖励"],
    "车辆": ["电动车", "电瓶车", "租车", "购车", "头盔", "餐箱", "装备", "反光背心", "配车", "买车"],
    "换电": ["换电", "电池", "换电柜", "充电", "月卡"],
    "健康证": ["健康证", "食品健康", "办证", "健康体检"],
    "保险": ["保险", "工伤", "职业伤害", "意外险", "保费", "理赔", "安全培训"],
    "排班": ["排班", "调休", "兼职", "全职", "在线时长", "请假", "上班时间", "自由", "几点"],
    "公平": ["年龄", "18周岁", "性别", "女生", "男性", "民族", "户口", "外地", "已婚", "婚育", "带教", "新人培训", "新手"],
}


def compute_embedding(content: str) -> list[float]:
    """Deterministic 64-dim L2-normalized char-bigram + token hashing embedding (zero external models)."""
    vec = [0.0] * EMBED_DIM
    cleaned = re.sub(r"\s+", "", content.lower())
    grams: list[str] = []
    for n in (1, 2, 3):
        if len(cleaned) >= n:
            grams.extend(cleaned[i : i + n] for i in range(len(cleaned) - n + 1))
    # Boost canonical domain tokens so semantically related queries align tightly
    for domain, kws in DOMAIN_KEYWORDS.items():
        if any(kw in cleaned for kw in kws):
            grams.extend([f"__dom_{domain}"] * 6)
    for g in grams:
        digest = hashlib.blake2b(g.encode("utf-8"), digest_size=4).digest()
        idx = int.from_bytes(digest, "big") % EMBED_DIM
        sign = 1.0 if (digest[0] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def cosine_sim(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


def _keyword_score(query: str, title: str, content: str) -> float:
    q = query.lower()
    doc_text = f"{title} {content}".lower()
    matched_domains = 0
    query_domains = 0
    for kws in DOMAIN_KEYWORDS.values():
        q_hit = any(kw in q for kw in kws)
        if q_hit:
            query_domains += 1
            if any(kw in doc_text for kw in kws):
                matched_domains += 1
    domain_ratio = matched_domains / query_domains if query_domains > 0 else 0.0

    # Direct Chinese 2-gram overlap (excluding common question stop-bigrams)
    stop = {"怎么", "请问", "可以", "吗？", "什么", "有没有", "是否", "如何", "你们", "这边", "这里", "这个", "那个", "一下"}
    q_clean = re.sub(r"[^\u4e00-\u9fa5a-z0-9]", "", q)
    bigrams = {q_clean[i : i + 2] for i in range(max(0, len(q_clean) - 1))} - stop
    if not bigrams:
        overlap = 0.0
    else:
        hits = sum(1 for bg in bigrams if bg in doc_text)
        overlap = hits / len(bigrams)
    return 0.65 * domain_ratio + 0.35 * overlap


@dataclass
class KBChunk:
    id: str
    city: str
    doc_name: str
    version: str
    section: str
    title: str
    content: str
    embedding: list[float]


def parse_markdown_policy(city: str, doc_name: str, version: str, md_text: str) -> list[KBChunk]:
    chunks: list[KBChunk] = []
    current_sec = "总则"
    current_title = doc_name
    buf: list[str] = []

    def _flush() -> None:
        body = "\n".join(buf).strip()
        if not body:
            return
        emb = compute_embedding(f"{current_title} {body}")
        chunks.append(
            KBChunk(
                id=f"kb_{uuid.uuid4().hex[:10]}",
                city=city,
                doc_name=doc_name,
                version=version,
                section=current_sec,
                title=current_title,
                content=body,
                embedding=emb,
            )
        )

    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if line.startswith("# ") or line.startswith(">"):
            continue
        if line.startswith("## "):
            _flush()
            buf = []
            heading = line[3:].strip()
            parts = heading.split(" ", 1)
            if len(parts) == 2 and ("第" in parts[0] or "条" in parts[0] or re.match(r"^\d", parts[0])):
                # Handle "第 1.1 条 标题"
                m = re.match(r"^(第\s*[\d.]+\s*条)\s*(.*)$", heading)
                if m:
                    current_sec = m.group(1).strip()
                    current_title = m.group(2).strip() or current_sec
                else:
                    current_sec = parts[0]
                    current_title = parts[1].strip()
            else:
                current_sec = heading
                current_title = heading
        elif line:
            buf.append(line)
    _flush()
    return chunks


def parse_csv_policy(city: str, doc_name: str, version: str, csv_text: str) -> list[KBChunk]:
    chunks: list[KBChunk] = []
    reader = csv.DictReader(io.StringIO(csv_text))
    for row in reader:
        sec = (row.get("section") or "条款").strip()
        title = (row.get("title") or sec).strip()
        body = (row.get("content") or "").strip()
        if not body:
            continue
        row_city = (row.get("city") or city).strip()
        row_doc = (row.get("doc_name") or doc_name).strip()
        row_ver = (row.get("version") or version).strip()
        chunks.append(
            KBChunk(
                id=f"kb_{uuid.uuid4().hex[:10]}",
                city=row_city,
                doc_name=row_doc,
                version=row_ver,
                section=sec,
                title=title,
                content=body,
                embedding=compute_embedding(f"{title} {body}"),
            )
        )
    return chunks


class PolicyKnowledgeBase:
    """City + version scoped Policy KB with PostgreSQL pgvector + keyword hybrid search (and in-memory fallback)."""

    MIN_HYBRID_SCORE = 0.38

    def __init__(self, database_url: str = "", require_pgvector: bool = False) -> None:
        self._lock = threading.RLock()
        self._chunks: list[KBChunk] = []
        self._engine: Engine | None = None
        self.pgvector_enabled = False
        self.require_pgvector = require_pgvector
        if database_url:
            self._init_pg(database_url)
        elif require_pgvector:
            raise RuntimeError("KB_REQUIRE_PGVECTOR is enabled but DATABASE_URL is empty.")
        self.seed_default_policies()

    def _init_pg(self, database_url: str) -> None:
        try:
            engine = create_engine(database_url, pool_pre_ping=True)
            with engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
                conn.execute(
                    text(
                        f"""
                        CREATE TABLE IF NOT EXISTS policy_chunks (
                            id TEXT PRIMARY KEY,
                            city TEXT NOT NULL,
                            doc_name TEXT NOT NULL,
                            version TEXT NOT NULL,
                            section TEXT NOT NULL,
                            title TEXT NOT NULL,
                            content TEXT NOT NULL,
                            embedding vector({EMBED_DIM}) NOT NULL
                        )
                        """
                    )
                )
            self._engine = engine
            self.pgvector_enabled = True
        except Exception as exc:
            self._engine = None
            self.pgvector_enabled = False
            logger.warning(
                "PostgreSQL pgvector initialization failed (%s); falling back to in-memory hybrid KB.",
                exc,
            )
            if self.require_pgvector:
                raise RuntimeError(f"pgvector initialization failed in strict mode: {exc}") from exc

    def reset(self) -> None:
        with self._lock:
            self._chunks = []
            if self._engine is not None:
                with self._engine.begin() as conn:
                    conn.execute(text("DELETE FROM policy_chunks"))
        self.seed_default_policies()

    def seed_default_policies(self) -> None:
        seed_path = Path(__file__).resolve().parent.parent / "data" / "policies" / "city_demo_v2026_1.md"
        if not seed_path.exists():
            return
        with self._lock:
            if any(c.doc_name == "《测试市骑手计酬与补贴规范》" and c.version == "v2026.1" for c in self._chunks):
                return
        self.import_document(
            city="测试市",
            doc_name="《测试市骑手计酬与补贴规范》",
            version="v2026.1",
            fmt="markdown",
            content=seed_path.read_text(encoding="utf-8"),
        )

    def import_document(
        self, city: str, doc_name: str, version: str, fmt: str, content: str
    ) -> int:
        chunks = (
            parse_csv_policy(city, doc_name, version, content)
            if fmt == "csv"
            else parse_markdown_policy(city, doc_name, version, content)
        )
        with self._lock:
            # Replace same (city, doc_name, version) chunks cleanly
            self._chunks = [
                c
                for c in self._chunks
                if not (c.city == city and c.doc_name == doc_name and c.version == version)
            ]
            self._chunks.extend(chunks)
            if self._engine is not None:
                with self._engine.begin() as conn:
                    conn.execute(
                        text(
                            "DELETE FROM policy_chunks WHERE city=:city AND doc_name=:doc AND version=:ver"
                        ),
                        {"city": city, "doc": doc_name, "ver": version},
                    )
                    for ch in chunks:
                        vec_literal = "[" + ",".join(str(x) for x in ch.embedding) + "]"
                        conn.execute(
                            text(
                                """
                                INSERT INTO policy_chunks
                                  (id, city, doc_name, version, section, title, content, embedding)
                                VALUES
                                  (:id, :city, :doc, :ver, :sec, :title, :content, CAST(:emb AS vector))
                                """
                            ),
                            {
                                "id": ch.id,
                                "city": ch.city,
                                "doc": ch.doc_name,
                                "ver": ch.version,
                                "sec": ch.section,
                                "title": ch.title,
                                "content": ch.content,
                                "emb": vec_literal,
                            },
                        )
        return len(chunks)

    def search(self, query: str, city: str = "测试市", top_k: int = 3) -> list[dict[str, Any]]:
        q_emb = compute_embedding(query)
        candidates: list[tuple[KBChunk, float]] = []

        if self._engine is not None:
            vec_literal = "[" + ",".join(str(x) for x in q_emb) + "]"
            with self._engine.connect() as conn:
                rows = conn.execute(
                    text(
                        """
                        SELECT id, city, doc_name, version, section, title, content,
                               (1 - (embedding <=> CAST(:qvec AS vector))) AS vec_sim
                        FROM policy_chunks
                        WHERE city = :city
                        ORDER BY embedding <=> CAST(:qvec AS vector)
                        LIMIT 20
                        """
                    ),
                    {"qvec": vec_literal, "city": city},
                ).fetchall()
            for r in rows:
                ch = KBChunk(
                    id=r[0],
                    city=r[1],
                    doc_name=r[2],
                    version=r[3],
                    section=r[4],
                    title=r[5],
                    content=r[6],
                    embedding=[],
                )
                vec_sim = max(0.0, float(r[7]))
                kw_sim = _keyword_score(query, ch.title, ch.content)
                hybrid = round(0.45 * vec_sim + 0.55 * kw_sim, 4)
                candidates.append((ch, hybrid))
        else:
            with self._lock:
                scoped = [c for c in self._chunks if c.city == city] or list(self._chunks)
            for ch in scoped:
                vec_sim = max(0.0, cosine_sim(q_emb, ch.embedding))
                kw_sim = _keyword_score(query, ch.title, ch.content)
                hybrid = round(0.45 * vec_sim + 0.55 * kw_sim, 4)
                candidates.append((ch, hybrid))

        candidates.sort(key=lambda x: x[1], reverse=True)
        return [
            {
                "id": ch.id,
                "city": ch.city,
                "doc_name": ch.doc_name,
                "version": ch.version,
                "section": ch.section,
                "title": ch.title,
                "content": ch.content,
                "score": score,
            }
            for ch, score in candidates[:top_k]
        ]

    def answer_policy(self, query: str, city: str = "测试市") -> PolicyAnswer | None:
        hits = self.search(query, city=city, top_k=3)
        if not hits or hits[0]["score"] < self.MIN_HYBRID_SCORE:
            return None
        best = hits[0]
        return PolicyAnswer(
            topic=best["title"],
            answer=best["content"],
            citation=Citation(
                doc_name=best["doc_name"],
                version=best["version"],
                section=best["section"],
                city=best["city"],
                score=best["score"],
            ),
            disclaimer=POLICY_DISCLAIMER,
        )
