"""让新增诊断记录与既有本机调查共用位置，独立连接保证事务边界清楚。"""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
from typing import Iterator


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    root = Path(os.getenv("DEVSENTINEL_DATA_DIR") or Path.home() / ".devsentinel")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "investigations.sqlite3", timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db
