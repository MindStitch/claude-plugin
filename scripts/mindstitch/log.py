"""A quiet log in ``~/.mindstitch/logs/mindstitch.log``. Never raises, never prints.

Log metadata only (counts, paths, status codes): never code, messages or tokens.
"""

from __future__ import annotations

import contextlib
import os
import time

from mindstitch import store

MAX_BYTES = 1_000_000


def log(message: str, level: str = "INFO") -> None:
    with contextlib.suppress(Exception):
        path = store.ensure_dir(store.home() / "logs") / "mindstitch.log"
        with contextlib.suppress(OSError):
            if path.stat().st_size > MAX_BYTES:
                store.replace(path, path.with_name("mindstitch.log.1"))
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {level} [{os.getpid()}] {message}\n")


def error(message: str) -> None:
    log(message, "ERROR")
