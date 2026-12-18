from __future__ import annotations

import sqlite3
import time
from typing import Any


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS giveaways (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER,
                has_photo INTEGER NOT NULL DEFAULT 0,
                title TEXT NOT NULL,
                prize TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                winners INTEGER NOT NULL,
                end_ts INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_by INTEGER NOT NULL,
                created_ts INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS entries (
                giveaway_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                first_name TEXT,
                username TEXT,
                ts INTEGER NOT NULL,
                PRIMARY KEY (giveaway_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS winners (
                giveaway_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                round INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (giveaway_id, user_id)
            );
            """
        )
        self.conn.commit()

    # ---- giveaways ----
    def create(self, *, chat_id: int, title: str, prize: str, description: str,
               winners: int, end_ts: int, created_by: int, has_photo: bool) -> int:
        cur = self.conn.execute(
            "INSERT INTO giveaways (chat_id,title,prize,description,winners,end_ts,created_by,created_ts,has_photo)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (chat_id, title, prize, description, winners, end_ts, created_by, int(time.time()), int(has_photo)),
        )
        self.conn.commit()
        return cur.lastrowid

    def set_message(self, gid: int, message_id: int) -> None:
        self.conn.execute("UPDATE giveaways SET message_id=? WHERE id=?", (message_id, gid))
        self.conn.commit()

    def delete(self, gid: int) -> None:
        self.conn.execute("DELETE FROM giveaways WHERE id=?", (gid,))
        self.conn.commit()

    def get(self, gid: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM giveaways WHERE id=?", (gid,)).fetchone()
        return dict(row) if row else None

    def list_active(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM giveaways WHERE status='active' ORDER BY end_ts"
        ).fetchall()
        return [dict(r) for r in rows]

    def due(self, now_ts: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT id FROM giveaways WHERE status='active' AND end_ts<=? AND message_id IS NOT NULL",
            (now_ts,),
        ).fetchall()
        return [r["id"] for r in rows]

    def set_status(self, gid: int, new: str, only_if: str | None = None) -> bool:
        """Atomically change status. Returns False if only_if didn't match."""
        if only_if:
            cur = self.conn.execute(
                "UPDATE giveaways SET status=? WHERE id=? AND status=?", (new, gid, only_if)
            )
        else:
            cur = self.conn.execute("UPDATE giveaways SET status=? WHERE id=?", (new, gid))
        self.conn.commit()
        return cur.rowcount == 1

    # ---- entries ----
    def add_entry(self, gid: int, user_id: int, first_name: str | None, username: str | None) -> bool:
        """True if newly added, False if the user had already entered."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO entries (giveaway_id,user_id,first_name,username,ts) VALUES (?,?,?,?,?)",
            (gid, user_id, first_name, username, int(time.time())),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def count_entries(self, gid: int) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM entries WHERE giveaway_id=?", (gid,)
        ).fetchone()[0]

    def entries(self, gid: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM entries WHERE giveaway_id=? ORDER BY ts", (gid,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- winners ----
    def add_winner(self, gid: int, user_id: int, round_: int = 0) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO winners (giveaway_id,user_id,round) VALUES (?,?,?)",
            (gid, user_id, round_),
        )
        self.conn.commit()

    def winner_ids(self, gid: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT user_id FROM winners WHERE giveaway_id=? ORDER BY round, rowid", (gid,)
        ).fetchall()
        return [r["user_id"] for r in rows]

    def max_round(self, gid: int) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(round),0) FROM winners WHERE giveaway_id=?", (gid,)
        ).fetchone()
        return row[0]
