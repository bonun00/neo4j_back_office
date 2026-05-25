"""규칙기반(정규식) 공시원문 파서.

API 키 없이도 동작하는 기본 추출기. 회사/인물/기관/사건/금액/날짜/비율을
정규식과 키워드 사전으로 뽑아 정규화된 그래프 구조로 반환한다.
"""
import re
from typing import Dict, List

# 공시에서 자주 등장하는 사건(공시유형) 키워드 사전
EVENT_KEYWORDS = [
    "유상증자", "무상증자", "전환사채", "신주인수권부사채", "교환사채",
    "합병", "분할", "분할합병", "영업양수도", "주식교환",
    "자기주식취득", "자기주식처분", "자기주식소각",
    "단일판매ㆍ공급계약", "단일판매·공급계약", "공급계약", "판매계약",
    "최대주주변경", "최대주주 변경", "경영권 변경",
    "유형자산취득", "유형자산양수", "타법인주식취득", "타법인 주식 및 출자증권 취득",
    "현금배당", "주식배당", "배당", "감자", "증자",
    "횡령", "배임", "소송", "특허취득", "기술도입", "상장폐지", "관리종목지정",
    "실적공시", "잠정실적", "영업실적", "매출액", "영업이익", "당기순이익",
]

# 기관 키워드
ORG_KEYWORDS = [
    "금융위원회", "금융감독원", "한국거래소", "코스닥", "코스피", "유가증권시장",
    "공정거래위원회", "국세청", "외부감사인", "회계법인",
]

# 직책 키워드 (인물 추출용)
TITLE_KEYWORDS = ["대표이사", "대표", "사장", "회장", "부회장", "이사", "감사", "전무", "상무"]

# 회사명 마커: ㈜, (주), 주식회사
_COMPANY_PATTERNS = [
    re.compile(r"㈜\s*([가-힣A-Za-z0-9]+)"),
    re.compile(r"\(주\)\s*([가-힣A-Za-z0-9]+)"),
    re.compile(r"([가-힣A-Za-z0-9]+)\s*\(주\)"),
    re.compile(r"([가-힣A-Za-z0-9]+)\s*㈜"),
    re.compile(r"주식회사\s*([가-힣A-Za-z0-9]+)"),
]

_MONEY_PATTERN = re.compile(r"[\d,]+\s*(?:조|억|만|천)?\s*원")
_USD_PATTERN = re.compile(r"(?:USD|US\$|\$)?\s*[\d,]+\s*(?:백만)?\s*(?:달러|USD|\$)")
_DATE_PATTERNS = [
    re.compile(r"\d{4}[-./]\s?\d{1,2}[-./]\s?\d{1,2}"),
    re.compile(r"\d{4}\s*년\s*\d{1,2}\s*월\s*\d{1,2}\s*일"),
]
_PERCENT_PATTERN = re.compile(r"\d+(?:\.\d+)?\s*%")
_PERSON_PATTERN = re.compile(
    r"(?:" + "|".join(TITLE_KEYWORDS) + r")\s*([가-힣]{2,4})"
)


def _uniq(seq: List[str]) -> List[str]:
    seen, out = set(), []
    for s in seq:
        s = s.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def parse(text: str) -> Dict:
    """원문 텍스트 → {entities, relationships} 정규화 구조."""
    companies, events, orgs, money, dates, persons, ratios = [], [], [], [], [], [], []

    for pat in _COMPANY_PATTERNS:
        for m in pat.findall(text):
            companies.append(m)

    for kw in EVENT_KEYWORDS:
        if kw in text:
            events.append(kw.replace("·", "ㆍ"))

    for kw in ORG_KEYWORDS:
        if kw in text:
            orgs.append(kw)

    money = [m.strip() for m in _MONEY_PATTERN.findall(text)]
    for pat in _DATE_PATTERNS:
        dates += [d.strip() for d in pat.findall(text)]
    ratios = [r.strip() for r in _PERCENT_PATTERN.findall(text)]
    persons = _PERSON_PATTERN.findall(text)

    # 공시는 보통 '대상 회사'가 먼저 등장하므로 원문 등장 순서대로 정렬한다.
    companies = sorted(_uniq(companies), key=lambda c: text.find(c))
    events = _uniq(events)
    orgs = _uniq(orgs)
    money = _uniq(money)[:8]
    dates = _uniq(dates)[:6]
    ratios = _uniq(ratios)[:6]
    persons = _uniq(persons)

    entities: List[Dict] = []

    def add(name, etype, **props):
        entities.append({"name": name, "type": etype, "props": props})

    for c in companies:
        add(c, "회사")
    for p in persons:
        add(p, "인물")
    for o in orgs:
        add(o, "기관")
    for e in events:
        add(e, "사건")
    for m in money:
        add(m, "금액")
    for d in dates:
        add(d, "날짜")
    for r in ratios:
        add(r, "비율")

    relationships: List[Dict] = []
    main_company = companies[0] if companies else None
    main_event = events[0] if events else None

    if main_company and main_event:
        relationships.append({"source": main_company, "target": main_event, "name": "공시"})
    for p in persons:
        if main_company:
            relationships.append({"source": p, "target": main_company, "name": "소속"})
    anchor = main_event or main_company
    if anchor:
        for m in money:
            relationships.append({"source": anchor, "target": m, "name": "금액"})
        for r in ratios:
            relationships.append({"source": anchor, "target": r, "name": "비율"})
    if main_company:
        for o in orgs:
            relationships.append({"source": main_company, "target": o, "name": "관련기관"})

    return {"entities": entities, "relationships": relationships}
