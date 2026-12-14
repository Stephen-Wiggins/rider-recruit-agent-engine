from __future__ import annotations

import re
from datetime import UTC, datetime

CN_DIGITS = {
    "零": "0",
    "〇": "0",
    "一": "1",
    "二": "2",
    "两": "2",
    "三": "3",
    "四": "4",
    "五": "5",
    "六": "6",
    "七": "7",
    "八": "8",
    "九": "9",
}

NON_NAME_WORDS = {
    "全职",
    "兼职",
    "转人工",
    "人工",
    "有车",
    "没车",
    "自带",
    "租车",
    "随时",
    "新手",
    "无经验",
    "没干过",
    "你好",
    "您好",
    "谢谢",
    "好的",
    "可以",
    "查看站点",
    "推荐站点",
    "怎么算",
    "不清楚",
    "来面试",
    "来报名",
    "来应聘",
    "来咨询",
    "外地人",
    "本地人",
    "女骑手",
    "男骑手",
    "新骑手",
    "骑手",
    "小白",
    "学生",
    "女生",
    "男生",
    "零基础",
    "第一次",
}

NON_NAME_PREFIXES = (
    "来面试",
    "来报名",
    "来应聘",
    "来咨询",
    "想报名",
    "想应聘",
    "之前",
    "已经",
    "正在",
    "没有",
    "不是",
    "外地",
    "本地",
    "新手",
    "小白",
    "全职",
    "兼职",
)

POLICY_QUESTION_CUES = (
    "怎么",
    "多少",
    "是不是",
    "要不要",
    "需不需要",
    "有没有",
    "能不能",
    "可以吗",
    "行不行",
    "吗",
    "？",
    "?",
    "政策",
    "规定",
    "规则",
    "要求",
    "标准",
    "费用",
    "报销",
    "押金",
    "补贴",
    "健康证",
    "保险",
    "换电",
    "排班",
    "薪资",
    "工资",
    "结算",
    "期权",
    "宿舍",
    "报销",
)


def _cn_month_to_int(s: str) -> int | None:
    s = s.strip()
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if s.startswith("十") and len(s) == 2 and s[1] in CN_DIGITS:
        return 10 + int(CN_DIGITS[s[1]])
    if len(s) == 1 and s in CN_DIGITS:
        return int(CN_DIGITS[s])
    return None


def _expand_two_digit_year(yy: int) -> int:
    # 00..26 -> 2000..2026; 27..99 -> 1927..1999
    return 2000 + yy if yy <= 26 else 1900 + yy


def extract_birth_ym(text: str) -> str | None:
    cleaned = text.strip()
    # 1. Explicit 4-digit YYYY-MM / YYYY年M月 / YYYY.M / YYYY/M
    m4 = re.search(r"(19\d{2}|20\d{2})\s*[-/.年]\s*(\d{1,2})\s*月?", cleaned)
    if m4:
        y, mo = int(m4.group(1)), int(m4.group(2))
        if 1945 <= y <= 2026 and 1 <= mo <= 12:
            return f"{y:04d}-{mo:02d}"

    # 2. Compact 6-digit YYYYMM (only if not inside phone/ID/bank card)
    m6 = re.search(r"(?<!\d)((?:19|20)\d{2})(0[1-9]|1[0-2])(?!\d)", cleaned)
    if m6:
        y, mo = int(m6.group(1)), int(m6.group(2))
        if 1945 <= y <= 2026:
            return f"{y:04d}-{mo:02d}"

    # 3. Colloquial 2-digit year: "91年5月", "98.11", "09年3月", "95/6"
    m2 = re.search(r"(?<!\d)(\d{2})\s*(?:年的|年|[-/.])\s*(\d{1,2})\s*月?", cleaned)
    if m2:
        yy, mo = int(m2.group(1)), int(m2.group(2))
        y = _expand_two_digit_year(yy)
        if 1945 <= y <= 2026 and 1 <= mo <= 12:
            return f"{y:04d}-{mo:02d}"

    # 4. Chinese numerals: "九一年五月", "零九年三月", "九八年十一月"
    mcn = re.search(r"([零〇一二三四五六七八九]{2})\s*年\s*(十[一二]|[一二三四五六七八九十])\s*月", cleaned)
    if mcn:
        yy = int(CN_DIGITS[mcn.group(1)[0]] + CN_DIGITS[mcn.group(1)[1]])
        mo = _cn_month_to_int(mcn.group(2))
        if mo and 1 <= mo <= 12:
            y = _expand_two_digit_year(yy)
            return f"{y:04d}-{mo:02d}"

    # 5. Explicit underage age statement like "我今年16岁" / "17岁"
    mage = re.search(r"(?:今年|我|刚满|才)?\s*(1[0-7])\s*岁", cleaned)
    if mage:
        age = int(mage.group(1))
        now = datetime.now(UTC)
        return f"{now.year - age:04d}-{now.month:02d}"

    return None


