#!/usr/bin/env python3
"""ContextBridge の CLI と MCP サーバーの入口。"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app import config as cfgmod  # noqa: E402
from app import db, embed, ingest, queries, search, summarize  # noqa: E402
from app import log as logmod  # noqa: E402
from app.ingest import SENTINEL  # noqa: E402
from app.sync import sync as run_sync  # noqa: E402


def _out(*a):
    print(*a)


def cmd_ingest(cfg, args):
    st = ingest.ingest(cfg, force=args.force, log=lambda m: print(m, file=sys.stderr))
    _out(json.dumps(st, ensure_ascii=False))


def cmd_embed(cfg, args):
    conn = db.connect(cfg)
    n = embed.embed_pending(cfg, conn, log=lambda m: print(m, file=sys.stderr))
    _out(f"埋め込み: {n} 件")


def cmd_search(cfg, args):
    conn = db.connect(cfg)
    flt = {k: getattr(args, k) for k in ("tool", "origin", "since", "until", "cwd") if getattr(args, k, None)}
    hits = search.search(cfg, conn, " ".join(args.query), limit=args.limit, **flt)
    if not hits:
        _out("該当なし")
        return
    for h in hits:
        label = queries.TOOL_LABEL.get(h["tool"], h["tool"])
        _out(f"{h['short_id']} | {label} | {(h['ts'] or '')[:16]} | {h['title']} | 関連度 {h['score']:.2f}")
        _out("   " + " ".join(h["text"].split())[:160])


def cmd_sessions(cfg, args):
    conn = db.connect(cfg)
    for r in queries.list_sessions(conn, tool=args.tool, origin=args.origin, limit=args.limit):
        _out(queries.fmt_session_line(r))


def cmd_show(cfg, args):
    conn = db.connect(cfg)
    try:
        _out(queries.render_session(conn, args.session_id, args.offset, args.limit))
    except KeyError as e:
        _out(str(e.args[0]))
        sys.exit(1)


def cmd_stats(cfg, args):
    conn = db.connect(cfg)
    _out(queries.render_stats(queries.stats(conn, cfg)))


def cmd_scope(cfg, args):
    if args.scope not in ("private", "team"):
        _out("scope は private か team です。")
        sys.exit(1)
    conn = db.connect(cfg)
    try:
        s = queries.resolve_session(conn, args.session_id)
    except KeyError as e:
        _out(str(e.args[0]))
        sys.exit(1)
    conn.execute("UPDATE sessions SET scope=?, scope_locked=1 WHERE session_id=?", (args.scope, s["session_id"]))
    _out(f"{s['short_id']}: scope = {args.scope}")


def cmd_sync(cfg, args):
    conn = db.connect(cfg)
    _out(json.dumps(run_sync(cfg, conn, log=lambda m: print(m, file=sys.stderr)), ensure_ascii=False))


def cmd_info(cfg, args):
    conn = db.connect(cfg)
    e = cfg["embedding"]
    _out(f"名称      : {cfg['system_name']} ({cfg['system_id']})")
    _out(f"設定      : {cfg.path}")
    _out(f"DB        : {cfg.db_path()}")
    _out(f"origin    : {cfg.origin}")
    _out(f"共有フォルダ: {cfg.shared_dir()}")
    _out(f"FTS5      : {'trigram' if db.has_fts(conn) else '使えません（部分一致のみ）'}")
    _out(f"embedding : {e['provider']} / {e['model_id']} / enabled={e['enabled']}")


def cmd_auto(cfg, args):
    lg = logmod.setup(cfg)
    try:
        conn = db.connect(cfg)
        st = ingest.ingest(cfg, conn=conn, log=lg.warning)
        n = embed.embed_pending(cfg, conn, max_seconds=600)
        sy = run_sync(cfg, conn, log=lg.warning)
        lg.info("auto ingest=%s embed=%s sync=%s", st, n, sy)
    except Exception as e:
        lg.error("auto 失敗: %s", e)
        sys.exit(1)


def cmd_ctx(cfg, args):
    conn = db.connect(cfg)
    q = " ".join(args.query).strip()
    if not q:
        _out("探したい内容を指定してください。")
        return
    text, sessions = summarize.build_ctx(cfg, conn, q, max_sessions=args.limit)
    if args.for_llm:
        _out(SENTINEL)
        if not sessions:
            _out("【指示】該当する過去ログはありませんでした。そのことだけを伝えてください。")
            return
        if cfg["summarize"]["display"] == "llm":
            _out("【指示】以下の抜き出し結果を素材にして、要点を箇条書きでまとめ、最後に該当セッションの表（番号・ツール・日付・タイトル・ID）を付けてください。")
        else:
            _out("【指示】以下の検索結果を、要約や言い換えをせず、そのまま表示してください。")
        _out("")
    elif not sessions:
        _out("該当なし")
        return
    _out(text)


def cmd_mcp(cfg, args):
    from app import mcp_server

    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    mcp_server.serve(cfg)


def cmd_hook(cfg, args):
    from app import hook

    try:
        text = sys.stdin.buffer.read().decode("utf-8", "replace")
        res = hook.run(cfg, text)
    except Exception:
        return  # 何も出さない
    if res:
        sys.stdout.buffer.write(res.encode("utf-8"))
        sys.stdout.buffer.flush()


# ---- 連携ファイルの設置 ------------------------------------------------------
def _fill(text: str, py: str, bridge: str) -> str:
    return text.replace("{{PYTHON}}", py).replace("{{BRIDGECTL}}", bridge)


def build_cowork_skill() -> Path:
    src = ROOT / "integrations" / "cowork" / "ctx" / "SKILL.md"
    dst = ROOT / "integrations" / "cowork" / "ctx.skill"
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(src, "ctx/SKILL.md")
    return dst


def cmd_install(cfg, args):
    py = args.python or sys.executable
    bridge = str(ROOT / "bridgectl.py")
    import os

    home = Path(os.path.expanduser("~"))
    appdata = Path(cfgmod.expand("%APPDATA%"))
    targets = args.targets or ["claude-code", "copilot", "cowork"]
    if "claude-code" in targets:
        cmd_dir = home / ".claude" / "commands"
        cmd_dir.mkdir(parents=True, exist_ok=True)
        tpl = (ROOT / "integrations" / "claude-code" / "ctx.md").read_text(encoding="utf-8")
        bridge_fs = bridge.replace("\\", "/")
        (cmd_dir / "ctx.md").write_text(_fill(tpl, "python", bridge_fs), encoding="utf-8")
        _out(f"設置: {cmd_dir / 'ctx.md'}")
        settings = home / ".claude" / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8-sig")) if settings.exists() else {}
        if settings.exists() and not (settings.with_suffix(".json.bak")).exists():
            settings.with_suffix(".json.bak").write_text(settings.read_text(encoding="utf-8-sig"), encoding="utf-8")
        command = f'"{py}" "{bridge}" hook'
        groups = data.setdefault("hooks", {}).setdefault("UserPromptSubmit", [])
        done = False
        for g in groups:
            for h in g.get("hooks", []):
                if "bridgectl.py" in h.get("command", "") and h.get("command", "").rstrip().endswith("hook"):
                    h["command"] = command
                    done = True
        if not done:
            groups.append({"hooks": [{"type": "command", "command": command}]})
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        _out(f"フック登録: {settings}")
    if "copilot" in targets:
        pdir = appdata / "Code" / "User" / "prompts"
        pdir.mkdir(parents=True, exist_ok=True)
        tpl = (ROOT / "integrations" / "copilot" / "ctx.prompt.md").read_text(encoding="utf-8")
        (pdir / "ctx.prompt.md").write_text(_fill(tpl, py, bridge), encoding="utf-8")
        _out(f"設置: {pdir / 'ctx.prompt.md'}")
    if "cowork" in targets:
        _out(f"Cowork 用スキル: {build_cowork_skill()}（Claude アプリの「設定 → 機能 → スキル」でアップロード）")


def cmd_mcp_config(cfg, args):
    py = args.python or sys.executable
    bridge = str(ROOT / "bridgectl.py")
    sid = cfg["system_id"]
    _out("# Claude Code")
    _out(f'claude mcp add --scope user {sid} -- "{py}" "{bridge}" mcp')
    _out("\n# Claude Cowork（claude_desktop_config.json の mcpServers に追加）")
    _out(json.dumps({"mcpServers": {sid: {"command": py, "args": [bridge, "mcp"]}}}, ensure_ascii=False, indent=2))
    _out("\n# GitHub Copilot（mcp.json の servers に追加）")
    _out(json.dumps({"servers": {sid: {"type": "stdio", "command": py, "args": [bridge, "mcp"]}}}, ensure_ascii=False, indent=2))


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="bridgectl", description="ContextBridge")
    ap.add_argument("--config", help="config.json のパス")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ingest", help="差分の取り込み"); p.add_argument("--force", action="store_true"); p.set_defaults(fn=cmd_ingest)
    p = sub.add_parser("embed", help="ベクトルの作成（差分）"); p.set_defaults(fn=cmd_embed)
    p = sub.add_parser("search", help="全文検索")
    p.add_argument("query", nargs="+"); p.add_argument("--limit", type=int, default=10)
    for k in ("tool", "origin", "since", "until", "cwd"):
        p.add_argument(f"--{k}")
    p.set_defaults(fn=cmd_search)
    p = sub.add_parser("sessions", help="セッションの一覧")
    p.add_argument("--tool"); p.add_argument("--origin"); p.add_argument("--limit", type=int, default=20); p.set_defaults(fn=cmd_sessions)
    p = sub.add_parser("show", help="セッションの表示")
    p.add_argument("session_id"); p.add_argument("--offset", type=int, default=0); p.add_argument("--limit", type=int, default=50); p.set_defaults(fn=cmd_show)
    p = sub.add_parser("stats", help="件数"); p.set_defaults(fn=cmd_stats)
    p = sub.add_parser("scope", help="共有範囲の設定 (private/team)"); p.add_argument("session_id"); p.add_argument("scope"); p.set_defaults(fn=cmd_scope)
    p = sub.add_parser("sync", help="別 DB との連携（export → import）"); p.set_defaults(fn=cmd_sync)
    p = sub.add_parser("info", help="名称・DB のパス・origin"); p.set_defaults(fn=cmd_info)
    p = sub.add_parser("auto", help="取り込み + 埋め込み + 同期（自動実行タスク用）"); p.set_defaults(fn=cmd_auto)
    p = sub.add_parser("ctx", help="関連ログの要点を表示")
    p.add_argument("query", nargs="*"); p.add_argument("--limit", type=int, default=5); p.add_argument("--for-llm", action="store_true"); p.set_defaults(fn=cmd_ctx)
    p = sub.add_parser("mcp", help="MCP サーバー (stdio)"); p.set_defaults(fn=cmd_mcp)
    p = sub.add_parser("hook", help="UserPromptSubmit フック"); p.set_defaults(fn=cmd_hook)
    p = sub.add_parser("install-integrations", help="/ctx とフックを設置")
    p.add_argument("targets", nargs="*", choices=["claude-code", "copilot", "cowork"]); p.add_argument("--python"); p.set_defaults(fn=cmd_install)
    p = sub.add_parser("mcp-config", help="MCP 登録用のコマンド・JSON を表示"); p.add_argument("--python"); p.set_defaults(fn=cmd_mcp_config)

    args = ap.parse_args(argv)
    cfg = cfgmod.load(args.config)
    args.fn(cfg, args)


if __name__ == "__main__":
    main()
