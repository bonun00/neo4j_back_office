"""Neo4j 그래프 적재/조회 모듈.

스키마:
  (:Disclosure {id,title,company,doc_type,date,source,raw,created_at})
  (:Entity {name,type})
  (Disclosure)-[:MENTIONS]->(Entity)
  (Entity)-[:REL {name}]->(Entity)
관계 타입을 MENTIONS / REL 두 가지로 고정해 Cypher 를 완전 파라미터화(인젝션 방지)한다.
"""
from typing import Dict, List, Optional

from neo4j import GraphDatabase

from . import config


class GraphDB:
    def __init__(self, uri: Optional[str] = None, user: Optional[str] = None,
                 password: Optional[str] = None):
        self.driver = GraphDatabase.driver(
            uri or config.NEO4J_URI,
            auth=(user or config.NEO4J_USER, password or config.NEO4J_PASSWORD),
        )

    def close(self):
        self.driver.close()

    def verify(self):
        self.driver.verify_connectivity()

    def ensure_constraints(self):
        with self.driver.session() as s:
            s.run("CREATE CONSTRAINT disclosure_id IF NOT EXISTS "
                  "FOR (d:Disclosure) REQUIRE d.id IS UNIQUE")
            s.run("CREATE CONSTRAINT entity_name IF NOT EXISTS "
                  "FOR (e:Entity) REQUIRE e.name IS UNIQUE")

    # ---------- 적재 ----------
    def ingest(self, doc: Dict, entities: List[Dict], relationships: List[Dict]) -> Dict:
        with self.driver.session() as s:
            s.execute_write(self._ingest_tx, doc, entities, relationships)
        return {"doc_id": doc["id"], "entities": len(entities),
                "relationships": len(relationships)}

    @staticmethod
    def _ingest_tx(tx, doc, entities, relationships):
        tx.run(
            "MERGE (d:Disclosure {id:$id}) "
            "SET d.title=$title, d.company=$company, d.doc_type=$doc_type, "
            "    d.date=$date, d.source=$source, d.raw=$raw, d.created_at=$created_at",
            **doc,
        )
        if entities:
            tx.run(
                "UNWIND $rows AS e "
                "MERGE (n:Entity {name:e.name}) "
                "SET n.type = e.type "
                "WITH n, e "
                "MATCH (d:Disclosure {id:$doc_id}) "
                "MERGE (d)-[:MENTIONS]->(n)",
                rows=entities, doc_id=doc["id"],
            )
        if relationships:
            tx.run(
                "UNWIND $rows AS r "
                "MATCH (a:Entity {name:r.source}) "
                "MATCH (b:Entity {name:r.target}) "
                "MERGE (a)-[x:REL {name:r.name}]->(b)",
                rows=relationships,
            )

    # ---------- 검수 대시보드 Upsert ----------
    def upsert_ownership(
        self,
        rows: List[Dict],
        company: str,
        doc_meta: Optional[Dict] = None,
    ) -> Dict:
        """
        검수 대시보드의 주주 데이터를 Neo4j에 안전하게 Upsert한다.

        전략:
          MERGE (노드 식별 키로 찾기) + SET n = $props (전체 속성 덮어쓰기)
        이렇게 하면 동일 노드에 여러 번 반영해도 항상 최신 값으로 유지된다.

        반환: {company, upserted, skipped}
        """
        valid = [r for r in rows if str(r.get("주주명", "")).strip()]
        with self.driver.session() as s:
            s.execute_write(self._upsert_ownership_tx, valid, company, doc_meta)
        return {"company": company, "upserted": len(valid),
                "skipped": len(rows) - len(valid)}

    @staticmethod
    def _upsert_ownership_tx(tx, rows: List[Dict], company: str,
                             doc_meta: Optional[Dict]) -> None:
        # ── 1. 피투자회사 노드 Upsert ────────────────────────────────
        tx.run(
            "MERGE (c:Entity {name: $name}) "
            "SET c = $props",
            name=company,
            props={"name": company, "type": "회사"},
        )

        # ── 2. 공시문서 노드 Upsert (선택) ───────────────────────────
        if doc_meta and doc_meta.get("id"):
            tx.run(
                "MERGE (d:Disclosure {id: $id}) "
                "SET d = $props",
                id=doc_meta["id"],
                props={k: v for k, v in doc_meta.items()
                       if isinstance(v, (str, int, float, bool))},
            )

        # ── 3. 주주 노드 + OWNS 관계 Upsert ──────────────────────────
        for row in rows:
            name = str(row["주주명"]).strip()
            if not name:
                continue
            shares = int(row.get("보통주식수") or 0)
            ratio  = float(row.get("비율") or 0.0)
            rel_t  = str(row.get("관계") or "기타")

            # 주주 노드: SET n = $props 로 전체 속성 교체
            tx.run(
                "MERGE (s:Entity {name: $name}) "
                "SET s = $props",
                name=name,
                props={"name": name, "type": rel_t,
                       "shares": shares, "ratio": ratio},
            )

            # OWNS 관계: SET r = $props 로 전체 속성 교체
            tx.run(
                "MATCH (s:Entity {name: $sname}) "
                "MATCH (c:Entity {name: $cname}) "
                "MERGE (s)-[r:OWNS]->(c) "
                "SET r = $props",
                sname=name,
                cname=company,
                props={"rel_type": rel_t, "shares": shares, "ratio": ratio},
            )

            # 공시문서 ─MENTIONS→ 주주 연결
            if doc_meta and doc_meta.get("id"):
                tx.run(
                    "MATCH (d:Disclosure {id: $doc_id}) "
                    "MATCH (s:Entity {name: $sname}) "
                    "MERGE (d)-[:MENTIONS]->(s)",
                    doc_id=doc_meta["id"],
                    sname=name,
                )

    # ---------- 조회 ----------
    def stats(self) -> Dict:
        with self.driver.session() as s:
            d = s.run("MATCH (d:Disclosure) RETURN count(d) AS c").single()["c"]
            e = s.run("MATCH (e:Entity) RETURN count(e) AS c").single()["c"]
            r = s.run("MATCH ()-[r:REL]->() RETURN count(r) AS c").single()["c"]
            by_type = s.run(
                "MATCH (e:Entity) RETURN e.type AS type, count(*) AS c ORDER BY c DESC"
            ).data()
        return {"disclosures": d, "entities": e, "relationships": r, "by_type": by_type}

    def list_disclosures(self, limit: int = 50) -> List[Dict]:
        with self.driver.session() as s:
            return s.run(
                "MATCH (d:Disclosure) RETURN d.id AS id, d.title AS title, "
                "d.company AS company, d.doc_type AS doc_type, d.date AS date, "
                "d.created_at AS created_at ORDER BY d.created_at DESC LIMIT $limit",
                limit=limit,
            ).data()

    def fetch_graph(self, limit: int = 300, doc_id: Optional[str] = None) -> Dict:
        """pyvis 용 노드/엣지 반환."""
        with self.driver.session() as s:
            if doc_id:
                node_rows = s.run(
                    "MATCH (d:Disclosure {id:$doc_id}) "
                    "OPTIONAL MATCH (d)-[:MENTIONS]->(e:Entity) "
                    "WITH collect(distinct d)+collect(distinct e) AS ns "
                    "UNWIND ns AS n RETURN elementId(n) AS id, labels(n) AS labels, "
                    "properties(n) AS props",
                    doc_id=doc_id,
                ).data()
                edge_rows = s.run(
                    "MATCH (d:Disclosure {id:$doc_id})-[:MENTIONS]->(a:Entity) "
                    "OPTIONAL MATCH (a)-[r:REL]->(b:Entity)<-[:MENTIONS]-(d) "
                    "RETURN elementId(d) AS src, elementId(a) AS via, 'MENTIONS' AS mt, "
                    "elementId(b) AS tgt, r.name AS rname",
                    doc_id=doc_id,
                ).data()
            else:
                node_rows = s.run(
                    "MATCH (n) RETURN elementId(n) AS id, labels(n) AS labels, "
                    "properties(n) AS props LIMIT $limit",
                    limit=limit,
                ).data()
                edge_rows = s.run(
                    "MATCH (a)-[r]->(b) RETURN elementId(a) AS src, elementId(b) AS tgt, "
                    "type(r) AS mt, r.name AS rname LIMIT $limit",
                    limit=limit,
                ).data()
        return {"node_rows": node_rows, "edge_rows": edge_rows}

    # ---------- 그래프 RAG ----------
    def context_for(self, keyword: str, hops_limit: int = 40) -> str:
        """키워드와 연결된 노드/관계를 자연어 컨텍스트 문자열로 직렬화."""
        with self.driver.session() as s:
            rows = s.run(
                "MATCH (e:Entity) WHERE toLower(e.name) CONTAINS toLower($kw) "
                "OPTIONAL MATCH (e)-[r:REL]-(n:Entity) "
                "OPTIONAL MATCH (d:Disclosure)-[:MENTIONS]->(e) "
                "RETURN e.name AS name, e.type AS type, "
                "collect(distinct n.name + '(' + coalesce(r.name,'') + ')') AS neighbors, "
                "collect(distinct d.title) AS docs LIMIT $lim",
                kw=keyword, lim=hops_limit,
            ).data()
        if not rows:
            return ""
        lines = []
        for r in rows:
            nb = [x for x in r["neighbors"] if x and not x.startswith("()")]
            docs = [d for d in r["docs"] if d]
            lines.append(
                f"- {r['name']} [{r['type']}] / 관련공시: {', '.join(docs) or '없음'} "
                f"/ 연결: {', '.join(nb) or '없음'}"
            )
        return "\n".join(lines)

    def search_entities(self, keyword: str, limit: int = 25) -> List[Dict]:
        with self.driver.session() as s:
            return s.run(
                "MATCH (e:Entity) WHERE toLower(e.name) CONTAINS toLower($kw) "
                "OPTIONAL MATCH (d:Disclosure)-[:MENTIONS]->(e) "
                "RETURN e.name AS name, e.type AS type, count(distinct d) AS docs "
                "ORDER BY docs DESC LIMIT $limit",
                kw=keyword, limit=limit,
            ).data()

    # ---------- 관리 ----------
    def clear(self):
        with self.driver.session() as s:
            s.run("MATCH (n) DETACH DELETE n")
