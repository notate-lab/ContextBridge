"""別 PC の DB との連携。shared/ に scope が team のセッションを書き出し、他 PC の分を取り込む。"""
from __future__ import annotations

import hashlib
import json
import os
import re

from . import db
from .ingest import store_session
from .parsers.base import Msg, ParsedSession


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) or "pc"


def export_sessions(cfg, conn) -> dict:
    sd = cfg.shared_dir()
    sd.mkdir(parents=True, exist_ok=True)
    scopes = cfg["sync"]["export_scopes"]
    qs = ",".join("?" * len(scopes))
    sessions = conn.execute(
        f"SELECT * FROM sessions WHERE origin=? AND scope IN ({qs}) ORDER BY session_id",
        [cfg.origin, *scopes],
    ).fetchall()
    lines = [json.dumps({"v": 1, "origin": cfg.origin}, ensure_ascii=False)]
    for s in sessions:
        msgs = conn.execute("SELECT role, ts, text FROM messages WHERE session_id=? ORDER BY seq", (s["session_id"],))
        rec = {
            "v": 1,
            "session": {k: s[k] for k in ("session_id", "tool", "origin", "title", "cwd", "started_at", "last_at", "scope")},
            "messages": [{"role": m["role"], "ts": m["ts"], "text": m["text"]} for m in msgs],
        }
        lines.append(json.dumps(rec, ensure_ascii=False))
    data = "\n".join(lines) + ("\n" if lines else "")
    digest = hashlib.sha1(data.encode("utf-8")).hexdigest()
    key = "export:" + cfg.origin
    row = conn.execute("SELECT sig FROM ingest_meta WHERE key=?", (key,)).fetchone()
    target = sd / f"{_safe(cfg.origin)}.export.jsonl"
    if row and row["sig"] == digest and target.exists():
        return {"exported": len(sessions), "changed": False}
    tmp = target.with_suffix(".tmp")
    tmp.write_text(data, encoding="utf-8", newline="\n")
    os.replace(tmp, target)
    conn.execute(
        "INSERT INTO ingest_meta(key,sig,updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET sig=excluded.sig, updated_at=excluded.updated_at",
        (key, digest, db.now_iso()),
    )
    return {"exported": len(sessions), "changed": True}


def import_sessions(cfg, conn, log=None) -> dict:
    log = log or (lambda *_a, **_k: None)
    sd = cfg.shared_dir()
    stats = {"files": 0, "sessions": 0, "removed": 0}
    if not sd.is_dir():
        return stats
    for f in sorted(sd.glob("*.export.jsonl")):
        try:
            st = f.stat()
            sig = f"{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            continue
        key = "sync:" + f.name
        row = conn.execute("SELECT sig FROM ingest_meta WHERE key=?", (key,)).fetchone()
        if row and row["sig"] == sig:
            continue
        seen: dict[str, set] = {}
        file_origin = None
        try:
            for line in f.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if "session" not in rec:  # ヘッダー行（空のエクスポートでも origin が分かる）
                    file_origin = rec.get("origin")
                    continue
                s = rec["session"]
                if s.get("origin") == cfg.origin:
                    continue
                own = conn.execute("SELECT origin FROM sessions WHERE session_id=?", (s["session_id"],)).fetchone()
                if own and own["origin"] == cfg.origin:
                    continue
                ps = ParsedSession(
                    session_id=s["session_id"], tool=s["tool"], title=s.get("title") or "",
                    cwd=s.get("cwd") or "", started_at=s.get("started_at"), last_at=s.get("last_at"),
                    source_path=str(f),
                    messages=[Msg(m["role"], m.get("ts"), m["text"]) for m in rec["messages"]],
                )
                store_session(conn, cfg, ps, origin=s["origin"], scope=s.get("scope", "team"))
                seen.setdefault(s["origin"], set()).add(s["session_id"])
                stats["sessions"] += 1
        except (OSError, ValueError, KeyError) as e:
            log(f"同期ファイルを読めません {f.name}: {e}")
            continue
        # 共有をやめた（private に戻した）セッションは、取り込み側からも消す
        if file_origin and file_origin != cfg.origin:
            seen.setdefault(file_origin, set())
        for origin, ids in seen.items():
            rows = conn.execute("SELECT session_id FROM sessions WHERE origin=?", (origin,)).fetchall()
            for r in rows:
                if r["session_id"] not in ids:
                    with db.tx(conn):
                        conn.execute("DELETE FROM messages WHERE session_id=?", (r["session_id"],))
                        conn.execute("DELETE FROM sessions WHERE session_id=?", (r["session_id"],))
                    stats["removed"] += 1
        conn.execute(
            "INSERT INTO ingest_meta(key,sig,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET sig=excluded.sig, updated_at=excluded.updated_at",
            (key, sig, db.now_iso()),
        )
        stats["files"] += 1
    return stats


def sync(cfg, conn, log=None) -> dict:
    e = export_sessions(cfg, conn)
    i = import_sessions(cfg, conn, log)
    return {"export": e, "import": i}
