# ContextBridge

A system that collects conversation logs from Claude Code, Cowork, and GitHub Copilot into SQLite and makes them accessible via MCP.
For more details, open `docs/manual.html`.

```powershell
python bridgectl.py info
python bridgectl.py ingest
python bridgectl.py mcp-config              # Display the command for MCP registration
python bridgectl.py install-integrations    # Install /ctx and hooks
powershell -ExecutionPolicy Bypass -File scripts\install-autorun.ps1
```

Testing: `python -m unittest discover -s tests`
