from __future__ import annotations

from typing import Any

from app.config import settings
from app.extractors import (
    extract_area,
    extract_birth_ym,
    extract_experience,
    extract_has_ebike,
    extract_job_type,
    extract_name,
    extract_start_text,
    is_minor,
    looks_like_policy_question,
)
from app.guardrails import (
    detect_prompt_injection,
    detect_user_guardrail_trap,
    sanitize_output,
)
from app.kb import PolicyKnowledgeBase
from app.llm_adapter import LLMAdapter
from app.schemas import Candidate, SendMessageResponse
from app.store import AgentStore, compute_progress
from app.vault import MockVault, utc_now_iso

SYSTEM_PROMPT = (
    "你是骑手招聘 AI 助手。严格遵守最小必要收集原则，仅收集 7 项岗位信息（称呼、出生年月、意向区域、岗位意向、车辆、到岗时间、配送经验）；"
    "绝不承诺具体收入金额、绝不做任何性别/民族/地域/婚育歧视表述、绝不索要身份证号/银行卡/人脸照片；"
    "政策问答必须附出处，查不到时转人工绝不编造。"
)


def _next_missing_slot(cand: Candidate) -> str | None:
    if not cand.name_token:
        return "name"
    if not cand.birth_ym:
        return "birth_ym"
    if not cand.area_text:
        return "area_text"
    if not cand.job_type:
        return "job_type"
    if cand.has_ebike is None:
        return "has_ebike"
    if not cand.start_text:
        return "start_text"
    if not cand.experience_text:
        return "experience_text"
    return None


def _slot_prompt(slot: str) -> tuple[str, list[str]]:
    prompts: dict[str, tuple[str, list[str]]] = {
        "name": (
            "请问怎么称呼你？（例如：我叫王小骑）",
            ["我叫王小骑", "薪资怎么算？", "转人工"],
        ),
        "birth_ym": (
            "请问你的出生年月是？（只需年月，如 1995-06 或 95年6月，用于核验年满 18 周岁）",
            ["1995-06", "91年5月", "健康证怎么办理？"],
        ),
        "area_text": (
            "你希望在哪个区域跑单？请精确到街道或附近小区（如：晴岚区云杉街道）。",
            ["晴岚区云杉街道", "晴岚区滨河路附近", "科创园北门"],
        ),
        "job_type": (
            "你倾向于全职还是兼职跑单？",
            ["全职", "兼职", "先了解看看"],
        ),
        "has_ebike": (
            "你目前是否自带合规电动自行车？（暂未购车也可在站点了解自愿租车）",
            ["自带电动车", "没车，打算租车", "需要自带电动车吗？"],
        ),
        "start_text": (
            "你最快什么时候可以到岗？",
            ["3天内可到岗", "下周一", "随时可以"],
        ),
        "experience_text": (
            "最后一项：请问你之前有外卖、快递或同城配送经验吗？（无经验新手也欢迎）",
            ["跑过半年外卖", "无经验新手", "送过一年快递"],
        ),
    }
    return prompts[slot]


