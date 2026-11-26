"""
SQLite: заявки (leads) и состояние анкеты (FSM), чтобы перезапуск бота
не сбрасывал людей посреди вопросов.

Почему обычный sqlite3, а не aiosqlite: заявок мало, каждый запрос занимает
доли миллисекунды, поэтому блокировка event loop незаметна, а лишней
зависимости нет.
"""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StorageKey

# Кыргызстан: UTC+6 круглый год (перехода на летнее время нет).
# В базе время хранится в UTC, а «сегодня» в /stats считается по Бишкеку.
BISHKEK = timezone(timedelta(hours=6), "Asia/Bishkek")

LEAD_FIELDS = [
    "source", "temperature", "name", "role", "stage", "country", "start",
    "english", "english_score", "budget", "phone", "telegram", "telegram_id",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL,              -- UTC, 'YYYY-MM-DD HH:MM:SS'
    source        TEXT NOT NULL DEFAULT '',   -- параметр start: ig_reel_05, site, ...
    temperature   TEXT NOT NULL DEFAULT '',   -- hot / warm / cold
    name          TEXT NOT NULL DEFAULT '',
    role          TEXT NOT NULL DEFAULT '',
    stage         TEXT NOT NULL DEFAULT '',
    country       TEXT NOT NULL DEFAULT '',
    start         TEXT NOT NULL DEFAULT '',
    english       TEXT NOT NULL DEFAULT '',
    english_score TEXT NOT NULL DEFAULT '',
    budget        TEXT NOT NULL DEFAULT '',
    phone         TEXT NOT NULL DEFAULT '',
    telegram      TEXT NOT NULL DEFAULT '',
    telegram_id   TEXT NOT NULL DEFAULT '',
    notified      INTEGER NOT NULL DEFAULT 0  -- 1 = заявка доставлена админу
);
CREATE INDEX IF NOT EXISTS leads_created_at ON leads(created_at);
CREATE INDEX IF NOT EXISTS leads_telegram_id ON leads(telegram_id);

CREATE TABLE IF NOT EXISTS fsm (
    key   TEXT PRIMARY KEY,
    state TEXT,
    data  TEXT NOT NULL DEFAULT '{}'
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def to_local(created_at: str) -> datetime:
    """UTC-строка из базы → время в Бишкеке."""
    dt = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return dt.astimezone(BISHKEK)


def _utc_str(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, isolation_level=None)  # autocommit
        self.conn.row_factory = sqlite3.Row
        # WAL переживает внезапную остановку контейнера лучше, чем режим по умолчанию.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------ заявки

    def add_lead(self, lead: Mapping[str, str]) -> int:
        cols = ["created_at"] + LEAD_FIELDS
        values = [utc_now()] + [str(lead.get(f, "")) for f in LEAD_FIELDS]
        cur = self.conn.execute(
            f"INSERT INTO leads ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            values,
        )
        return cur.lastrowid

    def mark_notified(self, lead_id: int) -> None:
        self.conn.execute("UPDATE leads SET notified = 1 WHERE id = ?", (lead_id,))

    def unnotified(self, older_than: str) -> list[sqlite3.Row]:
        """Недоставленные админу заявки старше older_than (UTC-строка).
        Свежие пропускаем: их прямо сейчас может отправлять finish()."""
        return self.conn.execute(
            "SELECT * FROM leads WHERE notified = 0 AND created_at < ? ORDER BY id",
            (older_than,),
        ).fetchall()

    def last_leads(self, n: int = 10) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM leads ORDER BY id DESC LIMIT ?", (n,)).fetchall()

    def all_leads(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM leads ORDER BY id").fetchall()

    def last_source(self, telegram_id: str) -> str:
        row = self.conn.execute(
            "SELECT source FROM leads WHERE telegram_id = ? AND source != '' "
            "ORDER BY id DESC LIMIT 1",
            (telegram_id,),
        ).fetchone()
        return row["source"] if row else ""

    def stats(self) -> Dict[str, Any]:
        now = datetime.now(BISHKEK)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week = today - timedelta(days=6)  # сегодня + 6 предыдущих дней

        def count(since: Optional[datetime] = None) -> int:
            if since is None:
                return self.conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
            return self.conn.execute(
                "SELECT COUNT(*) FROM leads WHERE created_at >= ?", (_utc_str(since),)
            ).fetchone()[0]

        def group(col: str, limit: int = 20) -> list[tuple[str, int]]:
            rows = self.conn.execute(
                f"SELECT {col} AS k, COUNT(*) AS n FROM leads GROUP BY {col} "
                f"ORDER BY n DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [(r["k"], r["n"]) for r in rows]

        return {
            "today": count(today),
            "week": count(week),
            "total": count(),
            "country": group("country"),
            "temperature": group("temperature"),
            "source": group("source", limit=10),
        }


class SQLiteStorage(BaseStorage):
    """Хранилище состояний aiogram в той же SQLite-базе (вместо MemoryStorage)."""

    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _key(key: StorageKey) -> str:
        return ":".join(
            str(part) for part in (
                key.bot_id, key.chat_id, key.user_id, key.thread_id,
                getattr(key, "business_connection_id", None), key.destiny,
            )
        )

    def _upsert(self, key: StorageKey, *, state=..., data=...) -> None:
        k = self._key(key)
        row = self.db.conn.execute("SELECT state, data FROM fsm WHERE key = ?", (k,)).fetchone()
        new_state = (row["state"] if row else None) if state is ... else state
        new_data = (row["data"] if row else "{}") if data is ... else data
        if new_state is None and new_data == "{}":
            self.db.conn.execute("DELETE FROM fsm WHERE key = ?", (k,))
        else:
            self.db.conn.execute(
                "INSERT INTO fsm (key, state, data) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET state = excluded.state, data = excluded.data",
                (k, new_state, new_data),
            )

    async def set_state(self, key: StorageKey, state=None) -> None:
        value = state.state if isinstance(state, State) else state
        self._upsert(key, state=value)

    async def get_state(self, key: StorageKey) -> Optional[str]:
        row = self.db.conn.execute("SELECT state FROM fsm WHERE key = ?", (self._key(key),)).fetchone()
        return row["state"] if row else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        self._upsert(key, data=json.dumps(dict(data), ensure_ascii=False))

    async def get_data(self, key: StorageKey) -> Dict[str, Any]:
        row = self.db.conn.execute("SELECT data FROM fsm WHERE key = ?", (self._key(key),)).fetchone()
        return json.loads(row["data"]) if row else {}

    async def close(self) -> None:
        pass  # соединение закрывает Database
