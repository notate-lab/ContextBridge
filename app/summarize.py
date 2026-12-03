"""検索結果から要点の文だけを抜き出す（e5 による抽出型要約。LLM は使わない）。"""
from __future__ import annotations

import re

from . import embed, search
from .queries import TOOL_LABEL

SENTINEL = "[[contextbridge-output]]"
_TAIL = re.compile(r"(次のとおり|以下のとおり|次の通り|以下の通り|次の手順|次のようになります)[です。:：]*$")


def split_sentences(text: str) -> list[str]:
    text = re.sub(r"```.*?```", "\n", text or "", flags=re.S)
    out = []
    for line in text.split("\n"):
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("|"):
            continue
        if re.fullmatch(r"[-=*_ ]{3,}", line):
            continue
        line = re.sub(r"^([-*・•]\s+|\d+[.)]\s+)", "", line).replace("**", "")
        for s in re.split(r"(?<=[。！？!?])|(?<=[.])\s+", line):
            s = s.strip()
            if len(s) < 8 or _TAIL.search(s):
                continue
            if s.endswith(("：", ":")) and len(s) < 40:
                continue
            out.append(s)
    return out


def _tri(s: str) -> set:
    s = re.sub(r"\s+", "", s.lower())
    return {s[i : i + 3] for i in range(max(1, len(s) - 2))}


def _lex_sim(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def extract_points(cfg, query: str, hits: list[dict], prov) -> list[tuple[float, str]]:
    sc = cfg["summarize"]
    k = int(sc["sentences_per_session"])
    lam = float(sc["mmr_lambda"])
    min_pt = float(sc["min_point_score"])
    maxc = int(sc["max_sentence_chars"])
    floor = float(cfg["embedding"].get("score_floor", 0.70))
    sents: list[str] = []
    for h in sorted(hits[:6], key=lambda h: h["message_id"]):
        for s in split_sentences(h["text"]):
            if s not in sents:
                sents.append(s)
    sents = sents[:80]
    if not sents:
        return []
    if prov is not None:
        qv = prov.encode([query], "query")[0]
        vs = prov.encode(sents, "passage")
        rel = [embed.calibrate(_dot(qv, v), floor) for v in vs]
        sim = lambda i, j: _dot(vs[i], vs[j])
    else:
        qt = _tri(query)
        ts = [_tri(s) for s in sents]
        rel = [len(qt & t) / len(qt) if qt else 0.0 for t in ts]
        sim = lambda i, j: _lex_sim(ts[i], ts[j])
    chosen: list[int] = []
    while len(chosen) < min(k, len(sents)):
        best, best_v = None, -9.0
        for i in range(len(sents)):
            if i in chosen:
                continue
            red = max((sim(i, j) for j in chosen), default=0.0)
            v = lam * rel[i] - (1 - lam) * red
            if v > best_v:
                best, best_v = i, v
        if best is None or (chosen and rel[best] < min_pt):
            break
        chosen.append(best)
    out = []
    for i in sorted(chosen):
        s = sents[i]
        if len(s) > maxc:
            s = s[:maxc] + "[...]"
        out.append((rel[i], s))
    return out


def _block(idx: int, s: dict, points: list[tuple[float, str]], origin: str) -> str:
    label = TOOL_LABEL.get(s["tool"], s["tool"])
    last_ts = max((h["ts"] or "" for h in s["hits"]), default="") or (s["last_at"] or "")
    title = s["title"] or "(無題)"
    head = f"[S{idx}] {label} | {last_ts[:10]} | 「{title}」 | ID: {s['short_id']} | 関連度 {s['score']:.2f}"
    if s["origin"] != origin:
        head += f" | PC: {s['origin']}"
    return head + "\n" + "\n".join(f"・{t}" for _sc, t in points)


def build_ctx(cfg, conn, query: str, max_sessions: int = 5, min_score: float = 0.0,
              max_chars: int | None = None, **flt):
    """(表示用テキスト, セッション一覧) を返す。"""
    hits = search.search(cfg, conn, query, limit=max_sessions * 6, **flt)
    sessions = [g for g in search.group_sessions(hits) if g["score"] >= min_score][:max_sessions]
    if not sessions:
        return "", []
    method = cfg["summarize"]["method"]
    prov = embed.get_provider(cfg, quiet=True) if method == "e5_extract" else None
    blocks, used, total = [], [], 0
    for g in sessions:
        if method == "e5_extract":
            points = extract_points(cfg, query, g["hits"], prov)
        else:
            points = []
        if not points:  # 抜き出せない・method=none のときは、ヒットした本文の抜粋
            top = max(g["hits"], key=lambda h: h["score"])
            body = re.sub(r"\s+", " ", top["text"]).strip()
            points = [(top["score"], body[:200] + ("[...]" if len(body) > 200 else ""))]
        block = _block(len(blocks) + 1, g, points, cfg.origin)
        if max_chars and blocks and total + len(block) > max_chars:
            break
        blocks.append(block)
        used.append(g)
        total += len(block)
    return "\n\n".join(blocks), used
