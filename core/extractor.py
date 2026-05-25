"""하이브리드 추출 오케스트레이터.

규칙기반 파서와 Gemini AI 추출을 합쳐(merge) 중복을 제거한 그래프 구조를 만든다.
mode: 'parse' | 'ai' | 'hybrid'
"""
import hashlib
from datetime import datetime
from typing import Dict, List, Optional

from . import parser, ai_extractor


def doc_id(text: str) -> str:
    return "DOC-" + hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:12]


def _merge(*results: Dict) -> Dict:
    ent_map: Dict[str, Dict] = {}
    for res in results:
        for e in res.get("entities", []):
            key = e["name"]
            if key not in ent_map:
                ent_map[key] = {"name": e["name"], "type": e["type"], "props": dict(e.get("props") or {})}
            else:
                ent_map[key]["props"].update(e.get("props") or {})

    rel_seen = set()
    rels: List[Dict] = []
    names = set(ent_map.keys())
    for res in results:
        for r in res.get("relationships", []):
            # 양끝이 엔티티로 존재할 때만 유지
            if r["source"] not in names or r["target"] not in names:
                continue
            sig = (r["source"], r["target"], r.get("name", ""))
            if sig in rel_seen:
                continue
            rel_seen.add(sig)
            rels.append(r)
    return {"entities": list(ent_map.values()), "relationships": rels}


def extract(text: str, mode: str = "hybrid", api_key: Optional[str] = None,
            model: Optional[str] = None) -> Dict:
    """추출 실행. AI 실패 시 자동으로 파싱 결과로 폴백한다.

    반환: {entities, relationships, used_mode, warning}
    """
    used = mode
    warning = ""
    parse_res = parser.parse(text)

    if mode == "parse":
        merged = parse_res
    else:
        try:
            ai_res = ai_extractor.extract(text, api_key=api_key, model=model)
            if mode == "ai":
                merged = ai_res
            else:  # hybrid
                merged = _merge(parse_res, ai_res)
        except Exception as exc:  # API 키 없음/네트워크/JSON 오류 → 파싱 폴백
            merged = parse_res
            used = "parse"
            warning = f"AI 분석 실패 → 규칙기반 파싱으로 대체했습니다: {exc}"

    merged["used_mode"] = used
    merged["warning"] = warning
    return merged


def build_doc_meta(text: str, title: str = "", source: str = "") -> Dict:
    res = parser.parse(text)
    companies = [e["name"] for e in res["entities"] if e["type"] == "회사"]
    events = [e["name"] for e in res["entities"] if e["type"] == "사건"]
    dates = [e["name"] for e in res["entities"] if e["type"] == "날짜"]
    return {
        "id": doc_id(text),
        "title": title or (f"[{companies[0]}] {events[0]}" if companies and events
                           else (companies[0] if companies else "제목없음 공시")),
        "company": companies[0] if companies else "",
        "doc_type": events[0] if events else "",
        "date": dates[0] if dates else "",
        "source": source,
        "raw": text,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
