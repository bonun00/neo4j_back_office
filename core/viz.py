"""pyvis 로 노드/엣지를 인터랙티브 HTML 로 변환."""
from typing import Dict

from pyvis.network import Network

COLOR = {
    "Disclosure": "#4C8BF5",
    "회사": "#2ecc71",
    "인물": "#e67e22",
    "기관": "#9b59b6",
    "사건": "#e74c3c",
    "금액": "#f1c40f",
    "날짜": "#95a5a6",
    "비율": "#1abc9c",
}
DEFAULT_COLOR = "#7f8c8d"


def _node_kind(labels, props) -> str:
    if "Disclosure" in labels:
        return "Disclosure"
    return props.get("type", "기타")


def _label_text(labels, props) -> str:
    if "Disclosure" in labels:
        return props.get("title", "공시")[:24]
    return str(props.get("name", "?"))[:24]


def _title_text(labels, props) -> str:
    if "Disclosure" in labels:
        return (f"공시: {props.get('title','')}\n회사: {props.get('company','')}\n"
                f"유형: {props.get('doc_type','')}\n일자: {props.get('date','')}")
    return f"{props.get('name','')} ({props.get('type','')})"


def build_html(graph: Dict, height: str = "640px") -> str:
    net = Network(height=height, width="100%", directed=True, bgcolor="#ffffff",
                  font_color="#222222", notebook=False, cdn_resources="in_line")
    net.barnes_hut(gravity=-12000, spring_length=130)

    ids = set()
    for r in graph["node_rows"]:
        nid = r["id"]
        kind = _node_kind(r["labels"], r["props"])
        size = 28 if kind == "Disclosure" else 16
        net.add_node(
            nid,
            label=_label_text(r["labels"], r["props"]),
            title=_title_text(r["labels"], r["props"]),
            color=COLOR.get(kind, DEFAULT_COLOR),
            size=size,
            shape="box" if kind == "Disclosure" else "dot",
        )
        ids.add(nid)

    for e in graph["edge_rows"]:
        src = e.get("src")
        # 단일공시 보기는 (d)-[:MENTIONS]->(via), (via)-[REL]->(tgt) 두 형태를 합쳐 받는다
        if "via" in e:
            if src in ids and e.get("via") in ids:
                net.add_edge(src, e["via"], label="언급", color="#cccccc", arrows="to")
            if e.get("tgt") and e.get("via") in ids and e["tgt"] in ids:
                net.add_edge(e["via"], e["tgt"], label=e.get("rname") or "", color="#888888")
        else:
            tgt = e.get("tgt")
            if src in ids and tgt in ids:
                lbl = "언급" if e.get("mt") == "MENTIONS" else (e.get("rname") or "")
                col = "#cccccc" if e.get("mt") == "MENTIONS" else "#888888"
                net.add_edge(src, tgt, label=lbl, color=col, arrows="to")

    # save_graph 는 시스템 기본 인코딩으로 파일을 써서 Windows(cp949)에서 깨진다.
    # generate_html 로 문자열을 직접 받아 인코딩 문제를 피한다.
    return net.generate_html(notebook=False)
