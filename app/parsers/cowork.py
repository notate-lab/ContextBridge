"""Claude Cowork の local-agent-mode-sessions。

local_<id>.json（管理レコード）と、local_<id>/.claude/projects/*/<cliSessionId>.jsonl
（会話本体。Claude Code と同じ形式）を読む。見つからなければ audit.jsonl を使う。
"""
from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path

from . import claude_code
from .base import Item, ParsedSession, file_sig, iso

TOOL = "cowork"


def _find_transcript(sdir: Path, cli_id: str | None) -> Path | None:
    proj = sdir / ".claude" / "projects"
    cands = []
    if proj.is_dir():
        for d in proj.iterdir():
            if d.is_dir():
                for f in d.glob("*.jsonl"):
                    if not claude_code.is_subagent_file(f):
                        cands.append(f)
    if cands:
        if cli_id:
            for f in cands:
                if f.stem == cli_id:
                    return f
        return max(cands, key=lambda f: f.stat().st_size)
    audit = sdir / "audit.jsonl"
    return audit if audit.is_file() else None


def _load(meta_path: Path, meta: dict, cfg) -> ParsedSession | None:
    sid = meta.get("sessionId") or meta_path.stem
    sdir = meta_path.with_suffix("")
    tr = _find_transcript(sdir, meta.get("cliSessionId"))
    if tr is None:
        return None
    ps = claude_code.parse_file(tr, cfg, session_id=sid)
    if ps is None:
        return None
    ps.tool = TOOL
    ps.title = meta.get("title") or ps.title
    folders = meta.get("userSelectedFolders")
    if isinstance(folders, list) and folders and isinstance(folders[0], str):
        ps.cwd = folders[0]
    else:
        ps.cwd = meta.get("cwd") or ps.cwd
    ps.started_at = iso(meta.get("createdAt")) or ps.started_at
    ps.last_at = iso(meta.get("lastActivityAt")) or ps.last_at
    ps.source_path = str(meta_path)
    return ps


def discover(cfg):
    for root in cfg.source("cowork")["paths"]:
        if not root.is_dir():
            continue
        for dirpath, dirs, files in os.walk(root):
            # セッションの中身（local_* ディレクトリと隠しフォルダ）には入らない
            dirs[:] = [d for d in dirs if not d.startswith(".") and not fnmatch.fnmatch(d, "local_*")]
            for fn in files:
                if not (fn.startswith("local_") and fn.endswith(".json")):
                    continue
                mp = Path(dirpath) / fn
                try:
                    meta = json.loads(mp.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    continue
                if not isinstance(meta, dict):
                    continue
                sdir = mp.with_suffix("")
                tr = _find_transcript(sdir, meta.get("cliSessionId"))
                sig = file_sig(mp, tr) if tr else file_sig(mp)
                yield Item(str(mp), sig, lambda mp=mp, meta=meta: _load(mp, meta, cfg))
