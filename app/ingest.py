"""ログの差分取り込み。"""
from __future__ import annotations

import hashlib
import os
import time
from contextlib import contextmanager

from . import db
from .parsers import REGISTRY
from .parsers.base import ParsedSession

# 検索結果などを自分で取り込んでしまう循環を防ぐ目印
SENTINEL = "[[contextbridge-output]]"


def _h(role: str, text: str) -> str:
    return hashlib.sha1((role + "\0" + text).encode("utf-8", "replace")).hexdigest()[:16]


def short_id_of(session_id: str) -> str:
    native = session_id[6:] if session_id.startswith("local_") else session_id
    return native[:8]


def store_session(conn, cfg, ps: ParsedSession, origin: str | None = None, scope: str | None = None) -> int:
    """1 セッションを保存する。既存の先頭部分が同じなら、追加分だけ入れる。"""
    origin = origin or cfg.origin
    cap = int(cfg["max_message_chars"])
    msgs = []
    for m in ps.messages:
        t = (m.text or "").strip()
        if not t or SENTINEL in t:
            continue
        msgs.append((m.role, m.ts, t[:cap]))
    hs = [_h(r, t) for r, _ts, t in msgs]
    old = [r["h"] for r in conn.execute("SELECT h FROM messages WHERE session_id=? ORDER BY seq", (ps.session_id,))]
    keep = len(old) <= len(hs) and old == hs[: len(old)]
    start = len(old) if keep else 0
    started = ps.started_at or next((m[1] for m in msgs if m[1]), None)
    last = ps.last_at or next((m[1] for m in reversed(msgs) if m[1]), None)
    new_scope = scope or cfg.scope_for(ps.cwd)
    with db.tx(conn):
        if not keep:
            conn.execute("DELETE FROM messages WHERE session_id=?", (ps.session_id,))
        conn.executemany(
            "INSERT INTO messages(session_id,seq,role,ts,text,h) VALUES(?,?,?,?,?,?)",
            [(ps.session_id, i, msgs[i][0], msgs[i][1], msgs[i][2], hs[i]) for i in range(start, len(msgs))],
        )
        conn.execute(
            """INSERT INTO sessions(session_id,short_id,tool,origin,title,cwd,started_at,last_at,
                                    source_path,scope,msg_count,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(session_id) DO UPDATE SET
                 tool=excluded.tool, origin=excluded.origin, title=excluded.title, cwd=excluded.cwd,
                 started_at=excluded.started_at, last_at=excluded.last_at,
                 source_path=excluded.source_path, msg_count=excluded.msg_count,
                 updated_at=excluded.updated_at,
                 scope=CASE WHEN sessions.scope_locked=1 THEN sessions.scope ELSE excluded.scope END""",
            (ps.session_id, short_id_of(ps.session_id), ps.tool, origin, ps.title, ps.cwd, started, last,
             ps.source_path, new_scope, len(msgs), db.now_iso()),
        )
    return len(msgs) - start


@contextmanager
def ingest_lock(cfg, stale_seconds: int = 600):
    d = cfg.log_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / "ingest.lock"
    got = False
    for _ in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            got = True
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > stale_seconds:
                    path.unlink()
                    continue
            except OSError:
                pass
            break
        except OSError:
            break
    try:
        yield got
    finally:
        if got:
            try:
                path.unlink()
            except OSError:
                pass


def ingest(cfg, force: bool = False, log=None, conn=None) -> dict:
    log = log or (lambda *_a, **_k: None)
    own = conn is None
    conn = conn or db.connect(cfg)
    stats = {"files": 0, "unchanged": 0, "sessions": 0, "new_messages": 0, "errors": 0}
    try:
        with ingest_lock(cfg) as got:
            if not got:
                stats["skipped"] = "別の取り込みが実行中です"
                return stats
            for key, tool, mod in REGISTRY:
                if not cfg.source(key)["enabled"]:
                    continue
                for item in mod.discover(cfg):
                    stats["files"] += 1
                    mkey = f"{tool}:{item.key}"
                    row = conn.execute("SELECT sig FROM ingest_meta WHERE key=?", (mkey,)).fetchone()
                    if not force and row and row["sig"] == item.sig:
                        stats["unchanged"] += 1
                        continue
                    try:
                        ps = item.load()
                        if ps is not None:
                            stats["new_messages"] += store_session(conn, cfg, ps)
                            stats["sessions"] += 1
                    except Exception as e:  # 1 ファイルの失敗で全体を止めない
                        stats["errors"] += 1
                        log(f"取り込み失敗 {item.key}: {e}")
                        continue
                    conn.execute(
                        "INSERT INTO ingest_meta(key,sig,updated_at) VALUES(?,?,?) "
                        "ON CONFLICT(key) DO UPDATE SET sig=excluded.sig, updated_at=excluded.updated_at",
                        (mkey, item.sig, db.now_iso()),
                    )
    finally:
        if own:
            conn.close()
    return stats
