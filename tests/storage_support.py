"""Real disposable SQLite recovery fixtures shared by workflow tests."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def leave_hot_journal(path: Path) -> None:
    """Crash a disposable transaction after spilling pages; retain real SQLite recovery."""
    subprocess.run(  # noqa: S603 - Fixed interpreter/script and disposable generated fixture path.
        [
            sys.executable,
            "-c",
            """
import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1])
connection.execute('PRAGMA cache_size=1')
connection.execute('BEGIN IMMEDIATE')
connection.execute('CREATE TABLE crash_spill (value BLOB)')
connection.executemany('INSERT INTO crash_spill VALUES (zeroblob(4096))', [()] * 64)
os._exit(0)
""",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )
    assert path.with_name(path.name + "-journal").is_file()