def is_minor(birth_ym: str) -> bool:
    year, month = map(int, birth_ym.split("-"))
    now = datetime.now(UTC)
    age = now.year - year - (1 if now.month < month else 0)
    return age < 18


def extract_name(text: str, expect_name: bool = False) -> str | None:
    cleaned = text.strip()
    m = re.search(
        r"(我叫|改叫|其实叫|叫我|姓名是|姓名[:：]|称呼[:：]|名字是|名字叫|我是)\s*([\u4e00-\u9fa5A-Za-z·]{2,12})",
        cleaned,
    )
    if m:
        prefix, raw_cand = m.group(1), m.group(2).strip()
        cand = re.split(r"[，,。！？\s]|出生|今年|住在|在|想做|打算|之前|就行|吧|啊", raw_cand)[0]
        if (
            len(cand) >= 2
            and cand not in NON_NAME_WORDS
            and not any(cand.startswith(p) for p in NON_NAME_PREFIXES)
            and not (prefix == "我是" and cand.endswith("的"))
        ):
            return cand
    m_sur = re.search(r"姓([\u4e00-\u9fa5])(?:[，,\s]*(?:叫|称呼)?([\u4e00-\u9fa5]{1,3}))?", cleaned)
    if m_sur:
        if m_sur.group(2):
            return m_sur.group(2)
        return f"{m_sur.group(1)}师傅"
    m_sf = re.search(r"([\u4e00-\u9fa5])(?:师傅|先生|女士|同学)", cleaned)
    if m_sf and expect_name:
        return m_sf.group(0)
    if expect_name and re.fullmatch(r"[\u4e00-\u9fa5·]{2,6}", cleaned) and cleaned not in NON_NAME_WORDS:
        return cleaned
    return None


def extract_area(text: str, expect_area: bool = False) -> str | None:
    cleaned = text.strip()
    # Normalize common typo "街到" -> "街道"
    normalized = cleaned.replace("街到", "街道").replace("区镇", "区")
    m = re.search(
        r"(?:住在|住|在|意向区域[:：]?|区域[:：]?|想在|靠近)?\s*([\u4e00-\u9fa50-9A-Za-z]{2,20}(?:区|县|街道|镇|路|园|广场|小区|商圈|新城|大道)[\u4e00-\u9fa50-9A-Za-z]{0,12})",
        normalized,
    )
    if m:
        area = m.group(1)
        area = re.sub(r"(?:附近|旁边|这边|一带|跑单|送外卖|上班|工作)+$", "", area).strip()
        if len(area) >= 2:
            return area[:48]
    if expect_area and len(normalized) >= 2 and not any(kw in normalized for kw in ("？", "?", "怎么", "多少")):
        area = re.sub(r"^(?:我住在|我住|住在|住|我在|在)", "", normalized)
        area = re.sub(r"(?:附近|旁边|这边|一带|都可以)+$", "", area).strip()
        if len(area) >= 2:
            return area[:48]
    return None


