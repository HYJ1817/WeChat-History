"""Account-scoped canonical-message/audio associations, never media recovery."""
from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

from wechat_context_exporter.sources.base import sqlite_read_only_uri

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def require_digest(value):
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ValueError("invalid content fingerprint")
    return value


class TranscriptIndex:
    def __init__(self, root: Path, account_id: str):
        namespace = hashlib.sha256(account_id.encode("utf-8")).hexdigest()
        self.path = root / "message-index" / f"{namespace}.sqlite3"

    def revision(self) -> str:
        if not self.path.exists():
            return ""
        with closing(sqlite3.connect(sqlite_read_only_uri(self.path), uri=True, timeout=1)) as connection:
            row = connection.execute("SELECT value FROM meta WHERE key='revision'").fetchone()
            return row[0] if row else ""

    def fingerprint(self, row_key: str) -> str | None:
        require_digest(row_key)
        if not self.path.exists():
            return None
        with closing(sqlite3.connect(sqlite_read_only_uri(self.path), uri=True, timeout=1)) as connection:
            row = connection.execute("SELECT audio FROM messages WHERE identity=?", (row_key,)).fetchone()
        return require_digest(row[0]) if row else None

    def bind(self, row_key: str, audio_fingerprint: str) -> None:
        require_digest(row_key)
        require_digest(audio_fingerprint)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=2)) as connection, connection:
            connection.execute("CREATE TABLE IF NOT EXISTS messages (identity TEXT PRIMARY KEY, audio TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            old = connection.execute("SELECT audio FROM messages WHERE identity=?", (row_key,)).fetchone()
            if old and old[0] == audio_fingerprint:
                return
            connection.execute("INSERT OR REPLACE INTO messages VALUES (?, ?)", (row_key, audio_fingerprint))
            connection.execute("INSERT OR REPLACE INTO meta VALUES ('revision', ?)", (secrets.token_hex(16),))


class TranscriptGenerations(dict):
    """DB snapshot mapping with an explicitly selected transcript version."""
    def __init__(self, snapshots=(), *, transcript_revision=None):
        super().__init__(snapshots)
        self.transcript_revision = transcript_revision
