"""VS Code GitHub Copilot Chat の chatSessions。

旧形式: 単一の .json（version 3）
新形式: .jsonl の変更ログ（kind 0=スナップショット / 1=パスへの代入 / 2=配列への追加）
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

from .base import Item, Msg, ParsedSession, file_sig, first_line, iso, iter_jsonl

TOOL = "copilot"


# ---- 変更ログの再生 ---------------------------------------------------------
def _child(cur, key, next_is_int, create):
    if isinstance(cur, list):
        if isinstance(key, int) and 0 <= key < len(cur):
            return cur[key]
        if create and isinstance(key, int) and key == len(cur):
            cur.append([] if next_is_int else {})
            return cur[key]
        return None
    if isinstance(cur, dict):
        if cur.get(key) is None:
            if not create:
                return None
            cur[key] = [] if next_is_int else {}
        return cur[key]
    return None


def _resolve(state, path, create=False):
    cur = state
    for i, key in enumerate(path):
        nxt = path[i + 1] if i + 1 < len(path) else None
        cur = _child(cur, key, isinstance(nxt, int), create)
        if cur is None:
            return None
    return cur


def _set(state, path, value):
    if not path:
        return
    parent = _resolve(state, path[:-1], create=True)
    key = path[-1]
    if isinstance(parent, dict):
        parent[key] = value
    elif isinstance(parent, list) and isinstance(key, int):
        if key < len(parent):
            parent[key] = value
        elif key == len(parent):
            parent.append(value)


def _push(state, path, items, index):
    target = _resolve(state, path, create=False)
    if not isinstance(target, list):
        _set(state, path, [])
        target = _resolve(state, path, create=False)
    if not isinstance(target, list):
        return
    if isinstance(index, int):
        del target[index:]
    target.extend(items if isinstance(items, list) else [items])


def _delete(state, path):
    if not path:
        return
    parent = _resolve(state, path[:-1])
    key = path[-1]
    if isinstance(parent, dict):
        parent.pop(key, None)
    elif isinstance(parent, list) and isinstance(key, int) and 0 <= key < len(parent):
        del parent[key]


def replay_jsonl(path: Path) -> dict:
    state = None
    for rec in iter_jsonl(path):
        kind = rec.get("kind")
        if kind == 0:
            state = rec.get("v")
        elif state is None:
            continue
        elif kind == 1:
            _set(state, rec.get("k") or [], rec.get("v"))
        elif kind == 2:
            _push(state, rec.get("k") or [], rec.get("v") or [], rec.get("i"))
        elif kind == 3:
            _delete(state, rec.get("k") or [])
    return state if isinstance(state, dict) else {}


# ---- 本文の取り出し ----------------------------------------------------------
def _msg_value(v) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return v.get("value") if isinstance(v.get("value"), str) else ""
    return ""


def request_text(req: dict) -> str:
    m = req.get("message")
    if isinstance(m, str):
        return m
    if isinstance(m, dict):
        if isinstance(m.get("text"), str) and m["text"].strip():
            return m["text"]
        parts = m.get("parts")
        if isinstance(parts, list):
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    return ""


def response_text(resp, include_tool_use: bool) -> str:
    if isinstance(resp, dict):
        resp = resp.get("value") or []
    if not isinstance(resp, list):
        return ""
    buf = ""
    for p in resp:
        if isinstance(p, str):
            buf += p
            continue
        if not isinstance(p, dict):
            continue
        kind = p.get("kind")
        if kind in (None, "", "markdownContent"):
            v = p.get("value") if isinstance(p.get("value"), str) else _msg_value(p.get("content"))
            buf += v or ""
        elif kind == "toolInvocationSerialized" and include_tool_use:
            msg = _msg_value(p.get("pastTenseMessage")) or _msg_value(p.get("invocationMessage"))
            if msg:
                buf += f"\n[tool] {msg.strip()}\n"
    return buf.strip()


# ---- セッション化 ------------------------------------------------------------
def _folder_of(workspace_json: Path) -> str:
    try:
        d = json.loads(workspace_json.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    val = d.get("folder") or d.get("workspace") or ""
    if not isinstance(val, str) or not val:
        return ""
    u = urlparse(val)
    if u.scheme != "file":
        return val
    p = unquote(u.path)
    if re.match(r"^/[A-Za-z]:", p):
        p = p[1:]
    return p


def parse_file(path: Path, cfg) -> ParsedSession | None:
    if path.suffix == ".jsonl":
        state = replay_jsonl(path)
    else:
        try:
            state = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
    if not isinstance(state, dict):
        return None
    inc_tool = cfg["parse"]["include_tool_use"]
    msgs: list[Msg] = []
    for req in state.get("requests") or []:
        if not isinstance(req, dict):
            continue
        ts = iso(req.get("timestamp"))
        u = request_text(req).strip()
        if u:
            msgs.append(Msg("user", ts, u))
        a = response_text(req.get("response"), inc_tool)
        if a:
            msgs.append(Msg("assistant", ts, a))
    if not msgs:
        return None
    title = state.get("customTitle") or first_line(next((m.text for m in msgs if m.role == "user"), ""))
    cwd = ""
    if path.parent.name == "chatSessions":
        cwd = _folder_of(path.parent.parent / "workspace.json")
    return ParsedSession(
        session_id=str(state.get("sessionId") or path.stem),
        tool=TOOL,
        title=title or "",
        cwd=cwd,
        started_at=iso(state.get("creationDate")) or next((m.ts for m in msgs if m.ts), None),
        last_at=iso(state.get("lastMessageDate")) or next((m.ts for m in reversed(msgs) if m.ts), None),
        source_path=str(path),
        messages=msgs,
    )


def _session_files(root: Path):
    """root 配下の chatSessions/*.json(l) を列挙。同じ ID なら .jsonl を優先。"""
    dirs = []
    if root.name == "emptyWindowChatSessions":
        dirs.append(root)
    elif root.is_dir():
        for ws in root.iterdir():
            if not ws.is_dir():
                continue
            for sub in ("chatSessions", "GitHub.copilot-chat/chatSessions", "github.copilot-chat/chatSessions"):
                d = ws / sub
                if d.is_dir():
                    dirs.append(d)
    for d in dirs:
        chosen: dict[str, Path] = {}
        for f in sorted(d.iterdir()):
            if f.suffix not in (".json", ".jsonl") or not f.is_file():
                continue
            if f.stem not in chosen or f.suffix == ".jsonl":
                chosen[f.stem] = f
        for f in chosen.values():
            yield f


def discover(cfg):
    seen = set()
    for root in cfg.source("copilot")["paths"]:
        if not root.is_dir():
            continue
        for f in _session_files(root):
            if str(f) in seen:
                continue
            seen.add(str(f))
            try:
                if f.stat().st_size == 0:
                    continue
            except OSError:
                continue
            yield Item(str(f), file_sig(f), lambda f=f: parse_file(f, cfg))
