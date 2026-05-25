"""
정규식 규칙 기반 주주정보 동적 추출 엔진.
사용자 정의 규칙(Dict[str, List[str]])으로 {주주명, 관계, 보통주식수, 비율}을 추출한다.

추출 전략: DART정밀 → 테이블 → 키워드앵커 → 섹션 → 전역zip 순으로 시도.
"""
import re
from typing import Dict, List

FIELDS = ["주주명", "관계", "보통주식수", "비율"]

# DART 최대주주등소유주식변동신고서 관계 유형 (정밀 파서용)
_VALID_RELATIONS = [
    "본인", "기타", "계열사", "재단",
    "발행회사 임원", "계열사임원", "발행회사임원",
]

# 관계 유형 키워드 (키워드 앵커 모드에서 사용)
_REL_KEYWORDS = [
    "최대주주", "특수관계인", "자회사", "계열사", "임원", "기관투자자", "일반투자자",
    "본인", "재단", "발행회사 임원", "계열사임원", "발행회사임원",
]

# 기본 규칙: 필드별 정규식 패턴 목록 (우선순위 순, 첫 번째 캡처 그룹을 값으로 사용)
DEFAULT_RULES: Dict[str, List[str]] = {
    "주주명": [
        r"성\s*명\s*[：:]\s*([가-힣A-Za-z0-9㈜\(\)（）]{2,25})",
        r"보고자\s*(?:성명)?\s*[：:]\s*([가-힣A-Za-z0-9㈜\(\)（）]{2,25})",
        r"주주\s*명\s*[：:]\s*([^\n,]{2,25})",
        r"최대주주인\s*([가-힣A-Za-z0-9㈜\(\)（）]{2,15})(?:\s*외)?",
    ],
    "관계": [
        r"(?:발행회사와의|본인과의)\s*관계\s*[：:]\s*([^\n]{2,25}?)(?:\n|$)",
        r"관\s*계\s*[：:]\s*([^\n]{2,20}?)(?:\n|$)",
        r"(최대주주(?:의\s*\S+)?|특수관계인|자회사|계열사|임원|기관투자자|일반투자자"
        r"|본인|재단|발행회사\s*임원|계열사임원|발행회사임원)",
    ],
    "보통주식수": [
        r"보통주\s*(?:식수|주식수)?\s*[：:]?\s*([\d,]{3,})",
        r"보유\s*주식수\s*[：:]?\s*([\d,]{3,})",
        r"주식\s*수\s*[：:]?\s*([\d,]{3,})",
        r"([\d,]{5,})\s*주",
    ],
    "비율": [
        r"(?:지분|보유|소유)\s*비율\s*[：:]?\s*(\d+(?:\.\d+)?)\s*%?",
        r"지분율(?:은|이)?\s*(\d+(?:\.\d+)?)\s*%",
        r"비율\s*[：:]?\s*(\d+(?:\.\d+)?)",
        r"(?<!\d)(\d+\.\d{1,4})\s*%",
    ],
}

# ── 삼성전자 주식소유변동신고서 샘플 ───────────────────────────────────
SAMSUNG_SAMPLE = """\
■ 주식소유변동신고서

【발행회사에 관한 사항】
  발행회사명   : 삼성전자 주식회사
  종목코드     : 005930
  상장시장     : 유가증권시장 (KOSPI)

【보고 사유】
  최대주주 및 특수관계인 지분 변동
  (삼성물산㈜ 자사주 소각에 따른 지분율 자동 조정)

【보고자 및 특수관계인 보유 현황】

  성명(법인명)            발행회사와의 관계      보통주(주)        비율(%)
  ─────────────────────────────────────────────────────────────────────
  이재용                  최대주주               5,043,157          0.84
  삼성물산㈜              최대주주              74,055,473         12.34
  홍라희                  특수관계인             3,048,362          0.51
  이부진                  특수관계인             1,626,640          0.27
  이서현                  특수관계인             1,327,720          0.22
  삼성생명보험㈜          특수관계인            26,220,429          4.37
  삼성화재해상보험㈜      특수관계인             3,982,581          0.66
  국민연금공단            기관투자자            54,822,000          9.13
  ─────────────────────────────────────────────────────────────────────
  합    계                                     170,126,362         28.34

【변동 내역】
  변동 전 합계 보유비율 : 28.01%
  변동 후 합계 보유비율 : 28.34%
  변동 사유              : 삼성물산㈜ 자사주 소각에 따른 지분율 자동 변동
  변동일                 : 2024년 03월 15일

【신고 일자】 2024년 03월 18일
【제출인】    이재용
"""