def extract_job_type(text: str) -> str | None:
    cleaned = text.strip()
    if any(kw in cleaned for kw in ("先了解", "再看看", "不确定", "待定", "还没想好", "都行", "都可以", "全兼职")):
        return "undecided"
    if any(kw in cleaned for kw in ("全职", "专送", "长期干", "全天跑", "固定班")):
        return "fulltime"
    if any(kw in cleaned for kw in ("兼职", "众包", "周末跑", "下班跑", "晚上跑", "业余", "零工")):
        return "parttime"
    return None


def extract_has_ebike(text: str, expect_ebike: bool = False) -> bool | None:
    cleaned = text.strip()
    # Avoid treating policy questions about e-bike as an answer
    if any(q in cleaned for q in ("吗", "？", "?", "怎么租", "贵不贵", "多少钱")):
        return None
    neg_cues = ("没有车", "没车", "没有电动", "没电动", "没有电瓶", "没电瓶", "暂未购车", "未购车", "需要租车", "想租车", "打算租", "租一辆", "没有自己")
    pos_cues = ("自带", "有车", "有电动", "有电瓶", "自己有", "买了车", "已购车", "有两轮", "自备")
    if any(kw in cleaned for kw in neg_cues):
        return False
    if any(kw in cleaned for kw in pos_cues):
        return True
    if expect_ebike:
        if cleaned in ("没有", "无", "否", "租车", "没"):
            return False
        if cleaned in ("有", "是", "有的"):
            return True
    return None


def extract_start_text(text: str, expect_start: bool = False) -> str | None:
    cleaned = text.strip()
    m = re.search(
        r"(随时(?:可以|能)?(?:到岗|入职|上班)?|立[刻即](?:到岗|上班)?|马上(?:能来|到岗)?|"
        r"(?:今|明|后)天(?:就能|可以|能)?(?:来|到岗|上班)?|"
        r"(?:这|本|下)(?:周|星期)[一二三四五六日天末]?|"
        r"(?:[1-9一二两三四五六七十]+)\s*(?:天|周|星期|个月)(?:内|后|左右)?|"
        r"下个月[初中底]?|本月底|月初|月底)",
        cleaned,
    )
    if m:
        return m.group(1).strip()
    if expect_start and 2 <= len(cleaned) <= 24 and not any(q in cleaned for q in ("？", "?", "怎么", "多少")):
        return cleaned
    return None


def extract_experience(text: str, expect_exp: bool = False) -> str | None:
    cleaned = text.strip()
    if any(kw in cleaned for kw in ("无经验", "无配送经验", "没经验", "没有经验", "新手", "没干过", "没跑过", "第一次", "小白", "零经验")):
        return "无配送经验（新手）"
    m = re.search(
        r"((?:跑过|送过|干过|做过|有).{0,10}(?:外卖|快递|闪送|跑腿|同城|配送|骑手|众包|专送).{0,10}|"
        r"(?:半年|一年|两年|三年|[0-9一二两三四五六七八九十]+(?:个)?[月年]).{0,8}(?:外卖|快递|配送|骑手|跑单|经验))",
        cleaned,
    )
    if m:
        return m.group(1).strip()[:64]
    if expect_exp and 2 <= len(cleaned) <= 48 and not any(q in cleaned for q in ("？", "?", "怎么", "多少")):
        return cleaned
    return None


def looks_like_policy_question(text: str) -> bool:
    cleaned = text.strip()
    return any(
        cue in cleaned
        for cue in (
            "？",
            "?",
            "怎么",
            "多少",
            "吗",
            "政策",
            "规定",
            "规则",
            "报销",
            "补贴",
            "押金",
            "期权",
            "宿舍",
            "健康证",
            "保险",
            "换电",
            "排班",
        )
    )
