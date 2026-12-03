from . import claude_code, copilot, cowork

# (config のキー, ツール名, モジュール)
REGISTRY = [
    ("claude_code", claude_code.TOOL, claude_code),
    ("cowork", cowork.TOOL, cowork),
    ("copilot", copilot.TOOL, copilot),
]
