"""Claude Code の UserPromptSubmit フック。エラー時は何も出さず、送信を妨げない。"""
from __future__ import annotations

import json

from . import db, summarize
from .ingest import SENTINEL


def run(cfg, stdin_text: str) -> str | None:
    ac = cfg["auto_context"]
    if not ac.get("enabled"):
        return None
    data = json.loads(stdin_text or "{}")
    prompt = (data.get("prompt") or "").strip()
    if len(prompt) < int(ac["min_prompt_chars"]) or prompt[0] in "/!#":
        return None
    conn = db.connect(cfg)
    try:
        text, sessions = summarize.build_ctx(
            cfg, conn, prompt[:300],
            max_sessions=int(ac["max_items"]),
            min_score=float(ac["min_score"]),
            max_chars=int(ac["max_total_chars"]),
            exclude_session=data.get("session_id"),
        )
    finally:
        conn.close()
    if not sessions:
        return None
    header = (
        f"{SENTINEL}\nContextBridge: 過去の作業ログから、今回の依頼に関連しそうな要点を自動で添えます。"
        "関係がなければ無視してください。\n\n"
    )
    out = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": header + text}}
    return json.dumps(out, ensure_ascii=False)
