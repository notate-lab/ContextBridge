"""パーサー共通の型と補助関数。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterator, List, Optional


@dataclass
class Msg:
    role: str
    ts: Optional[str]
    text: str


@dataclass
class ParsedSession:
    session_id: str
    tool: str
    title: str = ""
    cwd: str = ""
    started_at: Optional[str] = None
    last_at: Optional[str] = None
    source_path: str = ""
    messages: List[Msg] = field(default_factory=list)


@dataclass
class Item:
    key: str
    sig: str
    load: Callable[[], Optional[ParsedSession]]


def _fmt(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def iso(v) -> Optional[str]:
    """エポック秒/ミリ秒・ISO 文字列を UTC の ISO 形式にそろえる。"""
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        if v > 1e11:
            v = v / 1000.0
        try:
            return _fmt(datetime.fromtimestamp(v, tz=timezone.utc))
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(v, str):
        s = v.strip()
        if re.fullmatch(r"\d{10,13}", s):
            return iso(int(s))
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            return _fmt(d)
        except ValueError:
            return s
    return None


def iter_jsonl(path) -> Iterator[dict]:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj


def file_sig(*paths) -> str:
    parts = []
    for p in paths:
        try:
            st = p.stat()
            parts.append(f"{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            parts.append("-")
    return "|".join(parts)


def first_line(text: str, n: int = 80) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:n]
    return ""
