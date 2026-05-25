"""Gemini 기반 공시원문 → 그래프 추출 + 그래프RAG 답변 생성.

google-genai (신규 SDK) 사용. API 키가 없거나 호출에 실패하면 호출 측에서
규칙기반 파서로 폴백하도록 예외를 그대로 던진다.
"""
import json
from typing import Dict, List, Optional

from . import config

_EXTRACT_PROMPT = """당신은 한국 기업 공시(전자공시) 분석 전문가입니다.
아래 공시원문을 읽고 지식그래프로 만들기 위한 엔티티와 관계를 추출하세요.

[엔티티 type 은 다음 중 하나]
- 회사 : 기업/법인명
- 인물 : 대표이사, 임원 등 사람
- 기관 : 금융위·거래소·감독원·회계법인 등
- 사건 : 유상증자/합병/공급계약/배당 등 공시 사유·이벤트
- 금액 : 계약금액, 증자금액 등 (단위 포함)
- 날짜 : 계약일/공시일/결정일 등
- 비율 : 지분율/증감율 등 (% 포함)

[관계 name 예시] 공시, 소속, 대표, 계약상대방, 자회사, 최대주주, 금액, 날짜, 비율, 관련기관

반드시 아래 JSON 스키마로만 응답하세요 (설명 금지):
{
  "entities": [{"name": "삼성전자", "type": "회사", "props": {}}],
  "relationships": [{"source": "삼성전자", "target": "유상증자", "name": "공시"}]
}
- source/target 은 entities 의 name 과 정확히 일치해야 합니다.
- 원문에 명시된 사실만 추출하고 추측하지 마세요.

[공시원문]
"""

_ANSWER_PROMPT = """당신은 공시 지식그래프 기반 질의응답 도우미입니다.
아래 '그래프 컨텍스트'(Neo4j에서 추출한 노드/관계)만 근거로 사용자 질문에 답하세요.
컨텍스트에 없는 내용은 모른다고 답하세요. 한국어로 간결히 답하세요.

[그래프 컨텍스트]
{context}

[질문]
{question}
"""


def is_available() -> bool:
    return bool(config.GEMINI_API_KEY)


def _client(api_key: Optional[str] = None):
    from google import genai

    return genai.Client(api_key=api_key or config.GEMINI_API_KEY)


def extract(text: str, api_key: Optional[str] = None, model: Optional[str] = None) -> Dict:
    """공시원문 → {entities, relationships}. 실패 시 예외 발생."""
    from google.genai import types

    client = _client(api_key)
    resp = client.models.generate_content(
        model=model or config.GEMINI_MODEL,
        contents=_EXTRACT_PROMPT + text,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.1,
        ),
    )
    data = json.loads(resp.text)
    entities: List[Dict] = []
    for e in data.get("entities", []):
        if e.get("name") and e.get("type"):
            entities.append({
                "name": str(e["name"]).strip(),
                "type": str(e["type"]).strip(),
                "props": e.get("props") or {},
            })
    rels: List[Dict] = []
    for r in data.get("relationships", []):
        if r.get("source") and r.get("target"):
            rels.append({
                "source": str(r["source"]).strip(),
                "target": str(r["target"]).strip(),
                "name": str(r.get("name", "관련")).strip(),
            })
    return {"entities": entities, "relationships": rels}


def answer(question: str, context: str, api_key: Optional[str] = None,
           model: Optional[str] = None) -> str:
    """그래프 컨텍스트 기반 질의응답."""
    client = _client(api_key)
    resp = client.models.generate_content(
        model=model or config.GEMINI_MODEL,
        contents=_ANSWER_PROMPT.format(context=context, question=question),
    )
    return resp.text