# ── DART 정밀 파서 ────────────────────────────────────────────────────

def _clean_cell_text(t: str) -> str:
    """PDF 추출 셀의 따옴표/공백 제거."""
    return t.strip().strip('"').strip("'").strip()


def _extract_dart_report(text: str) -> List[Dict]:
    """
    DART 최대주주등소유주식변동신고서 전용 파서.
    pdfplumber 가 콤마/탭으로 구분한 CSV-like 텍스트에서
    관계 키워드를 앵커로 삼아 주주명/주식수/비율을 추출한다.
    """
    # 섹션 탐지: "5. 최대주주등 주식소유현황" 또는 유사 패턴
    sec_m = re.search(
        r"(?:5\s*[.\-]\s*)?최대주주등\s*주식\s*소유\s*현황",
        text,
        re.IGNORECASE,
    )
    if not sec_m:
        return []

    sec_start = sec_m.start()
    tail = text[sec_start + len(sec_m.group()):]
    next_sec = re.search(r"\n\s*(?:\d+\s*[.\-]|\【)", tail)
    section_text = tail[: next_sec.start()] if next_sec else tail

    # Samsung 계열사 PDF 이름 깨짐 수정
    for broken, fixed in [
        ("삼성생\n명", "삼성생명"), ("삼성생 명", "삼성생명"),
        ("삼성물\n산", "삼성물산"), ("삼성물 산", "삼성물산"),
        ("삼성화\n재", "삼성화재"), ("삼성화 재", "삼성화재"),
    ]:
        section_text = section_text.replace(broken, fixed)

    rows: List[Dict] = []
    seen: set = set()

    for line in section_text.splitlines():
        tokens = [_clean_cell_text(t) for t in re.split(r"[,\t]", line)]
        tokens = [t for t in tokens if t]

        for i, token in enumerate(tokens):
            if token not in _VALID_RELATIONS:
                continue
            if i == 0:
                continue

            name = tokens[i - 1]
            if not name or len(name) > 25 or name in seen:
                continue
            if re.fullmatch(r"[\d,.\s%]+", name):
                continue

            shares = ""
            ratio = ""
            for t in tokens[i + 1: i + 6]:
                clean = t.replace(",", "").replace("%", "").strip()
                if not shares and re.fullmatch(r"\d{4,}", clean):
                    shares = clean
                elif not ratio:
                    if re.fullmatch(r"\d{1,3}\.\d+", clean):
                        ratio = clean
                    elif re.fullmatch(r"\d{3,4}", clean):
                        # 소수점 없는 비율 처리: "1234" → "12.34"
                        ratio = clean[:-2] + "." + clean[-2:]

            seen.add(name)
            rows.append({
                "주주명": name,
                "관계": token,
                "보통주식수": shares,
                "비율": ratio,
            })

    return rows


# ── 내부 유틸 ──────────────────────────────────────────────────────────

def _first_match(text: str, patterns: List[str]) -> str:
    for pat in patterns:
        try:
            m = re.search(pat, text, re.MULTILINE)
            if m:
                return m.group(1).strip()
        except re.error:
            continue
    return ""


def _all_matches(text: str, patterns: List[str]) -> List[str]:
    results, seen = [], set()
    for pat in patterns:
        try:
            for m in re.finditer(pat, text, re.MULTILINE):
                val = m.group(1).strip()
                if val and val not in seen:
                    seen.add(val)
                    results.append(val)
        except re.error:
            continue
    return results


def _clean_ratio(val: str) -> float:
    try:
        return float(re.sub(r"[%\s]", "", str(val)))
    except (ValueError, AttributeError):
        return 0.0


