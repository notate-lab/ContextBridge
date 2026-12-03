"""stdio の MCP サーバー（標準ライブラリのみ）。stdout は JSON-RPC 専用。"""
from __future__ import annotations

import json
import sys
import threading

from . import __version__, db, embed, ingest, log, queries, search, summarize
from .sync import sync as run_sync

DEFAULT_PROTOCOL = "2024-11-05"

TOOLS = [
    {
        "name": "search_logs",
        "description": "過去の会話ログ（Claude Code / Cowork / Copilot）を全文検索＋意味検索し、関連する要点を返す。過去の作業内容・判断・エラー対処を確認したいときに使う。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "探したい内容"},
                "limit": {"type": "integer", "description": "返すセッション数（既定 5）"},
                "tool": {"type": "string", "enum": ["claude-code", "cowork", "copilot"]},
                "origin": {"type": "string", "description": "PC 名"},
                "since": {"type": "string", "description": "この日付以降 (YYYY-MM-DD)"},
                "until": {"type": "string", "description": "この日付まで (YYYY-MM-DD)"},
                "cwd": {"type": "string", "description": "作業フォルダに含まれる文字列"},
                "format": {"type": "string", "enum": ["summary", "raw"], "description": "summary=要点（既定） / raw=メッセージの抜粋"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_sessions",
        "description": "セッションの一覧（新しい順）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "enum": ["claude-code", "cowork", "copilot"]},
                "origin": {"type": "string"},
                "cwd": {"type": "string"},
                "since": {"type": "string"},
                "limit": {"type": "integer"},
                "offset": {"type": "integer"},
            },
        },
    },
    {
        "name": "get_session",
        "description": "1 セッションのメッセージを取得する（ID は 8 文字の短い形でもよい）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "offset": {"type": "integer"},
                "limit": {"type": "integer"},
            },
            "required": ["session_id"],
        },
    },
    {"name": "log_stats", "description": "ツール別・PC 別の件数。", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "refresh_logs", "description": "最新のログを今すぐ取り込む。", "inputSchema": {"type": "object", "properties": {}}},
]


def _filters(a: dict) -> dict:
    return {k: a[k] for k in ("tool", "origin", "since", "until", "cwd") if a.get(k)}


def call_tool(cfg, name: str, a: dict) -> str:
    conn = db.connect(cfg)
    try:
        if name == "search_logs":
            q = (a.get("query") or "").strip()
            if not q:
                return "query を指定してください。"
            limit = max(1, min(int(a.get("limit") or 5), 20))
            if a.get("format") == "raw":
                hits = search.search(cfg, conn, q, limit=limit, **_filters(a))
                if not hits:
                    return "該当するログはありません。"
                return "\n\n".join(
                    f"{h['short_id']} | {queries.TOOL_LABEL.get(h['tool'], h['tool'])} | {(h['ts'] or '')[:16]} | "
                    f"{h['title']} | 関連度 {h['score']:.2f}\n{h['text'][:600]}"
                    for h in hits
                )
            text, sessions = summarize.build_ctx(cfg, conn, q, max_sessions=limit, **_filters(a))
            return text if sessions else "該当するログはありません。"
        if name == "list_sessions":
            rows = queries.list_sessions(
                conn, limit=max(1, min(int(a.get("limit") or 20), 100)), offset=int(a.get("offset") or 0), **_filters({k: a.get(k) for k in ("tool", "origin", "cwd", "since")})
            )
            return "\n".join(queries.fmt_session_line(r) for r in rows) or "セッションがありません。"
        if name == "get_session":
            return queries.render_session(conn, a["session_id"], int(a.get("offset") or 0), max(1, min(int(a.get("limit") or 50), 200)))
        if name == "log_stats":
            return queries.render_stats(queries.stats(conn, cfg))
        if name == "refresh_logs":
            st = ingest.ingest(cfg, conn=conn)
            n = embed.embed_pending(cfg, conn, max_seconds=60)
            return f"取り込み: {json.dumps(st, ensure_ascii=False)} / 埋め込み: {n} 件"
        raise ValueError(f"未知のツール: {name}")
    finally:
        conn.close()


def handle(cfg, msg: dict):
    method, mid = msg.get("method"), msg.get("id")
    if method is None or mid is None:
        return None  # 通知・応答には返事しない
    if method == "initialize":
        ver = (msg.get("params") or {}).get("protocolVersion") or DEFAULT_PROTOCOL
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": ver,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": cfg["system_id"], "version": __version__},
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        p = msg.get("params") or {}
        try:
            text = call_tool(cfg, p.get("name", ""), p.get("arguments") or {})
            res = {"content": [{"type": "text", "text": text}]}
        except Exception as e:
            res = {"content": [{"type": "text", "text": f"エラー: {e}"}], "isError": True}
        return {"jsonrpc": "2.0", "id": mid, "result": res}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def _auto_loop(cfg, lg):
    minutes = float(cfg["auto_ingest_minutes"])
    if minutes <= 0:
        return
    import time
    time.sleep(2)
    while True:
        try:
            conn = db.connect(cfg)
            try:
                st = ingest.ingest(cfg, conn=conn, log=lg.warning)
                n = embed.embed_pending(cfg, conn, max_seconds=240)
                lg.info("mcp auto-ingest %s embed=%s", st, n)
            finally:
                conn.close()
        except Exception as e:
            lg.error("mcp auto-ingest 失敗: %s", e)
        time.sleep(minutes * 60)


def serve(cfg) -> None:
    lg = log.setup(cfg)
    threading.Thread(target=_auto_loop, args=(cfg, lg), daemon=True).start()
    out = sys.stdout.buffer
    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        try:
            resp = handle(cfg, msg)
        except Exception as e:  # サーバーは落とさない
            lg.error("handle 失敗: %s", e)
            resp = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": str(e)}}
        if resp is not None:
            out.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            out.flush()
