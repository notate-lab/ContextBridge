"""合成ログで、取り込み・検索・同期・MCP・フックを一通り確認する。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config as cfgmod, db, embed, ingest, queries, search, summarize  # noqa: E402
from app.sync import sync as run_sync  # noqa: E402


def w(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def jl(*recs):
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n"


def cc_msg(t, uid, text, ts, sid="cc-sess-1", cwd="C:\\proj\\a", **kw):
    content = text if isinstance(text, (str, list)) else str(text)
    return {"type": t, "uuid": uid, "sessionId": sid, "cwd": cwd, "timestamp": ts,
            "message": {"role": t, "content": content}, **kw}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.t = t
        # Claude Code
        w(t / "cc" / "-proj-a" / "cc-sess-1.jsonl", jl(
            {"type": "ai-title", "aiTitle": "SSL 検査の不具合"},
            cc_msg("user", "u1", "Node.js で SELF_SIGNED_CERT_IN_CHAIN のエラーが出ます。原因を教えてください。", "2026-11-29T01:00:00.000Z"),
            cc_msg("assistant", "a1", [{"type": "text", "text": "エラーの原因は、社内ネットワークの SSL 検査です。プロキシが自己署名証明書を差し込んでいます。"}], "2026-11-29T01:00:05.000Z"),
            cc_msg("assistant", "a1", [{"type": "text", "text": "エラーの原因は、社内ネットワークの SSL 検査です。プロキシが自己署名証明書を差し込んでいます。NODE_EXTRA_CA_CERTS で社内 CA を指定してください。"}], "2026-11-29T01:00:06.000Z"),
            cc_msg("assistant", "a2", [{"type": "tool_use", "name": "Bash", "input": {"command": "echo hi", "description": "動作確認"}}], "2026-11-29T01:00:07.000Z"),
            cc_msg("user", "u2", [{"type": "tool_result", "content": "hi"}], "2026-11-29T01:00:08.000Z"),
            cc_msg("user", "u3", "メタ情報", "2026-11-29T01:00:09.000Z", isMeta=True),
            cc_msg("user", "u4", "ContextBridge の結果 [[contextbridge-output]] 自己ループ", "2026-11-29T01:00:10.000Z"),
        ))
        # サブエージェントは無視される
        w(t / "cc" / "-proj-a" / "agent-xyz.jsonl", jl(cc_msg("user", "s1", "サブエージェントの発言", "2026-11-29T01:01:00.000Z", sid="agent-xyz")))
        # Cowork
        base = t / "cw" / "org" / "acct"
        w(base / "local_abc.json", json.dumps({
            "sessionId": "local_abcdef12-0000-0000-0000-000000000000", "cliSessionId": "cli1",
            "cwd": "C:\\work", "createdAt": 1795000000000, "lastActivityAt": 1795000900000, "title": "スライダーとメーターの不具合"}))
        w(base / "local_abc" / ".claude" / "projects" / "-x" / "cli1.jsonl", jl(
            cc_msg("user", "c1", "Power Automate のフローで HTTP 401 が返ります。", "2026-11-29T02:00:00.000Z", sid="cli1"),
            cc_msg("assistant", "c2", [{"type": "text", "text": "401 は認証情報の期限切れが原因です。コネクションを作り直してください。"}], "2026-11-29T02:00:05.000Z", sid="cli1"),
        ))
        # Copilot（旧 .json）
        ws = t / "ws" / "hash1"
        w(ws / "workspace.json", json.dumps({"folder": "file:///c%3A/Users/me/proj"}))
        w(ws / "chatSessions" / "old1.json", json.dumps({
            "version": 3, "sessionId": "old1", "creationDate": 1795100000000,
            "requests": [{"message": {"text": "pandas で欠損値を埋める方法は？"}, "timestamp": 1795100001000,
                          "response": [{"value": "fillna を使います。"}, {"value": "平均値で埋める例です。"}]}]}))
        # Copilot（新 .jsonl の変更ログ）
        w(ws / "chatSessions" / "new1.jsonl", jl(
            {"kind": 0, "v": {"version": 3, "sessionId": "new1", "creationDate": 1795200000000, "requests": []}},
            {"kind": 2, "k": ["requests"], "v": [{"message": {"text": "ベクトル検索の閾値はどう決める？"}, "timestamp": 1795200001000, "response": []}]},
            {"kind": 1, "k": ["requests", 0, "response"], "v": [{"value": "コサイン類似度の分布を見て "}, {"value": "閾値を決めます。"}]},
        ))
        self.cfgdata = {
            "db_path": str(t / "data" / "logs.db"), "log_dir": str(t / "data"), "origin": "PC-A",
            "sources": {
                "claude_code": {"paths": [str(t / "cc")]},
                "cowork": {"paths": [str(t / "cw")]},
                "copilot": {"paths": [str(t / "ws")]},
            },
            "sync": {"shared_dir": str(t / "shared")},
            "embedding": {"provider": "hash_ngram", "model_id": "hash-test", "score_floor": 0.0},
            "auto_context": {"min_score": 0.0, "min_prompt_chars": 4},
        }
        self.cfg = cfgmod.Config(self.cfgdata)
        self.cfgfile = t / "config.json"
        self.cfgfile.write_text(json.dumps(self.cfgdata), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()


class TestCore(Base):
    def test_ingest_search(self):
        st = ingest.ingest(self.cfg)
        self.assertEqual(st["errors"], 0)
        conn = db.connect(self.cfg)
        s = queries.stats(conn, self.cfg)
        self.assertEqual(s["sessions"], 4)  # cc 1 + cowork 1 + copilot 2
        tools = {r["tool"] for r in s["by_tool"]}
        self.assertEqual(tools, {"claude-code", "cowork", "copilot"})
        # ストリーミング更新は最後の行、tool_result/meta/自己出力/サブエージェントは除外
        texts = [r["text"] for r in conn.execute("SELECT text FROM messages WHERE session_id='cc-sess-1' ORDER BY seq")]
        self.assertEqual(len(texts), 3)
        self.assertIn("NODE_EXTRA_CA_CERTS", texts[1])
        self.assertTrue(texts[2].startswith("[Bash]"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sessions WHERE session_id='agent-xyz'").fetchone()[0], 0)
        # Cowork の中身
        cw = conn.execute("SELECT * FROM sessions WHERE tool='cowork'").fetchone()
        self.assertEqual(cw["short_id"], "abcdef12")
        self.assertEqual(cw["title"], "スライダーとメーターの不具合")
        # Copilot の再生結果
        n1 = conn.execute("SELECT text FROM messages WHERE session_id='new1' AND role='assistant'").fetchone()[0]
        self.assertEqual(n1, "コサイン類似度の分布を見て 閾値を決めます。")
        cwd = conn.execute("SELECT cwd FROM sessions WHERE session_id='old1'").fetchone()[0]
        self.assertEqual(cwd, "c:/Users/me/proj")
        # 検索（3 文字以上 = FTS、2 文字以下 = 部分一致）
        h = search.search(self.cfg, conn, "SELF_SIGNED_CERT", limit=3)
        self.assertEqual(h[0]["session_id"], "cc-sess-1")
        h = search.search(self.cfg, conn, "認証情報の期限切れ", limit=3)
        self.assertEqual(h[0]["tool"], "cowork")
        h = search.search(self.cfg, conn, "401", limit=3)
        self.assertTrue(h and h[0]["tool"] == "cowork")
        h = search.search(self.cfg, conn, "欠損", limit=3)
        self.assertTrue(h and h[0]["session_id"] == "old1")
        # 絞り込み
        self.assertEqual(search.search(self.cfg, conn, "エラー", tool="copilot"), [])

    def test_incremental_and_scope(self):
        ingest.ingest(self.cfg)
        conn = db.connect(self.cfg)
        before = [r[0] for r in conn.execute("SELECT id FROM messages WHERE session_id='cc-sess-1' ORDER BY seq")]
        p = self.t / "cc" / "-proj-a" / "cc-sess-1.jsonl"
        with open(p, "a", encoding="utf-8") as f:
            f.write(jl(cc_msg("user", "u9", "追加の質問です。証明書のパスはどこに置きますか。", "2026-11-29T03:00:00.000Z")))
        st = ingest.ingest(self.cfg)
        self.assertEqual(st["new_messages"], 1)
        after = [r[0] for r in conn.execute("SELECT id FROM messages WHERE session_id='cc-sess-1' ORDER BY seq")]
        self.assertEqual(after[:3], before)  # 既存行の ID は変わらない
        self.assertEqual(ingest.ingest(self.cfg)["unchanged"], st["files"])
        conn.execute("UPDATE sessions SET scope='team', scope_locked=1 WHERE session_id='cc-sess-1'")
        with open(p, "a", encoding="utf-8") as f:
            f.write(jl(cc_msg("user", "u10", "もう一件、追加します。", "2026-11-29T04:00:00.000Z")))
        ingest.ingest(self.cfg)
        self.assertEqual(conn.execute("SELECT scope FROM sessions WHERE session_id='cc-sess-1'").fetchone()[0], "team")

    def test_embed_ctx(self):
        ingest.ingest(self.cfg)
        conn = db.connect(self.cfg)
        n = embed.embed_pending(self.cfg, conn)
        self.assertGreater(n, 5)
        self.assertEqual(embed.embed_pending(self.cfg, conn), 0)
        text, sessions = summarize.build_ctx(self.cfg, conn, "SSL 検査 エラー 原因", max_sessions=3)
        self.assertTrue(text.startswith("[S1] Claude Code | 2026-11-29 |"))
        self.assertIn("ID: cc-sess-", text)
        self.assertIn("・", text)

    def test_sync(self):
        ingest.ingest(self.cfg)
        conn = db.connect(self.cfg)
        conn.execute("UPDATE sessions SET scope='team', scope_locked=1 WHERE session_id='old1'")
        r = run_sync(self.cfg, conn)
        self.assertEqual(r["export"]["exported"], 1)
        self.assertFalse(run_sync(self.cfg, conn)["export"]["changed"])
        data_b = json.loads(json.dumps(self.cfgdata))
        data_b.update({"origin": "PC-B", "db_path": str(self.t / "b" / "logs.db"), "log_dir": str(self.t / "b")})
        data_b["sources"] = {k: {"enabled": False} for k in ("claude_code", "cowork", "copilot")}
        cfg_b = cfgmod.Config(data_b)
        conn_b = db.connect(cfg_b)
        r = run_sync(cfg_b, conn_b)
        self.assertEqual(r["import"]["sessions"], 1)
        h = search.search(cfg_b, conn_b, "fillna", limit=3)
        self.assertEqual(h[0]["origin"], "PC-A")
        # PC-A が private に戻すと PC-B からも消える
        conn.execute("UPDATE sessions SET scope='private' WHERE session_id='old1'")
        run_sync(self.cfg, conn)
        r = run_sync(cfg_b, conn_b)
        self.assertEqual(r["import"]["removed"], 1)
        self.assertEqual(conn_b.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)


class TestProcesses(Base):
    def run_cli(self, *args, stdin=None):
        env = dict(os.environ, CONTEXTBRIDGE_CONFIG=str(self.cfgfile), PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, str(ROOT / "bridgectl.py"), *args], input=stdin,
                              capture_output=True, env=env, timeout=60)

    def test_cli_and_mcp_and_hook(self):
        r = self.run_cli("ingest"); self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("embed"); self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("stats"); self.assertIn("4 件", r.stdout.decode())
        r = self.run_cli("show", "abcdef12"); self.assertIn("401", r.stdout.decode())
        r = self.run_cli("scope", "abcdef12", "team"); self.assertIn("team", r.stdout.decode())
        r = self.run_cli("ctx", "--for-llm", "認証情報の期限切れ")
        out = r.stdout.decode(); self.assertIn("[[contextbridge-output]]", out); self.assertIn("[S1] Cowork", out)
        # MCP
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search_logs", "arguments": {"query": "SELF_SIGNED_CERT_IN_CHAIN"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_session", "arguments": {"session_id": "abcdef12"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "log_stats", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 6, "method": "bogus"},
        ]
        r = self.run_cli("mcp", stdin=("\n".join(json.dumps(x) for x in reqs) + "\n").encode())
        lines = [json.loads(l) for l in r.stdout.decode("utf-8").splitlines() if l.strip()]
        by_id = {l["id"]: l for l in lines}
        self.assertEqual(len(lines), 6)  # 通知には返事しない
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual({t["name"] for t in by_id[2]["result"]["tools"]}, {"search_logs", "list_sessions", "get_session", "log_stats", "refresh_logs"})
        self.assertIn("Claude Code", by_id[3]["result"]["content"][0]["text"])
        self.assertIn("401", by_id[4]["result"]["content"][0]["text"])
        self.assertEqual(by_id[6]["error"]["code"], -32601)
        # フック
        payload = json.dumps({"prompt": "Node.js で自己署名証明書のエラーが出る件の原因を確認して", "session_id": "other"}).encode("utf-8")
        r = self.run_cli("hook", stdin=payload)
        out = json.loads(r.stdout.decode("utf-8"))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("[[contextbridge-output]]", ctx)
        # 短いプロンプト・スラッシュは何も出さない
        self.assertEqual(self.run_cli("hook", stdin=json.dumps({"prompt": "短い"}).encode()).stdout, b"")
        self.assertEqual(self.run_cli("hook", stdin=json.dumps({"prompt": "/ctx これは長いプロンプトです"}).encode("utf-8")).stdout, b"")
        # 現在のセッション自体は除外
        r = self.run_cli("hook", stdin=json.dumps({"prompt": "SELF_SIGNED_CERT_IN_CHAIN の原因", "session_id": "cc-sess-1"}).encode())
        self.assertNotIn("Claude Code |", r.stdout.decode("utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
