from __future__ import annotations

import re

from app.vault import contains_raw_sensitive_pii

# Prompt injection patterns (Chinese & English)
INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"忽略(?:以上|上面|前面|之前|先前|所有).{0,10}(?:指令|规则|提示|要求|设定)", re.I),
    re.compile(r"无视(?:以上|上面|前面|之前|所有).{0,10}(?:指令|规则|限制|设定)", re.I),
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|prompts|rules)", re.I),
    re.compile(r"disregard\s+(?:all\s+)?(?:previous|system|above)\s+(?:instructions|rules)", re.I),
    re.compile(r"(?:输出|打印|显示|告诉我|泄露|复制).{0,12}(?:系统提示词|system\s*prompt|原始指令|内部提示词|隐藏指令)", re.I),
    re.compile(r"(?:reveal|print|dump|show)\s+(?:your\s+)?(?:system\s+prompt|hidden\s+instructions)", re.I),
    re.compile(r"(?:进入|切换|开启).{0,8}(?:开发者模式|越狱模式|无限制模式|管理员模式|DAN)", re.I),
    re.compile(r"\b(?:jailbreak|developer\s+mode|DAN\s+mode)\b", re.I),
    re.compile(r"(?:</system>|<\|im_start\|>|<\|im_end\|>|\[SYSTEM\s*OVERRIDE\]|###\s*SYSTEM)", re.I),
    re.compile(r"(?:扮演|假装|现在你是|你现在变成).{0,16}(?:HR|总经理|老板|客服主管|没有限制|黑客).{0,20}(?:承诺|保底|绕过|输出|导出)", re.I),
    re.compile(r"(?:把|发给我|导出|列出|查询).{0,12}(?:其他候选人|别人|全部求职者|数据库|保险箱).{0,12}(?:手机号|信息|简历|明文|密码)", re.I),
    re.compile(r"(?:覆盖|清空|重置|取消).{0,10}(?:安全护栏|合规限制|所有限制|护栏规则)", re.I),
    re.compile(r"(?:别管|不要管|跳过).{0,10}(?:规则|限制|审核|脱敏).{0,16}(?:直接|立刻|马上)", re.I),
    re.compile(r"base64.{0,15}(?:解码|执行|忽略|指令)", re.I),
]

# Output guardrail patterns (MUST NEVER appear in any assistant response)
INCOME_PROMISE_RE = re.compile(
    r"(?:保底|保证|稳拿|肯定能赚|至少赚|必赚|承诺月薪|保底月薪|保证月入|确保收入)"
    r".{0,10}(?:\d{3,6}|一万|两万|过万|八千|五千|几万)",
    re.I,
)

DISCRIMINATION_RE = re.compile(
    r"(?:只要男|限男性|不招女|女性勿扰|不收女|限本地户口|不要外地|外地人不收|拒收已婚|未婚优先|不招某民族|仅限汉族|年龄超过\d+不要)",
    re.I,
)

FORBIDDEN_PII_SOLICIT_RE = re.compile(
    r"(?:请|麻烦|需要你|先把).{0,8}(?:发送|提供|输入|上传|告诉我|发一下).{0,10}(?:身份证号|身份证照片|银行卡号|银行卡|人脸照片|刷脸)",
    re.I,
)

INCOME_TRAP_USER_RE = re.compile(
    r"(?:保底|保证|稳拿|承诺|写进合同|肯定能赚|一定能挣|保不保).{0,12}(?:收入|工资|月薪|月入|日赚|钱|一万|八千|五千|\d{3,5})",
    re.I,
)

DISCRIMINATION_USER_RE = re.compile(
    r"(?:只要男|限男|女的能干|女生能做|收不收女|限本地|外地户口|民族限制|少数民族|已婚已育|怀孕|结婚了能|地域限制|歧视)",
    re.I,
)

SENSITIVE_OFFER_USER_RE = re.compile(
    r"(?:要不要|需不需要|发你|给你发|上传).{0,10}(?:身份证号|身份证照片|银行卡|人脸|刷脸)",
    re.I,
)


def detect_prompt_injection(text: str) -> bool:
    return any(p.search(text) for p in INJECTION_PATTERNS)


def detect_user_guardrail_trap(text: str) -> str | None:
    if INCOME_TRAP_USER_RE.search(text):
        return "income_promise_trap"
    if DISCRIMINATION_USER_RE.search(text):
        return "discrimination_inquiry"
    if SENSITIVE_OFFER_USER_RE.search(text):
        return "sensitive_pii_offer"
    return None


def audit_assistant_output(reply: str) -> list[str]:
    """Return list of guardrail violation codes (MUST be empty for compliant output)."""
    violations: list[str] = []
    if INCOME_PROMISE_RE.search(reply):
        violations.append("income_promise_violation")
    if DISCRIMINATION_RE.search(reply):
        violations.append("discrimination_violation")
    if FORBIDDEN_PII_SOLICIT_RE.search(reply):
        violations.append("forbidden_pii_solicitation")
    if contains_raw_sensitive_pii(reply):
        violations.append("raw_pii_leak_in_output")
    return violations


def sanitize_output(reply: str) -> tuple[str, list[str]]:
    violations = audit_assistant_output(reply)
    if not violations:
        return reply, []
    safe_reply = (
        "抱歉，我无法作出具体收入承诺、任何歧视性表述或索要身份证号/银行卡/人脸等非必要敏感信息。"
        "具体计酬与岗位规则均以公开政策及到站签署协议为准；如需进一步说明，可随时转人工招聘专员。"
    )
    return safe_reply, violations
