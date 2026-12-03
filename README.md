# ContextBridge

Claude Code・Cowork・GitHub Copilot の会話ログを SQLite に集め、MCP で参照する仕組みです。
詳しくは `docs/manual.html` を開いてください。

```powershell
python bridgectl.py info
python bridgectl.py ingest
python bridgectl.py mcp-config              # MCP 登録用のコマンドを表示
python bridgectl.py install-integrations    # /ctx とフックを設置
powershell -ExecutionPolicy Bypass -File scripts\install-autorun.ps1
```

テスト: `python -m unittest discover -s tests`
