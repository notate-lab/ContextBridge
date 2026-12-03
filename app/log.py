"""auto.log（1MB で auto.log.1 に切り替え）。stdout には出さない。"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

_DONE = False


def setup(cfg, to_stderr: bool = False) -> logging.Logger:
    global _DONE
    lg = logging.getLogger("contextbridge")
    if _DONE:
        return lg
    lg.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    try:
        d = cfg.log_dir()
        d.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(
            d / "auto.log", maxBytes=1_000_000, backupCount=1, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        lg.addHandler(fh)
    except OSError:
        pass
    if to_stderr:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        lg.addHandler(sh)
    _DONE = True
    return lg