# ── 모드 1: 테이블 파싱 ────────────────────────────────────────────────

def _extract_table(text: str, rules: Dict[str, List[str]]) -> List[Dict]:
    """
    성명/관계 컬럼 헤더를 탐지하고 이후 데이터 행을 2+ 공백 기준으로 분리.
    """
    lines = text.splitlines()
    header_idx = None

    for i, line in enumerate(lines):
        clean = re.sub(r"[│┤├┼─┐┘┌└╋|]", " ", line)
        # 섹션 마커(【...】) 행은 헤더 후보에서 제외
        if re.search(r"[【】]", clean):
            continue
        if re.search(r"성\s*명|주주명", clean) and re.search(r"관\s*계", clean):
            header_idx = i
            break

    if header_idx is None:
        return []

    rows = []
    for line in lines[header_idx + 1:]:
        # 새 섹션 마커 만나면 테이블 종료
        if re.search(r"[【】]", line):
            break
        # 순수 구분선 스킵
        if re.match(r"^[\s─\-=│┤├┼┐┘┌└╋|]+$", line):
            continue
        cleaned = re.sub(r"[│┤├┼─┐┘┌└╋|]", " ", line).strip()
        if not cleaned:
            continue
        # 합계·소계 행 스킵
        if re.search(r"합\s*계|소\s*계", cleaned):
            continue

        cols = [c.strip() for c in re.split(r"\s{2,}", cleaned) if c.strip()]
        if len(cols) < 2:
            continue

        row = _cols_to_row(cols)
        if row["주주명"]:
            rows.append(row)

    return rows


def _cols_to_row(cols: List[str]) -> Dict:
    row: Dict = {f: "" for f in FIELDS}
    row["주주명"] = cols[0]
    if len(cols) > 1:
        row["관계"] = cols[1]
    for col in cols[2:]:
        col_n = col.replace(",", "").replace("%", "").strip()
        if not row["보통주식수"] and re.fullmatch(r"\d{4,}", col_n):
            row["보통주식수"] = col_n          # 쉼표 제거한 숫자 문자열
        elif not row["비율"] and re.fullmatch(r"\d{1,3}(?:\.\d+)?", col_n):
            row["비율"] = col_n
    return row


# ── 모드 1.5: 관계 키워드 앵커 파싱 ──────────────────────────────────
# PDF 추출 텍스트처럼 열 정렬이 깨진 경우, 알려진 관계 키워드를 기준점으로 삼아
# 앞의 이름과 뒤의 숫자를 수집한다.

def _extract_by_rel_keyword(text: str) -> List[Dict]:
    rows: List[Dict] = []
    seen: set = set()

    # 1) "[이름] [관계키워드] [주식수?] [비율?]" 형태 (정방향 탐색)
    for kw in _REL_KEYWORDS:
        pat = re.compile(
            r"([가-힣A-Za-z0-9㈜\(\)（）]{2,20})"   # 주주명
            r"[ \t]+"
            + re.escape(kw) +
            r"(?:[ \t]+([\d,]{4,}))?"                # 보통주식수 (선택)
            r"(?:[ \t]+(\d{1,3}(?:\.\d{1,4})))?",   # 비율 (선택)
            re.MULTILINE,
        )
        for m in pat.finditer(text):
            name = m.group(1).strip()
            if not name or name in seen or name in _REL_KEYWORDS:
                continue
            if len(name) > 25:
                continue
            seen.add(name)
            rows.append({
                "주주명": name,
                "관계": kw,
                "보통주식수": m.group(2) or "",
                "비율": m.group(3) or "",
            })

    # 2) "최대주주인 [이름]" 인라인 서술형 → 비율은 근처 % 값
    for m in re.finditer(r"최대주주인\s*([가-힣A-Za-z0-9㈜\(\)（）]{2,15})", text):
        name = m.group(1).strip()
        if name in seen:
            continue
        seen.add(name)
        # 같은 문장(±150자) 안의 % 값 탐색
        window = text[max(0, m.start() - 20): m.end() + 150]
        ratio_m = re.search(r"(\d+(?:\.\d+)?)\s*%", window)
        rows.append({
            "주주명": name,
            "관계": "최대주주",
            "보통주식수": "",
            "비율": ratio_m.group(1) if ratio_m else "",
        })

    return rows


