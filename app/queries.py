"""セッション一覧・表示・集計（CLI と MCP で共用）。"""
from __future__ import annotations

from . import embed
from .search import esc_like, norm_tool

TOOL_LABEL = {"claude-code": "Claude Code", "cowork": "Cowork", "copilot": "Copilot"}


def resolve_session(conn, sid: str):
    sid = sid.strip()
    r = conn.execute("SELECT * FROM sessions WHERE session_id=?", (sid,)).fetchone()
    if r:
        return r
    like = esc_like(sid) + "%"
    rows = conn.execute(
        "SELECT * FROM sessions WHERE short_id=? OR session_id LIKE ? ESCAPE '\\' "
        "OR short_id LIKE ? ESCAPE '\\' ORDER BY last_at DESC LIMIT 5",
        (sid, like, like),
    ).fetchall()
    if not rows:
        raise KeyError(f"セッションが見つかりません: {sid}")
    if len(rows) > 1:
        exact = [r for r in rows if r["short_id"] == sid]
        if len(exact) == 1:
            return exact[0]
        raise KeyError("候補が複数あります: " + ", ".join(r["short_id"] for r in rows))
    return rows[0]


def list_sessions(conn, tool=None, origin=None, cwd=None, since=None, limit=20, offset=0):
    sql, p = [], []
    if tool:
        sql.append("tool=?"); p.append(norm_tool(tool))
    if origin:
        sql.append("origin=?"); p.append(origin)
    if cwd:
        sql.append("cwd LIKE ? ESCAPE '\\'"); p.append("%" + esc_like(cwd) + "%")
    if since:
        sql.append("last_at>=?"); p.append(since)
    where = (" WHERE " + " AND ".join(sql)) if sql else ""
    return conn.execute(
        f"SELECT * FROM sessions{where} ORDER BY last_at DESC LIMIT ? OFFSET ?", [*p, limit, offset]
    ).fetchall()


def fmt_session_line(s) -> str:
    when = (s["last_at"] or "")[:16].replace("T", " ")
    label = TOOL_LABEL.get(s["tool"], s["tool"])
    return f"{s['short_id']} | {label} | {when} | {s['origin']} | {s['title'] or '(無題)'} | {s['cwd'] or '-'} | {s['msg_count']}件 | {s['scope']}"


def get_messages(conn, session_id: str, offset: int = 0, limit: int = 50, max_chars: int = 4000):
    return conn.execute(
        "SELECT seq, role, ts, text FROM messages WHERE session_id=? ORDER BY seq LIMIT ? OFFSET ?",
        (session_id, limit, offset),
    ).fetchall()


def render_session(conn, sid: str, offset: int = 0, limit: int = 50, max_chars: int = 4000) -> str:
    s = resolve_session(conn, sid)
    rows = get_messages(conn, s["session_id"], offset, limit)
    lines = [fmt_session_line(s), f"（{offset + 1}〜{offset + len(rows)} / {s['msg_count']} 件）", ""]
    for r in rows:
        t = r["text"]
        if len(t) > max_chars:
            t = t[:max_chars] + "[...]"
        who = "ユーザー" if r["role"] == "user" else "アシスタント"
        lines.append(f"#{r['seq']} {who} {(r['ts'] or '')[:19].replace('T', ' ')}")
        lines.append(t)
        lines.append("")
    if offset + len(rows) < s["msg_count"]:
        lines.append(f"（続きは offset={offset + len(rows)} で取得）")
    return "\n".join(lines)


def stats(conn, cfg) -> dict:
    q = lambda sql, *a: conn.execute(sql, a).fetchall()
    return {
        "sessions": q("SELECT COUNT(*) c FROM sessions")[0]["c"],
        "messages": q("SELECT COUNT(*) c FROM messages")[0]["c"],
        "by_tool": [dict(r) for r in q(
            "SELECT s.tool, COUNT(DISTINCT s.session_id) sessions, COUNT(m.id) messages "
            "FROM sessions s LEFT JOIN messages m ON m.session_id=s.session_id GROUP BY s.tool")],
        "by_origin": [dict(r) for r in q(
            "SELECT s.origin, COUNT(DISTINCT s.session_id) sessions, COUNT(m.id) messages "
            "FROM sessions s LEFT JOIN messages m ON m.session_id=s.session_id GROUP BY s.origin")],
        "embeddings": embed.count(conn, cfg["embedding"]["model_id"]),
        "model_id": cfg["embedding"]["model_id"],
    }


def render_stats(st: dict) -> str:
    lines = [f"セッション {st['sessions']} 件 / メッセージ {st['messages']} 件 / ベクトル {st['embeddings']} 件（{st['model_id']}）", "", "ツール別:"]
    for r in st["by_tool"]:
        lines.append(f"  {TOOL_LABEL.get(r['tool'], r['tool'])}: {r['sessions']} セッション / {r['messages']} メッセージ")
    lines.append("PC 別:")
    for r in st["by_origin"]:
        lines.append(f"  {r['origin']}: {r['sessions']} セッション / {r['messages']} メッセージ")
    return "\n".join(lines)
