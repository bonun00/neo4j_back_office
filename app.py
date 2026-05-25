"""공시원문 → Neo4j 그래프 RAG 백오피스 (Streamlit).

실행:  streamlit run app.py
"""
import io
import json
from typing import Dict, List

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from core import config, extractor, ai_extractor
from core.graph_db import GraphDB

st.set_page_config(page_title="공시 그래프 RAG 백오피스", page_icon="🕸️", layout="wide")


# ---------------- 연결 관리 ----------------
def _read_uploaded_file(up) -> str:
    """txt / xlsx / xls 업로드 파일에서 텍스트를 추출해 반환."""
    if up is None:
        return ""
    raw = up.read()
    if up.name.lower().endswith((".xlsx", ".xls")):
        return _excel_bytes_to_text(raw)
    return raw.decode("utf-8", errors="ignore")


def _excel_bytes_to_text(raw: bytes) -> str:
    """엑셀 바이트 → 시트별 텍스트 문자열."""
    dfs = pd.read_excel(io.BytesIO(raw), sheet_name=None, dtype=str)
    parts = []
    for sheet, df in dfs.items():
        parts.append(f"[시트: {sheet}]\n{df.fillna('').to_string(index=False)}")
    return "\n\n".join(parts)


def _fetch_dart_majorstock(
    api_key: str, corp_code: str, bsns_year: str, reprt_code: str = "11011"
) -> "tuple[list, str, str]":
    """DART 최대주주 주식소유 현황 API 호출.
    반환: (rows, corp_name, error_message)
    """
    import requests

    try:
        resp = requests.get(
            "https://opendart.fss.or.kr/api/majorstock.json",
            params={
                "crtfc_key": api_key,
                "corp_code": corp_code.strip(),
                "bsns_year": bsns_year.strip(),
                "reprt_code": reprt_code,
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        return [], "", str(exc)

    if data.get("status") != "000":
        msg = data.get("message", "알 수 없는 오류")
        return [], "", f"[{data.get('status')}] {msg}"

    corp_name = ""
    rows = []
    for item in data.get("list", []):
        if not corp_name:
            corp_name = str(item.get("corp_name", "")).strip()

        shares_raw = item.get("trmend_stock_co") or item.get("bforn_stock_co") or "0"
        ratio_raw  = item.get("trmend_rate") or item.get("bforn_rate") or "0"

        shares = int(re.sub(r"[^\d]", "", str(shares_raw)) or "0")
        try:
            ratio = float(re.sub(r"[^\d.]", "", str(ratio_raw)) or "0")
        except ValueError:
            ratio = 0.0

        rel = str(item.get("relate", "기타")).strip() or "기타"
        if rel not in _REL_TYPES:
            rel = "기타"

        name = str(item.get("nm", "")).strip()
        if not name:
            continue
        rows.append({"주주명": name, "관계": rel, "보통주식수": shares, "비율": ratio})

    return rows, corp_name, ""


def get_db() -> GraphDB | None:
    return st.session_state.get("db")


def connect(uri, user, pw):
    try:
        db = GraphDB(uri, user, pw)
        db.verify()
        db.ensure_constraints()
        st.session_state["db"] = db
        st.session_state["db_ok"] = True
        st.session_state["db_err"] = ""
    except Exception as exc:
        st.session_state["db"] = None
        st.session_state["db_ok"] = False
        st.session_state["db_err"] = str(exc)


# ---------------- 사이드바 ----------------
with st.sidebar:
    st.header("⚙️ 설정")

    with st.expander("Neo4j 연결", expanded=not st.session_state.get("db_ok")):
        uri = st.text_input("Bolt URI", config.NEO4J_URI)
        user = st.text_input("사용자", config.NEO4J_USER)
        pw = st.text_input("비밀번호", config.NEO4J_PASSWORD, type="password")
        if st.button("연결 / 재연결", use_container_width=True):
            connect(uri, user, pw)

    if st.session_state.get("db_ok"):
        st.success("Neo4j 연결됨")
    else:
        st.error("Neo4j 미연결")
        if st.session_state.get("db_err"):
            st.caption(st.session_state["db_err"])

    st.divider()
    st.subheader("Gemini API")
    gkey = st.text_input("API Key", value=config.GEMINI_API_KEY, type="password",
                         help="비우면 규칙기반 파싱만 사용합니다.")
    gmodel = st.text_input("모델", value=config.GEMINI_MODEL)
    st.session_state["gemini_key"] = gkey
    st.session_state["gemini_model"] = gmodel
    st.caption("✅ AI 사용 가능" if gkey else "⚠️ 키 없음 → 파싱만")

    st.divider()
    st.subheader("DART Open API")
    dart_key_input = st.text_input(
        "API Key", value=config.DART_API_KEY, type="password",
        help="opendart.fss.or.kr 에서 발급받은 인증키",
    )
    st.session_state["dart_api_key"] = dart_key_input
    st.caption("✅ DART 사용 가능" if dart_key_input else "⚠️ 키 없음")

    st.divider()
    page = st.radio("메뉴", ["📥 업로드 & 분석", "🔍 검수 대시보드",
                            "🕸️ 그래프 시각화", "🔎 그래프 RAG 검색", "🗂️ DB 관리"])


def need_db() -> bool:
    if not get_db():
        st.warning("좌측 사이드바에서 Neo4j 에 먼저 연결하세요.")
        return False
    return True


# ---------------- 1. 업로드 & 분석 ----------------
def page_upload():
    st.title("📥 공시원문 업로드 & 분석")
    st.caption("원문을 붙여넣거나 파일을 올린 뒤, 추출 방식을 골라 그래프로 변환합니다.")

    c1, c2 = st.columns([3, 1])
    with c2:
        gkey = st.session_state.get("gemini_key", "")
        opts = ["하이브리드(파싱+AI)", "AI 분석만", "규칙기반 파싱만"]
        if not gkey:
            opts = ["규칙기반 파싱만"]
        mode_label = st.selectbox("추출 방식", opts)
        mode = {"하이브리드(파싱+AI)": "hybrid", "AI 분석만": "ai",
                "규칙기반 파싱만": "parse"}[mode_label]
        title = st.text_input("제목(선택)")
        source = st.text_input("출처(선택)", placeholder="예: DART 20260525")
        up = st.file_uploader("파일 (.txt / .xlsx / .xls)", type=["txt", "xlsx", "xls"])

    with c1:
        default_text = ""
        if up is not None:
            default_text = _read_uploaded_file(up)
        text = st.text_area("공시원문", value=default_text, height=320,
                            placeholder="여기에 공시 원문을 붙여넣으세요...")

    if st.button("🔍 분석하기", type="primary", disabled=not text.strip()):
        with st.spinner("추출 중..."):
            res = extractor.extract(
                text, mode=mode,
                api_key=st.session_state.get("gemini_key") or None,
                model=st.session_state.get("gemini_model") or None,
            )
            res["_text"] = text
            res["_meta"] = extractor.build_doc_meta(text, title, source)
            st.session_state["analysis"] = res

    res = st.session_state.get("analysis")
    if not res:
        return

    if res.get("warning"):
        st.warning(res["warning"])
    st.success(f"추출 완료 · 방식: **{res['used_mode']}** · "
               f"엔티티 {len(res['entities'])}개 · 관계 {len(res['relationships'])}개")

    meta = res["_meta"]
    mc1, mc2, mc3, mc4 = st.columns(4)
    mc1.metric("문서 ID", meta["id"])
    mc2.metric("회사", meta["company"] or "-")
    mc3.metric("공시유형", meta["doc_type"] or "-")
    mc4.metric("일자", meta["date"] or "-")

    t1, t2, t3 = st.tabs(["엔티티", "관계", "미리보기 그래프"])
    with t1:
        if res["entities"]:
            st.dataframe(pd.DataFrame([{"이름": e["name"], "유형": e["type"]}
                                       for e in res["entities"]],),
                         use_container_width=True, hide_index=True)
        else:
            st.info("추출된 엔티티가 없습니다.")
    with t2:
        if res["relationships"]:
            st.dataframe(pd.DataFrame([{"출발": r["source"], "관계": r["name"],
                                        "도착": r["target"]} for r in res["relationships"]]),
                         use_container_width=True, hide_index=True)
        else:
            st.info("추출된 관계가 없습니다.")
    with t3:
        _render_preview(res)

    st.divider()
    if need_db():
        if st.button("💾 Neo4j 에 적재", type="primary"):
            with st.spinner("적재 중..."):
                out = get_db().ingest(res["_meta"], res["entities"], res["relationships"])
            st.success(f"적재 완료 · 문서 {out['doc_id']} · "
                       f"엔티티 {out['entities']} · 관계 {out['relationships']}")


def _render_preview(res):
    """적재 전 추출 결과를 임시 그래프로 미리보기."""
    try:
        from core import viz
        node_rows = [{"id": f"doc::{res['_meta']['id']}", "labels": ["Disclosure"],
                      "props": res["_meta"]}]
        for e in res["entities"]:
            node_rows.append({"id": f"e::{e['name']}", "labels": ["Entity"],
                              "props": {"name": e["name"], "type": e["type"]}})
        edge_rows = [{"src": f"doc::{res['_meta']['id']}", "tgt": f"e::{e['name']}",
                      "mt": "MENTIONS", "rname": None} for e in res["entities"]]
        for r in res["relationships"]:
            edge_rows.append({"src": f"e::{r['source']}", "tgt": f"e::{r['target']}",
                              "mt": "REL", "rname": r["name"]})
        html = viz.build_html({"node_rows": node_rows, "edge_rows": edge_rows}, height="520px")
        components.html(html, height=540, scrolling=False)
    except Exception as exc:
        st.info(f"그래프 미리보기를 표시할 수 없습니다: {exc}")


# ---------------- 2. 검수 대시보드 ----------------
_REL_TYPES = [
    "최대주주", "특수관계인", "자회사", "계열사", "임원", "기관투자자",
    "본인", "재단", "발행회사 임원", "계열사임원", "발행회사임원", "기타",
]
_REL_COLORS = {
    "최대주주": "#FF6B6B", "특수관계인": "#FFD93D", "자회사": "#6BCB77",
    "계열사": "#4ECDC4", "임원": "#C77DFF", "기관투자자": "#FF9F43",
    "본인": "#FF4757", "재단": "#2ED573", "발행회사 임원": "#A29BFE",
    "계열사임원": "#74B9FF", "발행회사임원": "#FD79A8", "기타": "#B2BEC3",
}
_EMPTY_ROW = {"주주명": "", "관계": "최대주주", "보통주식수": 0, "비율": 0.0}


def _render_review_graph(df: pd.DataFrame, company: str = "공시회사"):
    try:
        from streamlit_agraph import agraph, Node, Edge, Config
    except ImportError:
        st.warning("`pip install streamlit-agraph` 후 재시작 하세요.")
        return

    nodes, edges, seen = [], [], set()

    center = company.strip() or "공시회사"
    nodes.append(Node(id=center, label=center, size=35,
                      color="#4C8BF5", font={"size": 15, "bold": True}))
    seen.add(center)

    for _, row in df.iterrows():
        name = str(row.get("주주명", "")).strip()
        ratio = float(row.get("비율", 0) or 0)
        rel = str(row.get("관계", "기타")).strip() or "기타"
        if not name:
            continue
        if name not in seen:
            label = f"{name}\n{ratio:.2f}%" if ratio else name
            nodes.append(Node(
                id=name, label=label,
                size=max(18, min(45, 18 + ratio / 2.5)),
                color=_REL_COLORS.get(rel, "#B2BEC3"),
                font={"size": 12},
            ))
            seen.add(name)
        edges.append(Edge(source=name, target=center, label=rel))

    if len(nodes) <= 1:
        st.info("가운데 표에 주주명을 입력하면 그래프가 실시간으로 표시됩니다.")
        return

    cfg = Config(
        width="100%", height=500,
        directed=True, physics=True, hierarchical=False,
        nodeHighlightBehavior=True, highlightColor="#F7A7A6",
        node={"labelProperty": "label"},
        link={"labelProperty": "label", "renderLabel": True},
    )
    agraph(nodes=nodes, edges=edges, config=cfg)


import re


def page_review():
    st.title("🔍 공시 검수 대시보드")
    st.caption("DART API 조회 → 결과 수정 → 그래프 실시간 검증 → Neo4j 적재")

    if "review_df" not in st.session_state:
        st.session_state["review_df"] = pd.DataFrame([_EMPTY_ROW])
    if "rv_parse_version" not in st.session_state:
        st.session_state["rv_parse_version"] = 0

    _REPRT_LABELS = {
        "11011": "사업보고서",
        "11012": "반기보고서",
        "11013": "1분기보고서",
        "11014": "3분기보고서",
    }

    col_left, col_mid, col_right = st.columns(3)

    # ── 왼쪽: DART API 조회 폼 ───────────────────────────────────────
    with col_left:
        st.subheader("🏢 DART 조회")

        dart_key = st.session_state.get("dart_api_key", "")
        if not dart_key:
            st.warning("사이드바에서 DART API 키를 먼저 입력하세요.")

        corp_code = st.text_input(
            "회사 고유번호 (8자리)",
            value=st.session_state.get("rv_corp_code", ""),
            placeholder="예: 00126380",
            max_chars=8,
        )
        col_y, col_r = st.columns(2)
        with col_y:
            bsns_year = st.text_input(
                "사업연도",
                value=st.session_state.get("rv_bsns_year", "2023"),
                max_chars=4,
            )
        with col_r:
            reprt_code = st.selectbox(
                "보고서 종류",
                options=list(_REPRT_LABELS.keys()),
                format_func=lambda x: _REPRT_LABELS[x],
            )

        can_search = bool(dart_key and corp_code.strip() and bsns_year.strip())
        if st.button("🔍 조회", type="primary", use_container_width=True,
                     disabled=not can_search):
            st.session_state["rv_corp_code"] = corp_code.strip()
            st.session_state["rv_bsns_year"] = bsns_year.strip()

            with st.spinner("DART API 조회 중..."):
                rows, corp_name, err = _fetch_dart_majorstock(
                    dart_key, corp_code, bsns_year, reprt_code
                )

            if err:
                st.session_state["rv_parse_status"] = {
                    "rows": 0, "mode": "DART API", "err": err
                }
            elif rows:
                st.session_state["rv_parse_version"] += 1
                st.session_state["review_df"] = pd.DataFrame(rows)
                st.session_state["rv_parse_status"] = {
                    "rows": len(rows), "mode": "DART API"
                }
                if corp_name:
                    st.session_state["rv_company"] = corp_name
            else:
                st.session_state["rv_parse_status"] = {
                    "rows": 0, "mode": "DART API"
                }
            st.rerun()

        # 상태 메시지
        if status := st.session_state.get("rv_parse_status"):
            if status.get("err"):
                st.error(f"❌ 조회 실패 — {status['err']}")
            elif status["rows"] > 0:
                st.success(f"✅ 조회 완료 · {status['rows']}건")
            else:
                st.warning("⚠️ 결과 없음 — 고유번호·사업연도를 확인하세요.")

        st.divider()

        with st.expander("💡 회사 고유번호 찾는 방법", expanded=False):
            st.markdown(
                "1. [DART 기업검색](https://dart.fss.or.kr/corp/searchCorpFind.do) 접속\n"
                "2. 회사명 검색 후 **고유번호(8자리)** 확인\n"
                "3. 또는 DART API `/api/company.json?corp_code=` 로 조회"
            )

        if st.button("🗑️ 초기화", use_container_width=True):
            st.session_state["review_df"] = pd.DataFrame([_EMPTY_ROW])
            st.session_state.pop("rv_parse_status", None)
            st.session_state["rv_parse_version"] += 1
            st.rerun()

    # ── 가운데: 조회 결과 편집기 ──────────────────────────────────────
    with col_mid:
        st.subheader("✏️ 주주 현황 편집")

        current_version = st.session_state.get("rv_parse_version", 0)
        edited_df = st.data_editor(
            st.session_state["review_df"],
            use_container_width=True,
            num_rows="dynamic",
            height=500,
            key=f"rv_editor_v{current_version}",
            column_config={
                "주주명": st.column_config.TextColumn("주주명", required=True, width="medium"),
                "관계": st.column_config.SelectboxColumn("관계", options=_REL_TYPES, required=True, width="medium"),
                "보통주식수": st.column_config.NumberColumn("보통주(주)", min_value=0, step=1, format="%d", width="medium"),
                "비율": st.column_config.NumberColumn("비율(%)", min_value=0.0, max_value=100.0, step=0.01, format="%.2f", width="small"),
            },
        )
        st.session_state["review_df"] = edited_df

        total_shares = int(edited_df["보통주식수"].fillna(0).sum()) if "보통주식수" in edited_df.columns else 0
        total_ratio  = float(edited_df["비율"].fillna(0.0).sum())    if "비율" in edited_df.columns else 0.0
        st.caption(
            f"총 {len(edited_df)}행 · "
            f"보통주 합계 {total_shares:,}주 · "
            f"비율 합계 {total_ratio:.2f}%"
        )

        company_name = st.text_input(
            "피투자회사명",
            value=st.session_state.get("rv_company", ""),
            key="rv_company_input",
            placeholder="예: 삼성전자",
            help="주주들이 OWNS 관계로 연결될 중심 회사 노드입니다.",
        )
        st.session_state["rv_company"] = company_name

        rows_preview = edited_df.to_dict("records")
        with st.expander("📋 생성될 Cypher 미리보기", expanded=False):
            st.code(
                _build_cypher_preview(rows_preview, company_name or "공시회사"),
                language="cypher",
            )

        db_ready = bool(get_db())
        if st.button("🚀 최종 Neo4j 반영", type="primary",
                     use_container_width=True, disabled=not db_ready):
            if not company_name.strip():
                st.warning("피투자회사명을 입력하세요.")
            else:
                _upsert_to_neo4j(edited_df, company_name, "")
        if not db_ready:
            st.caption("⚠️ Neo4j 미연결 — 사이드바에서 먼저 연결하세요.")

    # ── 오른쪽: 실시간 관계 그래프 ────────────────────────────────────
    with col_right:
        st.subheader("🕸️ 관계 그래프 (실시간)")
        _render_review_graph(edited_df, company=company_name)


def _build_cypher_preview(rows: list, company: str) -> str:
    """실제 실행될 Upsert 쿼리와 동일한 구조의 Cypher 문자열을 생성한다 (표시용)."""
    lines = [
        "// ─── 피투자회사 Upsert ───────────────────────────────",
        f'MERGE (c:Entity {{name: "{company}"}})',
        f'SET c = {{name: "{company}", type: "회사"}}',
        "",
    ]
    for row in rows:
        name  = str(row.get("주주명", "")).strip()
        if not name:
            continue
        rel_t  = row.get("관계", "기타")
        shares = int(row.get("보통주식수") or 0)
        ratio  = float(row.get("비율") or 0.0)
        lines += [
            f"// ─── {name} ───────────────────────────────────",
            f'MERGE (s:Entity {{name: "{name}"}})',
            f'SET s = {{name: "{name}", type: "{rel_t}", '
            f'shares: {shares}, ratio: {ratio}}}',
            "",
            f'MATCH (s:Entity {{name: "{name}"}})',
            f'MATCH (c:Entity {{name: "{company}"}})',
            "MERGE (s)-[r:OWNS]->(c)",
            f'SET r = {{rel_type: "{rel_t}", shares: {shares}, ratio: {ratio}}}',
            "",
        ]
    return "\n".join(lines).rstrip()


def _upsert_to_neo4j(df: pd.DataFrame, company: str, text: str) -> None:
    """검수 대시보드 → Neo4j Upsert 실행 및 결과 표시."""
    db = get_db()
    rows = df.to_dict("records")
    doc_meta = extractor.build_doc_meta(text, "", "검수대시보드") if text.strip() else None

    try:
        with st.spinner("Neo4j에 반영 중..."):
            result = db.upsert_ownership(rows, company, doc_meta)
        st.success(
            f"반영 완료 · 피투자회사: **{result['company']}** · "
            f"주주 노드 {result['upserted']}개 Upsert · "
            f"건너뜀 {result['skipped']}개"
        )
        if doc_meta:
            st.caption(f"공시문서 ID: `{doc_meta['id']}`")
    except Exception as exc:
        st.error(f"Neo4j 반영 실패: {exc}")



# ---------------- 3. 그래프 시각화 ----------------
def page_graph():
    st.title("🕸️ 그래프 시각화")
    if not need_db():
        return
    db = get_db()
    docs = db.list_disclosures(200)
    options = {"전체 그래프": None}
    for d in docs:
        options[f"{d['title']} ({d['id']})"] = d["id"]

    c1, c2 = st.columns([3, 1])
    with c1:
        sel = st.selectbox("보기 범위", list(options.keys()))
    with c2:
        limit = st.slider("최대 노드/엣지", 50, 800, 300, step=50)

    doc_id = options[sel]
    graph = db.fetch_graph(limit=limit, doc_id=doc_id)
    if not graph["node_rows"]:
        st.info("표시할 노드가 없습니다. 먼저 공시를 적재하세요.")
        return
    try:
        from core import viz
        html = viz.build_html(graph)
        components.html(html, height=680, scrolling=False)
        st.caption("🟦 공시  🟩 회사  🟧 인물  🟪 기관  🟥 사건  🟨 금액  ⬜ 날짜/비율")
    except Exception as exc:
        st.error(f"시각화 실패: {exc}")


# ---------------- 3. 그래프 RAG 검색 ----------------
def page_search():
    st.title("🔎 그래프 RAG 검색")
    if not need_db():
        return
    db = get_db()

    kw = st.text_input("키워드/엔티티", placeholder="예: 삼성전자, 유상증자, 대표이사")
    question = st.text_input("질문(선택)", placeholder="예: 이 회사의 공급계약 금액은?")

    if st.button("검색", type="primary", disabled=not kw.strip()):
        ents = db.search_entities(kw)
        context = db.context_for(kw)
        st.subheader("📌 매칭 엔티티")
        if ents:
            st.dataframe(pd.DataFrame([{"이름": e["name"], "유형": e["type"],
                                        "관련공시수": e["docs"]} for e in ents]),
                         use_container_width=True, hide_index=True)
        else:
            st.info("매칭되는 엔티티가 없습니다.")

        st.subheader("🧩 그래프 컨텍스트")
        st.code(context or "(없음)", language="text")

        if question.strip():
            st.subheader("🤖 AI 답변 (그래프 근거)")
            if not st.session_state.get("gemini_key"):
                st.warning("Gemini 키가 없어 답변을 생성할 수 없습니다. 위 컨텍스트를 참고하세요.")
            elif not context:
                st.info("그래프 컨텍스트가 비어 답변을 생성하지 않았습니다.")
            else:
                with st.spinner("생성 중..."):
                    try:
                        ans = ai_extractor.answer(
                            question, context,
                            api_key=st.session_state.get("gemini_key"),
                            model=st.session_state.get("gemini_model") or None,
                        )
                        st.markdown(ans)
                    except Exception as exc:
                        st.error(f"답변 생성 실패: {exc}")


# ---------------- 4. DB 관리 ----------------
def page_admin():
    st.title("🗂️ DB 관리")
    if not need_db():
        return
    db = get_db()
    s = db.stats()
    c1, c2, c3 = st.columns(3)
    c1.metric("공시 문서", s["disclosures"])
    c2.metric("엔티티", s["entities"])
    c3.metric("관계", s["relationships"])

    if s["by_type"]:
        st.subheader("유형별 엔티티")
        st.dataframe(pd.DataFrame([{"유형": b["type"], "개수": b["c"]} for b in s["by_type"]]),
                     use_container_width=True, hide_index=True)

    st.subheader("적재된 공시 목록")
    docs = db.list_disclosures(100)
    if docs:
        st.dataframe(pd.DataFrame(docs), use_container_width=True, hide_index=True)
    else:
        st.info("적재된 공시가 없습니다.")

    st.divider()
    st.subheader("⚠️ 전체 삭제")
    confirm = st.text_input('삭제하려면 "DELETE" 를 입력하세요')
    if st.button("전체 그래프 삭제", type="secondary", disabled=confirm != "DELETE"):
        db.clear()
        st.success("모든 노드/관계를 삭제했습니다.")


# ---------------- 라우팅 ----------------
if page.startswith("📥"):
    page_upload()
elif page.startswith("🔍"):
    page_review()
elif page.startswith("🕸️"):
    page_graph()
elif page.startswith("🔎"):
    page_search()
else:
    page_admin()