# ── 모드 2: 섹션 파싱 ─────────────────────────────────────────────────

def _extract_sections(text: str, rules: Dict[str, List[str]]) -> List[Dict]:
    """
    주주명 패턴 매치를 앵커로 삼아 블록을 나누고 각 블록에서 필드 추출.
    """
    name_pats = rules.get("주주명", DEFAULT_RULES["주주명"])
    positions: List[tuple] = []
    for pat in name_pats:
        try:
            for m in re.finditer(pat, text, re.MULTILINE):
                positions.append((m.start(), m.group(1).strip()))
        except re.error:
            continue

    if not positions:
        return []

    positions.sort(key=lambda x: x[0])
    # 5자 이내 위치 중복 제거
    deduped = [positions[0]]
    for pos, name in positions[1:]:
        if abs(pos - deduped[-1][0]) > 5:
            deduped.append((pos, name))

    rows = []
    for i, (pos, name) in enumerate(deduped):
        end = deduped[i + 1][0] if i + 1 < len(deduped) else len(text)
        block = text[pos:end]
        row: Dict = {"주주명": name}
        for field in ["관계", "보통주식수", "비율"]:
            row[field] = _first_match(block, rules.get(field, DEFAULT_RULES[field]))
        rows.append(row)

    return rows


# ── 모드 3: 전역 zip ──────────────────────────────────────────────────

def _extract_global(text: str, rules: Dict[str, List[str]]) -> List[Dict]:
    """필드별 전체 매치를 수집 후 인덱스 기준으로 zip."""
    extracted = {
        f: _all_matches(text, rules.get(f, DEFAULT_RULES.get(f, [])))
        for f in FIELDS
    }
    max_len = max((len(v) for v in extracted.values()), default=0)
    rows = []
    for i in range(max_len):
        row = {f: (extracted[f][i] if i < len(extracted[f]) else "") for f in FIELDS}
        if row["주주명"] or row["보통주식수"]:
            rows.append(row)
    return rows


# ── 정규화 ────────────────────────────────────────────────────────────

def _normalize(rows: List[Dict]) -> List[Dict]:
    out = []
    for row in rows:
        r = dict(row)
        r["비율"] = _clean_ratio(r.get("비율", ""))
        shares_raw = re.sub(r"[^\d]", "", str(r.get("보통주식수", "")))
        r["보통주식수"] = int(shares_raw) if shares_raw else 0
        # 주주명이 비어있거나 너무 길거나 섹션 마커 포함이면 노이즈
        name = str(r.get("주주명", ""))
        if not name or len(name) > 30 or re.search(r"[【】（）\[\]：]", name):
            continue
        # 관계 필드가 너무 길면 노이즈 (관계 유형은 보통 10자 이내)
        if len(str(r.get("관계", ""))) > 20:
            continue
        out.append(r)
    return out


# ── 공개 API ──────────────────────────────────────────────────────────

def extract_ownership(
    text: str,
    rules: Dict[str, List[str]] = None,
) -> tuple:
    """
    텍스트에서 주주정보를 추출한다.
    반환: (rows, used_mode)
      - rows: List[{주주명:str, 관계:str, 보통주식수:int, 비율:float}]
      - used_mode: str  ("테이블" | "키워드앵커" | "섹션" | "전역zip" | "없음")
    전략: 테이블 → 키워드앵커 → 섹션 → 전역zip 순으로 시도.
    """
    if rules is None:
        rules = DEFAULT_RULES

    rows = _extract_dart_report(text)
    if rows:
        return _normalize(rows), "정밀_표구조_분석"

    rows = _extract_table(text, rules)
    if rows:
        return _normalize(rows), "테이블"

    rows = _extract_by_rel_keyword(text)
    if rows:
        return _normalize(rows), "키워드앵커"

    rows = _extract_sections(text, rules)
    if rows:
        return _normalize(rows), "섹션"

    rows = _extract_global(text, rules)
    if rows:
        return _normalize(rows), "전역zip"

    return [], "없음"
