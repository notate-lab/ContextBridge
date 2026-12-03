"""config.json の読み込みと、環境変数・パスの展開。"""
from __future__ import annotations

import copy
import json
import os
import platform
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "system_name": "ContextBridge",
    "system_id": "contextbridge",
    "db_path": "%LOCALAPPDATA%\\ContextBridge\\logs.db",
    "log_dir": "%LOCALAPPDATA%\\ContextBridge",
    "origin": "",
    "auto_ingest_minutes": 10,
    "max_message_chars": 20000,
    "parse": {"include_tool_use": True, "include_subagents": False},
    "sources": {
        "claude_code": {
            "enabled": True,
            "paths": ["%USERPROFILE%\\.claude\\projects"],
        },
        "cowork": {
            "enabled": True,
            "paths": [
                "%LOCALAPPDATA%\\Claude-3p\\local-agent-mode-sessions",
                "%APPDATA%\\Claude\\local-agent-mode-sessions",
            ],
        },
        "copilot": {
            "enabled": True,
            "paths": [
                "%APPDATA%\\Code\\User\\workspaceStorage",
                "%APPDATA%\\Code - Insiders\\User\\workspaceStorage",
                "%APPDATA%\\Code\\User\\globalStorage\\emptyWindowChatSessions",
            ],
        },
    },
    "sharing": {"default_scope": "private", "rules": []},
    "sync": {"shared_dir": "shared", "export_scopes": ["team"]},
    "embedding": {
        "enabled": True,
        "provider": "onnx_meanpool",
        "model_id": "multilingual-e5-small-int8",
        "model_dir": "%OneDrive%\\tokencat-guard\\model\\e5",
        "query_prefix": "query: ",
        "passage_prefix": "passage: ",
        "score_floor": 0.70,
    },
    "auto_context": {
        "enabled": True,
        "min_score": 0.68,
        "max_items": 4,
        "max_total_chars": 1800,
        "min_prompt_chars": 12,
    },
    "summarize": {
        "display": "e5",
        "method": "e5_extract",
        "sentences_per_session": 3,
        "mmr_lambda": 0.7,
        "min_point_score": 0.3,
        "max_sentence_chars": 140,
    },
}

_FALLBACK_ENV = {
    "LOCALAPPDATA": str(Path.home() / ".local" / "share"),
    "APPDATA": str(Path.home() / ".config"),
    "USERPROFILE": str(Path.home()),
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def expand(s: str) -> str:
    """%VAR% と ~ を展開する（Windows 以外でも動く）。"""
    if not isinstance(s, str):
        return s

    def repl(m):
        name = m.group(1)
        for key in (name, name.upper()):
            if key in os.environ:
                return os.environ[key]
        return _FALLBACK_ENV.get(name.upper(), m.group(0))

    s = re.sub(r"%([A-Za-z0-9_()]+)%", repl, s)
    s = os.path.expanduser(s)
    if os.sep == "/":
        s = s.replace("\\", "/")
    return s


class Config:
    def __init__(self, data: dict, path: Path | None = None):
        self.data = _deep_merge(DEFAULTS, data)
        self.path = path

    def __getitem__(self, k):
        return self.data[k]

    def get(self, k, default=None):
        return self.data.get(k, default)

    @property
    def origin(self) -> str:
        return self.data.get("origin") or platform.node() or "pc"

    def db_path(self) -> Path:
        return Path(expand(self.data["db_path"]))

    def log_dir(self) -> Path:
        return Path(expand(self.data["log_dir"]))

    def shared_dir(self) -> Path:
        p = Path(expand(self.data["sync"]["shared_dir"]))
        return p if p.is_absolute() else ROOT / p

    def source(self, name: str) -> dict:
        s = self.data["sources"].get(name, {})
        return {
            "enabled": bool(s.get("enabled", True)),
            "paths": [Path(expand(x)) for x in s.get("paths", [])],
        }

    def scope_for(self, cwd: str | None) -> str:
        sh = self.data["sharing"]
        c = (cwd or "").replace("\\", "/").lower()
        for r in sh.get("rules", []):
            m = (r.get("match_cwd") or "").replace("\\", "/").lower()
            if m and m in c:
                return r.get("scope", "private")
        return sh.get("default_scope", "private")


def load(path: str | os.PathLike | None = None) -> Config:
    p = Path(path or os.environ.get("CONTEXTBRIDGE_CONFIG") or ROOT / "config.json")
    data = {}
    if p.exists():
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    return Config(data, p)
