"""Source-scoped local favorites/notes. Message identities are worker-derived."""
from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class LibraryError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _invalid():
    return LibraryError("INVALID_ARGUMENT", "收藏、标签或备注参数无效或超过长度上限。")


class LibraryStore:
    def __init__(self, path: Path, namespace: str):
        self.path, self.namespace = Path(path), namespace

    @staticmethod
    def validate(favorite, tags, note):
        if (type(favorite) is not bool or not isinstance(tags, list) or len(tags) > 20
                or not isinstance(note, str) or len(note) > 4000 or "\0" in note
                or any(not isinstance(tag, str) or not tag.strip() or len(tag) > 40
                       or any(ord(c) < 32 for c in tag) for tag in tags)):
            raise _invalid()
        try:
            note.encode("utf-8")
            for tag in tags:
                tag.encode("utf-8")
        except UnicodeError:
            raise _invalid() from None
        return list(dict.fromkeys(tag.strip() for tag in tags))

    def get(self, key):
        if not self.path.exists():
            return self.empty(key)
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            row = db.execute("SELECT data FROM annotations WHERE namespace=? AND identity=?",
                             (self.namespace, key)).fetchone()
        return json.loads(row[0]) if row else self.empty(key)

    @staticmethod
    def empty(key):
        return {"entryId": key, "favorite": False, "tags": [], "note": "", "revision": None}

    def save(self, key, conversation, message, *, favorite, tags, note, expected_revision):
        tags = self.validate(favorite, tags, note)
        if (not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key)
                or expected_revision is not None and (not isinstance(expected_revision, str) or len(expected_revision) > 64)):
            raise _invalid()
        result = {"entryId": key, "favorite": favorite, "tags": tags, "note": note,
                  "revision": secrets.token_hex(16),
                  "conversation": {field: str(conversation[field])[:512 if field == "id" else 256]
                                   for field in ("id", "title", "kind")},
                  "message": {field: str(message.get(field, ""))[:512 if field == "id" else 256]
                              for field in ("id", "sender", "timestamp", "content", "kind")},
                  "updatedAt": datetime.now(timezone.utc).isoformat()}
        if result["message"]["kind"] == "voice":
            result["message"]["content"] = "[语音消息]"
        encoded = json.dumps(result, ensure_ascii=False)
        searchable = "\n".join([*tags, note, conversation["title"], *result["message"].values()]).casefold()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS annotations (namespace TEXT NOT NULL, identity TEXT NOT NULL, "
                       "revision TEXT NOT NULL, data TEXT NOT NULL, searchable TEXT NOT NULL, "
                       "active INTEGER NOT NULL, favorite INTEGER NOT NULL, updated TEXT NOT NULL, "
                       "PRIMARY KEY(namespace,identity))")
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT revision FROM annotations WHERE namespace=? AND identity=?",
                             (self.namespace, key)).fetchone()
            if (old[0] if old else None) != expected_revision:
                raise LibraryError("LIBRARY_CONFLICT", "这条收藏或备注已被其他窗口修改，请重新打开后再保存。")
            db.execute("INSERT OR REPLACE INTO annotations VALUES (?,?,?,?,?,?,?,?)",
                       (self.namespace, key, result["revision"], encoded, searchable,
                        int(favorite or bool(tags) or bool(note.strip())), int(favorite), result["updatedAt"]))
        return result

    def list(self, *, query="", offset=0, limit=50, favorites_only=False):
        if (not isinstance(query, str) or len(query) > 200 or type(offset) is not int or offset < 0
                or type(limit) is not int or not 1 <= limit <= 50 or type(favorites_only) is not bool):
            raise _invalid()
        if not self.path.exists():
            return {"items": [], "total": 0, "nextOffset": None}
        where = "namespace=? AND active=1 AND instr(searchable,?)>0" + (" AND favorite=1" if favorites_only else "")
        args = (self.namespace, query.casefold())
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            total = db.execute("SELECT count(*) FROM annotations WHERE " + where, args).fetchone()[0]
            rows = db.execute("SELECT data FROM annotations WHERE " + where +
                              " ORDER BY updated DESC, identity LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        end = offset + len(rows)
        return {"items": [json.loads(row[0]) for row in rows], "total": total,
                "nextOffset": end if end < total else None}
