"""Claude Code の ~/.claude/projects/**/*.jsonl。"""
from __future__ import annotations

import os
from pathlib import Path

from .base import Item, Msg, ParsedSession, file_sig, first_line, iso, iter_jsonl

TOOL = "claude-code"
SKIP_PREFIXES = ("<local-command-", "<system-reminder>")


def _describe_tool_use(b: dict) -> str:
    inp = b.get("input") or {}
    detail = ""
    if isinstance(inp, dict):
        for k in ("description", "command", "file_path", "pattern", "query", "url", "prompt"):
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                detail = v.strip().replace("\n", " ")[:200]
                break
    return f"[{b.get('name', 'tool')}] {detail}".strip()


def blocks_text(content, include_tool_use: bool) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for b in content:
        if isinstance(b, str):
            parts.append(b)
        elif isinstance(b, dict):
            t = b.get("type")
            if t == "text":
                parts.append(b.get("text") or "")
            elif t == "tool_use" and include_tool_use:
                parts.append(_describe_tool_use(b))
    return "\n".join(p for p in parts if p and p.strip())


def parse_file(path: Path, cfg, session_id: str | None = None) -> ParsedSession | None:
    inc_tool = cfg["parse"]["include_tool_use"]
    inc_sub = cfg["parse"]["include_subagents"]
    msgs: list[Msg] = []
    by_uuid: dict[str, Msg] = {}
    cwd, sid, title, summary = "", None, None, None
    for rec in iter_jsonl(path):
        t = rec.get("type")
        if not sid and rec.get("sessionId"):
            sid = rec["sessionId"]
        if not cwd and rec.get("cwd"):
            cwd = rec["cwd"]
        if t == "ai-title":
            title = rec.get("aiTitle") or rec.get("title") or title
            continue
        if t == "summary":
            summary = rec.get("summary") or summary
            continue
        if t not in ("user", "assistant") or rec.get("isMeta"):
            continue
        if rec.get("isSidechain") and not inc_sub:
            continue
        m = rec.get("message")
        if not isinstance(m, dict):
            continue
        text = blocks_text(m.get("content"), inc_tool).strip()
        if text.startswith(SKIP_PREFIXES):
            text = ""
        uid = rec.get("uuid")
        if uid and uid in by_uuid:
            if text:
                by_uuid[uid].text = text  # ストリーミングの更新は最後の行を採用
            continue
        msg = Msg(role=t, ts=iso(rec.get("timestamp")), text=text)
        msgs.append(msg)
        if uid:
            by_uuid[uid] = msg
    msgs = [m for m in msgs if m.text]
    if not msgs:
        return None
    if not title:
        title = summary
    if not title:
        first_user = next((m.text for m in msgs if m.role == "user"), "")
        title = first_line(first_user)
    return ParsedSession(
        session_id=session_id or sid or path.stem,
        tool=TOOL,
        title=title or "",
        cwd=cwd,
        started_at=next((m.ts for m in msgs if m.ts), None),
        last_at=next((m.ts for m in reversed(msgs) if m.ts), None),
        source_path=str(path),
        messages=msgs,
    )


def is_subagent_file(p: Path) -> bool:
    return "subagents" in p.parts or p.name.startswith("agent-")


def discover(cfg):
    for root in cfg.source("claude_code")["paths"]:
        if not root.is_dir():
            continue
        for dirpath, _dirs, files in os.walk(root):
            for fn in files:
                if not fn.endswith(".jsonl"):
                    continue
                p = Path(dirpath) / fn
                if is_subagent_file(p) and not cfg["parse"]["include_subagents"]:
                    continue
                try:
                    if p.stat().st_size == 0:
                        continue
                except OSError:
                    continue
                yield Item(str(p), file_sig(p), lambda p=p: parse_file(p, cfg))
