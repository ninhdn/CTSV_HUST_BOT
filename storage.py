"""SQLite persistent state store for CTSV HUST bot."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class StateStore:
    """Crash-safe SQLite store tracking seen items, fingerprints, and AId scan state."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self.conn:
            if str(self.db_path) != ":memory:":
                single_file = os.environ.get("CTSV_SINGLE_FILE_DB", "").strip().lower() in (
                    "1",
                    "true",
                    "yes",
                )
                mode = "DELETE" if single_file else "WAL"
                self.conn.execute(f"PRAGMA journal_mode={mode};")
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_items (
                    item_type TEXT NOT NULL,
                    item_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (item_type, item_id)
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )

    def is_initialized(self) -> bool:
        return self.get_meta("initialized") == "1"

    def mark_initialized(self) -> None:
        self.set_meta("initialized", "1")

    def get_item(self, item_type: str, item_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT item_type, item_id, title, fingerprint, data_json, first_seen_at, updated_at
            FROM seen_items
            WHERE item_type = ? AND item_id = ?
            """,
            (item_type, int(item_id)),
        ).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["data_json"])
        except ValueError:
            data = {}
        return {
            "item_type": row["item_type"],
            "item_id": int(row["item_id"]),
            "title": row["title"],
            "fingerprint": row["fingerprint"],
            "data": data,
            "first_seen_at": row["first_seen_at"],
            "updated_at": row["updated_at"],
        }

    def upsert_item(
        self,
        item_type: str,
        item_id: int,
        title: str,
        fingerprint: str,
        data: dict[str, Any],
    ) -> None:
        now = _utc_now_iso()
        data_json = json.dumps(data, ensure_ascii=False, default=str)
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO seen_items (
                    item_type, item_id, title, fingerprint, data_json, first_seen_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_type, item_id) DO UPDATE SET
                    title = excluded.title,
                    fingerprint = excluded.fingerprint,
                    data_json = excluded.data_json,
                    updated_at = excluded.updated_at
                """,
                (item_type, int(item_id), str(title or ""), fingerprint, data_json, now, now),
            )

    def get_all_ids(self, item_type: str) -> set[int]:
        rows = self.conn.execute(
            "SELECT item_id FROM seen_items WHERE item_type = ?",
            (item_type,),
        ).fetchall()
        return {int(r["item_id"]) for r in rows}

    def get_max_seen_aid(self) -> int:
        meta_val = self.get_meta("max_seen_aid")
        meta_aid = int(meta_val) if meta_val and meta_val.isdigit() else 0
        row = self.conn.execute(
            "SELECT MAX(item_id) AS max_id FROM seen_items WHERE item_type = 'activity'"
        ).fetchone()
        db_aid = int(row["max_id"]) if row and row["max_id"] is not None else 0
        return max(meta_aid, db_aid)

    def update_max_seen_aid(self, aid: int) -> int:
        current = self.get_max_seen_aid()
        new_max = max(current, int(aid))
        self.set_meta("max_seen_aid", str(new_max))
        return new_max

    def get_missing_aids(self) -> list[int]:
        raw = self.get_meta("missing_aids")
        if not raw:
            return []
        try:
            vals = json.loads(raw)
            if isinstance(vals, list):
                return sorted({int(v) for v in vals})
        except (ValueError, TypeError):
            pass
        return []

    def set_missing_aids(self, aids: list[int] | set[int]) -> None:
        cleaned = sorted({int(a) for a in aids})
        self.set_meta("missing_aids", json.dumps(cleaned))

    def stats(self) -> dict[str, Any]:
        rows = self.conn.execute(
            "SELECT item_type, COUNT(*) AS cnt FROM seen_items GROUP BY item_type"
        ).fetchall()
        counts = {str(r["item_type"]): int(r["cnt"]) for r in rows}
        return {
            "initialized": self.is_initialized(),
            "activities": counts.get("activity", 0),
            "scholarships": counts.get("scholarship", 0),
            "recruitments": counts.get("recruitment", 0),
            "ticket_events": counts.get("ticket_event", 0),
            "max_seen_aid": self.get_max_seen_aid(),
            "missing_aids_count": len(self.get_missing_aids()),
        }

    def close(self) -> None:
        if str(self.db_path) != ":memory:":
            try:
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except sqlite3.Error:
                pass
        self.conn.close()
