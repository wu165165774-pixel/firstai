"""SQLite helpers that mirror connection context semantics and always close."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


@contextmanager
def sqlite_connection(database: str | Path, **kwargs: Any) -> Iterator[sqlite3.Connection]:
    """Commit successful test transactions and always release the file handle."""
    connection = sqlite3.connect(database, **kwargs)
    try:
        yield connection
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()
    finally:
        connection.close()