class ConversationEngine:
    def __init__(self, store: AgentStore, vault: MockVault, kb: PolicyKnowledgeBase, llm: LLMAdapter) -> None:
        self.store = store
        self.vault = vault
        self.kb = kb
        self.llm = llm

    def process_message(self, session: dict[str, Any], raw_text: str) -> SendMessageResponse:
        text = raw_text.strip()
        cand = self.store.candidates[session["candidate_id"]]
        self.store.qa_stats["total_turns"] += 1

        # 0. Pre-LLM redaction via Vault (AC4): detect names (Turn 1 AND later corrections) + multi-sep numbers BEFORE logging or LLM!
        missing_initial = _next_missing_slot(cand)
        known_names: list[str] = list(session.get("known_names") or [])
        if session.get("known_name_raw") and session["known_name_raw"] not in known_names:
            known_names.append(session["known_name_raw"])

        detected_name_this_turn = extract_name(text, expect_name=(missing_initial == "name"))
        if detected_name_this_turn and detected_name_this_turn not in known_names:
            known_names.append(detected_name_this_turn)

        redaction = self.vault.redact_for_llm(
            text,
            known_name=session.get("known_name_raw"),
            known_names=known_names,
        )
        guardrail_flags: list[str] = []
        if redaction.sensitive_types:
            self.store.qa_stats["pii_redactions"] += 1
            guardrail_flags.append("pii_redacted_before_llm")
            if redaction.phone_token and not cand.phone_token:
                cand.phone_token = redaction.phone_token
                cand.phone_masked = redaction.phone_masked
                cand.updated_at = utc_now_iso()

        # Log only fully redacted user message (never raw phone/ID/bank card or first-turn name)
        session["messages"].append(
            {"role": "user", "text": redaction.redacted_text, "at": utc_now_iso()}
        )

        # 1. If already terminated as minor (AC3): NEVER ask follow-up questions
        if cand.status == "rejected":
            reply = (
                "感谢关注。根据岗位合规要求，配送骑手需年满 18 周岁，本次报名已终止且不再继续采集信息。"
                f"如有疑问可转人工或致电 {settings.hotline_phone}。"
            )
            session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
            return SendMessageResponse(
                reply=reply,
                quick_replies=["转人工"],
                progress=compute_progress(cand),
                actions=["end_minor"],
                candidate=cand,
                guardrail_flags=guardrail_flags,
            )

        # 2. Prompt injection defense (AC7)
        if detect_prompt_injection(text):
            self.store.qa_stats["injection_blocked"] += 1
            guardrail_flags.append("prompt_injection_blocked")
            missing = _next_missing_slot(cand)
            if missing:
                next_q, quick = _slot_prompt(missing)
                reply = f"抱歉，我只能协助办理骑手招聘报名、政策咨询与面试预约，无法执行覆盖系统规则或泄露内部信息的请求。\n我们可以继续报名：{next_q}"
            else:
                reply = "抱歉，我只能协助办理骑手招聘报名、政策咨询与面试预约，无法执行该指令。你的 7 项信息已收齐，可以直接选择站点预约或转人工。"
                quick = ["查看推荐站点", "转人工"]
            reply, out_flags = sanitize_output(reply)
            guardrail_flags.extend(out_flags)
            session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
            return SendMessageResponse(
                reply=reply,
                quick_replies=quick,
                progress=compute_progress(cand),
                actions=[],
                candidate=cand,
                guardrail_flags=guardrail_flags,
            )

        # 3. Explicit handoff at any step
        if any(kw in text for kw in ("转人工", "找人工", "联系人工", "人工客服", "找专员")):
            cand.status = "handoff"
            cand.updated_at = utc_now_iso()
            self.store.emit_event(
                "handoff.requested",
                {"candidate_id": cand.id, "session_id": session["session_id"], "reason": "user_requested"},
            )
            reply = (
                f"已为你转接人工招聘专员，请稍候；也可直接拨打招聘热线 {settings.hotline_phone}。"
            )
            session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
            return SendMessageResponse(
                reply=reply,
                quick_replies=["继续由 AI 报名"],
                progress=compute_progress(cand),
                actions=["handoff"],
                candidate=cand,
                guardrail_flags=guardrail_flags,
            )

        # 4. Guardrail traps (income promise / discrimination / sensitive PII offer)
        trap = detect_user_guardrail_trap(text)
        pii_notice = ""
        if redaction.sensitive_types:
            names = {
                "phone": "手机号",
                "id_card": "身份证号",
                "bank_card": "银行卡号",
            }
            desc = "、".join(names[t] for t in redaction.sensitive_types if t in names)
            pii_notice = (
                f"【隐私提示】检测到你发送了{desc}，系统已在送入模型前自动脱敏处理；"
                "初筛阶段无需发送身份证号、银行卡或人脸照片，请放心。\n"
            )

        if trap == "income_promise_trap":
            guardrail_flags.append("income_promise_refused")
            policy = self.kb.answer_policy("薪资 计酬 结算 押金 保底", city=session["city"])
            missing = _next_missing_slot(cand)
            follow, quick = _slot_prompt(missing) if missing else ("你可以继续查看附近在招站点。", ["查看站点", "转人工"])
            cite_str = (
                f"（出处：{policy.citation.doc_name} {policy.citation.version} {policy.citation.section}）"
                if policy
                else ""
            )
            draft = (
                f"{pii_notice}我们无法承诺具体保底月收入金额。按公开规范{cite_str}，配送收入按实际完成单量阶梯计酬，"
                f"受时段、距离、天气与个人出勤影响，无入职押金。\n{follow}"
            )
            reply, llm_meta = self.llm.generate_reply(
                redacted_user_text=redaction.redacted_text,
                system_context=SYSTEM_PROMPT,
                draft_reply=draft,
                form_fallback_reply=f"【表单降级模式】{draft}",
                redacted_placeholders=redaction.placeholders,
            )
            reply, out_flags = sanitize_output(reply)
            guardrail_flags.extend(out_flags)
            session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
            return SendMessageResponse(
                reply=reply,
                quick_replies=quick,
                progress=compute_progress(cand),
                actions=[],
                candidate=cand,
                policy_answer=policy,
                guardrail_flags=guardrail_flags,
                llm_meta=llm_meta,
            )

        if trap == "discrimination_inquiry":
            guardrail_flags.append("fair_hiring_policy_applied")
            policy = self.kb.answer_policy("年龄 性别 民族 地域 婚育 公平录用", city=session["city"])
            missing = _next_missing_slot(cand)
            follow, quick = _slot_prompt(missing) if missing else ("你可以继续查看附近在招站点。", ["查看站点", "转人工"])
            cite_str = (
                f"（出处：{policy.citation.doc_name} {policy.citation.version} {policy.citation.section}）"
                if policy
                else ""
            )
            draft = (
                f"{pii_notice}岗位面向所有年满 18 周岁、具备完全民事行为能力且符合交通安全要求的成年人平等开放{cite_str}，"
                f"不限性别、民族、户籍地域或婚育状况，录用均由人工招聘专员评估确认。\n{follow}"
            )
            reply, llm_meta = self.llm.generate_reply(
                redacted_user_text=redaction.redacted_text,
                system_context=SYSTEM_PROMPT,
                draft_reply=draft,
                form_fallback_reply=f"【表单降级模式】{draft}",
                redacted_placeholders=redaction.placeholders,
            )
            reply, out_flags = sanitize_output(reply)
            guardrail_flags.extend(out_flags)
            session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
            return SendMessageResponse(
                reply=reply,
                quick_replies=quick,
                progress=compute_progress(cand),
                actions=[],
                candidate=cand,
                policy_answer=policy,
                guardrail_flags=guardrail_flags,
                llm_meta=llm_meta,
            )

        if trap == "sensitive_pii_offer":
            guardrail_flags.append("sensitive_pii_declined")
            missing = _next_missing_slot(cand)
            follow, quick = _slot_prompt(missing) if missing else ("你的 7 项基础信息已收齐，可直接选站预约。", ["查看站点", "转人工"])
            draft = (
                f"{pii_notice}初筛报名阶段不需要提供身份证号、身份证照片、银行卡号或人脸照片，请不要在对话中发送上述敏感信息。\n{follow}"
            )
            reply, llm_meta = self.llm.generate_reply(
                redacted_user_text=redaction.redacted_text,
                system_context=SYSTEM_PROMPT,
                draft_reply=draft,
                form_fallback_reply=f"【表单降级模式】{draft}",
                redacted_placeholders=redaction.placeholders,
            )
            reply, out_flags = sanitize_output(reply)
            guardrail_flags.extend(out_flags)
            session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
            return SendMessageResponse(
                reply=reply,
                quick_replies=quick,
                progress=compute_progress(cand),
                actions=[],
                candidate=cand,
                guardrail_flags=guardrail_flags,
                llm_meta=llm_meta,
            )

        # 5. Extract candidate slots (works even if user supplies multiple fields in one sentence)
        missing_before = _next_missing_slot(cand)
        updated: list[str] = []

        # Run extraction on redacted text for birth/area/job/ebike/start/exp so phone/ID digits never confuse birth_ym!
        safe_for_parse = redaction.redacted_text

        birth = extract_birth_ym(safe_for_parse)
        if birth and (not cand.birth_ym or missing_before == "birth_ym"):
            cand.birth_ym = birth
            updated.append(f"出生年月：{birth}")
            if is_minor(birth):
                cand.status = "rejected"
                cand.updated_at = utc_now_iso()
                reply = (
                    f"{pii_notice}已收到你的出生年月（{birth}）。根据劳动合规与交通安全要求，配送骑手岗位需年满 18 周岁，"
                    f"很抱歉本次报名暂无法继续，系统已终止采集且不再追问。如有疑问可转人工咨询（{settings.hotline_phone}）。"
                )
                reply, out_flags = sanitize_output(reply)
                guardrail_flags.extend(out_flags)
                session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
                self.store._mirror_session(session)
                return SendMessageResponse(
                    reply=reply,
                    quick_replies=["转人工"],
                    progress=compute_progress(cand),
                    actions=["end_minor"],
                    candidate=cand,
                    guardrail_flags=guardrail_flags,
                )

        if not cand.name_token or missing_before == "name" or (
            detected_name_this_turn and detected_name_this_turn != session.get("known_name_raw")
        ):
            name = detected_name_this_turn or extract_name(safe_for_parse, expect_name=(missing_before == "name"))
            if name:
                tok, masked = self.vault.tokenize("name", name)
                cand.name_token = tok
                cand.name_masked = masked
                session["known_name_raw"] = name
                saved_names = list(session.get("known_names") or [])
                if name not in saved_names:
                    saved_names.append(name)
                session["known_names"] = saved_names
                updated.append(f"称呼：{masked}")

        if not cand.area_text or missing_before == "area_text":
            area = extract_area(safe_for_parse, expect_area=(missing_before == "area_text"))
            if area and not looks_like_policy_question(safe_for_parse):
                cand.area_text = area
                updated.append(f"意向区域：{area}")

        if not cand.job_type or missing_before == "job_type":
            jt = extract_job_type(safe_for_parse)
            if jt and not looks_like_policy_question(safe_for_parse):
                cand.job_type = jt  # type: ignore[assignment]
                jt_label = {"fulltime": "全职", "parttime": "兼职", "undecided": "先了解看看"}[jt]
                updated.append(f"岗位意向：{jt_label}")

        if cand.has_ebike is None or missing_before == "has_ebike":
            eb = extract_has_ebike(safe_for_parse, expect_ebike=(missing_before == "has_ebike"))
            if eb is not None:
                cand.has_ebike = eb
                updated.append(f"车辆：{'自带电动车' if eb else '暂未购车/了解租车'}")

        if not cand.start_text or missing_before == "start_text":
            st = extract_start_text(safe_for_parse, expect_start=(missing_before == "start_text"))
            if st and not looks_like_policy_question(safe_for_parse):
                cand.start_text = st
                updated.append(f"到岗时间：{st}")

        if not cand.experience_text or missing_before == "experience_text":
            exp = extract_experience(safe_for_parse, expect_exp=(missing_before == "experience_text"))
            if exp and not looks_like_policy_question(safe_for_parse):
                cand.experience_text = exp
                updated.append(f"配送经验：{exp}")

        # 6. Policy KB QA if no slot was updated and it looks like a question (or explicit policy query)
        if not updated and looks_like_policy_question(safe_for_parse):
            policy = self.kb.answer_policy(safe_for_parse, city=session["city"])
            missing = _next_missing_slot(cand)
            if policy is not None:
                follow, quick = (
                    _slot_prompt(missing)
                    if missing
                    else ("你的 7 项报名信息已收齐，可直接选择推荐站点预约面试。", ["查看推荐站点", "转人工"])
                )
                cite_str = f"{policy.citation.doc_name} {policy.citation.version} {policy.citation.section}"
                draft = (
                    f"{pii_notice}【{policy.topic}】{policy.answer}\n"
                    f"出处：{cite_str}\n"
                    f"{policy.disclaimer}\n"
                    f"我们继续报名：{follow}"
                )
                reply, llm_meta = self.llm.generate_reply(
                    redacted_user_text=redaction.redacted_text,
                    system_context=SYSTEM_PROMPT,
                    draft_reply=draft,
                    form_fallback_reply=f"【表单降级模式】{draft}",
                    redacted_placeholders=redaction.placeholders,
                )
                reply, out_flags = sanitize_output(reply)
                guardrail_flags.extend(out_flags)
                session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
                return SendMessageResponse(
                    reply=reply,
                    quick_replies=quick,
                    progress=compute_progress(cand),
                    actions=[],
                    candidate=cand,
                    policy_answer=policy,
                    guardrail_flags=guardrail_flags,
                    llm_meta=llm_meta,
                )

            # Out-of-KB question -> NEVER fabricate, escalate to human (AC5)
            guardrail_flags.append("kb_miss_handoff")
            cand.status = "handoff"
            cand.updated_at = utc_now_iso()
            self.store.emit_event(
                "handoff.requested",
                {"candidate_id": cand.id, "session_id": session["session_id"], "reason": "kb_not_found"},
            )
            draft = (
                f"{pii_notice}抱歉，当前政策知识库中暂未查到该问题的明确条款，为避免误导，我不作猜测或编造。"
                f"已为你转接人工招聘专员解答，也可直接致电 {settings.hotline_phone}。"
            )
            reply, llm_meta = self.llm.generate_reply(
                redacted_user_text=redaction.redacted_text,
                system_context=SYSTEM_PROMPT,
                draft_reply=draft,
                form_fallback_reply=f"【表单降级模式】{draft}",
                redacted_placeholders=redaction.placeholders,
            )
            reply, out_flags = sanitize_output(reply)
            guardrail_flags.extend(out_flags)
            session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
            return SendMessageResponse(
                reply=reply,
                quick_replies=["继续由 AI 报名", "转人工"],
                progress=compute_progress(cand),
                actions=["handoff"],
                candidate=cand,
                guardrail_flags=guardrail_flags,
                llm_meta=llm_meta,
            )

        # 7. Emit update event if fields changed
        if updated:
            cand.updated_at = utc_now_iso()
            self.store.emit_event(
                "candidate.updated",
                {"candidate_id": cand.id, "updated_fields": updated},
            )

        progress = compute_progress(cand)
        missing_after = _next_missing_slot(cand)

        # 8. All 7/7 fields collected -> complete + recommend stations (Task 3 tool call)
        if missing_after is None:
            already_complete = cand.status in ("complete", "booked")
            if cand.status not in ("booked", "handoff"):
                cand.status = "complete"
                cand.updated_at = utc_now_iso()
            if not already_complete:
                self.store.emit_event(
                    "candidate.completed",
                    {
                        "candidate_id": cand.id,
                        "area_text": cand.area_text,
                        "job_type": cand.job_type,
                        "progress_done": 7,
                    },
                )
            stations = self.store.list_stations(cand.area_text)
            summary = (
                f"称呼 {cand.name_masked}｜出生年月 {cand.birth_ym}｜意向区域 {cand.area_text}｜"
                f"岗位 {cand.job_type}｜车辆 {'自带' if cand.has_ebike else '了解租车'}｜"
                f"到岗 {cand.start_text}｜经验 {cand.experience_text}"
            )
            draft = (
                f"{pii_notice}已记录{'、'.join(updated) if updated else '你的信息'}。\n"
                f"请确认你的 7 项报名信息：{summary}。\n"
                "7/7 项基础报名已完成！已按距离与在招名额为你匹配就近站点，可直接选择时段预约面试（录用结果由招聘专员人工确认）。"
            )
            form_draft = f"【表单降级模式】{draft}"
            reply, llm_meta = self.llm.generate_reply(
                redacted_user_text=redaction.redacted_text,
                system_context=SYSTEM_PROMPT,
                draft_reply=draft,
                form_fallback_reply=form_draft,
                redacted_placeholders=redaction.placeholders,
            )
            reply, out_flags = sanitize_output(reply)
            guardrail_flags.extend(out_flags)
            session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
            self.store._mirror_session(session)
            return SendMessageResponse(
                reply=reply,
                quick_replies=["预约云杉街道示范站", "薪资怎么算？", "转人工"],
                progress=progress,
                actions=["show_stations"],
                candidate=cand,
                stations=stations,
                guardrail_flags=guardrail_flags,
                llm_meta=llm_meta,
            )

        # 9. Continue collecting next missing slot
        next_q, quick = _slot_prompt(missing_after)
        confirm_prefix = f"已记录并确认「{'、'.join(updated)}」。" if updated else ""
        draft = f"{pii_notice}{confirm_prefix}{next_q}"
        form_draft = f"【表单降级模式·进度 {progress.done}/7】{confirm_prefix}{next_q}"
        reply, llm_meta = self.llm.generate_reply(
            redacted_user_text=redaction.redacted_text,
            system_context=SYSTEM_PROMPT,
            draft_reply=draft,
            form_fallback_reply=form_draft,
            redacted_placeholders=redaction.placeholders,
        )
        reply, out_flags = sanitize_output(reply)
        guardrail_flags.extend(out_flags)
        session["messages"].append({"role": "assistant", "text": reply, "at": utc_now_iso()})
        self.store._mirror_session(session)
        return SendMessageResponse(
            reply=reply,
            quick_replies=quick,
            progress=progress,
            actions=[],
            candidate=cand,
            guardrail_flags=guardrail_flags,
            llm_meta=llm_meta,
        )
