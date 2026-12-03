"""ハイブリッド検索: FTS5（trigram）+ 意味検索（e5）を RRF で統合。"""
from __future__ import annotations

import re
import sqlite3
from array import array

from . import db, embed

CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")


def norm_tool(t):
    return t.replace("_", "-").lower() if t else t


def esc_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _filters(f: dict):
    sql, p = [], []
    if f.get("tool"):
        sql.append("s.tool=?")
        p.append(norm_tool(f["tool"]))
    if f.get("origin"):
        sql.append("s.origin=?")
        p.append(f["origin"])
    if f.get("cwd"):
        sql.append("s.cwd LIKE ? ESCAPE '\\'")
        p.append("%" + esc_like(f["cwd"]) + "%")
    if f.get("since"):
        sql.append("(m.ts IS NULL OR m.ts>=?)")
        p.append(f["since"])
    if f.get("until"):
        u = f["until"]
        sql.append("(m.ts IS NULL OR m.ts<=?)")
        p.append(u + "T99" if len(u) == 10 else u)
    if f.get("exclude_session"):
        sql.append("s.session_id<>?")
        p.append(f["exclude_session"])
    if f.get("scope"):
        sql.append("s.scope=?")
        p.append(f["scope"])
    return (" AND " + " AND ".join(sql)) if sql else "", p


def fts_query(q: str, cap: int = 48) -> str:
    terms = []
    for tok in q.split():
        tok = tok.replace('"', "")
        if len(tok) < 3:
            continue
        terms.append(f'"{tok}"')
        if CJK.search(tok) and len(tok) > 3:
            for i in range(len(tok) - 2):
                terms.append(f'"{tok[i:i + 3]}"')
    seen, out = set(), []
    for t in terms:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return " OR ".join(out[:cap])


def lexical_candidates(conn, q: str, flt: dict, n: int = 50) -> list[int]:
    where, params = _filters(flt)
    ids: list[int] = []
    if db.has_fts(conn):
        fq = fts_query(q)
        if fq:
            try:
                rows = conn.execute(
                    "SELECT m.id FROM messages_fts JOIN messages m ON m.id=messages_fts.rowid "
                    "JOIN sessions s ON s.session_id=m.session_id "
                    f"WHERE messages_fts MATCH ?{where} ORDER BY rank LIMIT ?",
                    [fq, *params, n],
                ).fetchall()
                ids = [r[0] for r in rows]
            except sqlite3.OperationalError:
                ids = []
    tokens = [t for t in q.split() if t]
    if not ids and tokens:  # 2 文字以下・FTS 無し・ヒット無しのときは部分一致
        conds = " AND ".join(["m.text LIKE ? ESCAPE '\\'"] * len(tokens))
        rows = conn.execute(
            "SELECT m.id FROM messages m JOIN sessions s ON s.session_id=m.session_id "
            f"WHERE {conds}{where} ORDER BY m.id DESC LIMIT ?",
            [*("%" + esc_like(t) + "%" for t in tokens), *params, n],
        ).fetchall()
        ids = [r[0] for r in rows]
    return ids


def vector_scores(conn, cfg, prov, q: str, flt: dict) -> dict[int, float]:
    qv = prov.encode([q], "query")[0]
    dim = len(qv)
    where, params = _filters(flt)
    rows = conn.execute(
        "SELECT e.message_id, e.vec FROM embeddings e JOIN messages m ON m.id=e.message_id "
        f"JOIN sessions s ON s.session_id=m.session_id WHERE e.model_id=?{where}",
        [cfg["embedding"]["model_id"], *params],
    ).fetchall()
    rows = [(r[0], r[1]) for r in rows if len(r[1]) == 4 * dim]
    if not rows:
        return {}
    try:
        import numpy as np

        mat = np.frombuffer(b"".join(b for _i, b in rows), dtype=np.float32).reshape(len(rows), dim)
        sc = mat @ np.asarray(qv, dtype=np.float32)
        return {rows[i][0]: float(sc[i]) for i in range(len(rows))}
    except ImportError:
        out = {}
        for mid, blob in rows:
            v = array("f")
            v.frombytes(blob)
            out[mid] = sum(a * b for a, b in zip(v, qv))
        return out


def _lex_score(rank: int, n: int) -> float:
    return 0.8 if n <= 1 else 0.9 - 0.4 * (rank / (n - 1))


def search(cfg, conn, query: str, limit: int = 10, **flt) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []
    n = max(50, limit * 5)
    lex = lexical_candidates(conn, q, flt, n)
    cos: dict[int, float] = {}
    prov = embed.get_provider(cfg, quiet=True)
    if prov is not None and embed.count(conn, cfg["embedding"]["model_id"]) > 0:
        cos = vector_scores(conn, cfg, prov, q, flt)
    floor = float(cfg["embedding"].get("score_floor", 0.70))
    vec_rank = sorted(cos, key=cos.get, reverse=True)[:n]
    lex_set = set(lex)
    rrf: dict[int, float] = {}
    for lst in (lex, vec_rank):
        for r, i in enumerate(lst):
            rrf[i] = rrf.get(i, 0.0) + 1.0 / (60 + r + 1)
    # 意味検索だけで拾った候補は、関連度が低すぎるものを捨てる
    for i in list(rrf):
        if i not in lex_set and i in cos and embed.calibrate(cos[i], floor) < 0.05:
            del rrf[i]
    order = sorted(rrf, key=rrf.get, reverse=True)[:limit]
    if not order:
        return []
    qs = ",".join("?" * len(order))
    rows = {
        r["id"]: r
        for r in conn.execute(
            "SELECT m.id,m.session_id,m.seq,m.role,m.ts,m.text,s.tool,s.origin,s.title,s.cwd,s.short_id,s.last_at "
            "FROM messages m JOIN sessions s ON s.session_id=m.session_id "
            f"WHERE m.id IN ({qs})",
            order,
        )
    }
    lex_rank = {i: r for r, i in enumerate(lex)}
    out = []
    for i in order:
        r = rows.get(i)
        if r is None:
            continue
        score = embed.calibrate(cos[i], floor) if i in cos else _lex_score(lex_rank.get(i, 0), len(lex))
        d = dict(r)
        d["message_id"] = d.pop("id")
        d["score"] = round(score, 4)
        out.append(d)
    return out


def group_sessions(hits: list[dict]) -> list[dict]:
    groups: dict[str, dict] = {}
    for h in hits:
        g = groups.get(h["session_id"])
        if g is None:
            g = groups[h["session_id"]] = {
                "session_id": h["session_id"], "short_id": h["short_id"], "tool": h["tool"],
                "origin": h["origin"], "title": h["title"], "cwd": h["cwd"],
                "last_at": h["last_at"], "hits": [], "score": 0.0,
            }
        g["hits"].append(h)
        g["score"] = max(g["score"], h["score"])
    return list(groups.values())
