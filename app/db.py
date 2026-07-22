"""SQLite-слой: пользователи, события, очередь отложенных сообщений.

Время везде в unix seconds (INTEGER, UTC). Никаких таймзонных сюрпризов
между ботом, воркером и дашбордом.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterable

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    tg_id         INTEGER PRIMARY KEY,
    username      TEXT,
    first_name    TEXT,
    last_name     TEXT,
    language_code TEXT,
    phone         TEXT,
    started_at    INTEGER NOT NULL,
    phone_at      INTEGER,
    last_seen_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id      INTEGER NOT NULL,
    type       TEXT    NOT NULL,
    payload    TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_type_time ON events(type, created_at);
CREATE INDEX IF NOT EXISTS idx_events_user      ON events(tg_id, created_at);

CREATE TABLE IF NOT EXISTS outbox (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id       INTEGER NOT NULL,
    message_key TEXT    NOT NULL,
    due_at      INTEGER NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'pending',
    attempts    INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL,
    sent_at     INTEGER,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS idx_outbox_due ON outbox(status, due_at);
CREATE INDEX IF NOT EXISTS idx_outbox_key ON outbox(message_key, status);

-- Дашборд считает регистрации по дням и за сутки, без этих индексов
-- каждый пересчёт превращается в полный скан users.
CREATE INDEX IF NOT EXISTS idx_users_started ON users(started_at);
CREATE INDEX IF NOT EXISTS idx_users_phone   ON users(phone_at);
"""

# Типы событий, на которых держится вся статистика
EV_START = "start"
EV_PHONE_SHARED = "phone_shared"
EV_PHONE_DECLINED = "phone_declined"
EV_MESSAGE_SENT = "message_sent"
EV_MESSAGE_FAILED = "message_failed"
EV_WEBAPP_OPEN = "webapp_open"


def now() -> int:
    return int(time.time())


class Database:
    """Два соединения: через одно пишет бот, через второе читает дашборд.

    В WAL-режиме читатель не блокирует писателя, но одно соединение
    сериализует всё подряд, и тяжёлый пересчёт статистики начинает
    придерживать ответы бота. Поэтому агрегаты живут на своём соединении.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._conn: aiosqlite.Connection | None = None
        self._read_conn: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database.connect() не вызывался")
        return self._conn

    @property
    def read_conn(self) -> aiosqlite.Connection:
        return self._read_conn or self.conn

    async def _tune(self, conn: aiosqlite.Connection) -> None:
        await conn.execute("PRAGMA journal_mode=WAL")
        # NORMAL вместо FULL: в WAL это рекомендованный режим, fsync не на каждый
        # коммит. Риск ограничен потерей последних транзакций при падении ОС,
        # база не бьётся. Дало основной прирост на записи.
        await conn.execute("PRAGMA synchronous=NORMAL")
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.execute("PRAGMA foreign_keys=ON")

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._tune(self._conn)
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()

        self._read_conn = await aiosqlite.connect(self.path)
        self._read_conn.row_factory = aiosqlite.Row
        await self._tune(self._read_conn)

    async def close(self) -> None:
        for attr in ("_read_conn", "_conn"):
            conn = getattr(self, attr)
            if conn is not None:
                await conn.close()
                setattr(self, attr, None)

    # ------------------------------------------------------------------ users

    async def upsert_user(self, user: dict[str, Any]) -> bool:
        """Записывает/обновляет пользователя. True, если увидели его впервые."""
        ts = now()
        cur = await self.conn.execute("SELECT tg_id FROM users WHERE tg_id = ?", (user["tg_id"],))
        exists = await cur.fetchone() is not None
        if exists:
            await self.conn.execute(
                """UPDATE users SET username = ?, first_name = ?, last_name = ?,
                          language_code = ?, last_seen_at = ?
                   WHERE tg_id = ?""",
                (user.get("username"), user.get("first_name"), user.get("last_name"),
                 user.get("language_code"), ts, user["tg_id"]),
            )
        else:
            await self.conn.execute(
                """INSERT INTO users (tg_id, username, first_name, last_name,
                                      language_code, started_at, last_seen_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (user["tg_id"], user.get("username"), user.get("first_name"),
                 user.get("last_name"), user.get("language_code"), ts, ts),
            )
        await self.conn.commit()
        return not exists

    async def get_user(self, tg_id: int) -> aiosqlite.Row | None:
        cur = await self.conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,))
        return await cur.fetchone()

    async def set_phone(self, tg_id: int, phone: str) -> None:
        await self.conn.execute(
            "UPDATE users SET phone = ?, phone_at = ? WHERE tg_id = ?",
            (phone, now(), tg_id),
        )
        await self.conn.commit()

    # ----------------------------------------------------------------- events

    async def log_event(self, tg_id: int, type_: str, payload: dict | None = None) -> None:
        await self.conn.execute(
            "INSERT INTO events (tg_id, type, payload, created_at) VALUES (?, ?, ?, ?)",
            (tg_id, type_, json.dumps(payload, ensure_ascii=False) if payload else None, now()),
        )
        await self.conn.commit()

    # ----------------------------------------------------------------- outbox

    async def cancel_pending(self, tg_id: int) -> int:
        cur = await self.conn.execute(
            "UPDATE outbox SET status = 'cancelled' WHERE tg_id = ? AND status = 'pending'",
            (tg_id,),
        )
        await self.conn.commit()
        return cur.rowcount

    async def schedule(self, tg_id: int, items: Iterable[tuple[str, int]]) -> None:
        """items: (message_key, delay_seconds), задержка от текущего момента."""
        ts = now()
        await self.conn.executemany(
            """INSERT INTO outbox (tg_id, message_key, due_at, created_at)
               VALUES (?, ?, ?, ?)""",
            [(tg_id, key, ts + delay, ts) for key, delay in items],
        )
        await self.conn.commit()

    async def has_pending_or_sent(self, tg_id: int) -> bool:
        cur = await self.conn.execute(
            "SELECT 1 FROM outbox WHERE tg_id = ? AND status IN ('pending', 'sent') LIMIT 1",
            (tg_id,),
        )
        return await cur.fetchone() is not None

    async def take_due(self, limit: int) -> list[aiosqlite.Row]:
        cur = await self.conn.execute(
            """SELECT * FROM outbox
               WHERE status = 'pending' AND due_at <= ?
               ORDER BY due_at LIMIT ?""",
            (now(), limit),
        )
        return list(await cur.fetchall())

    async def mark_sent(self, outbox_id: int) -> None:
        await self.conn.execute(
            "UPDATE outbox SET status = 'sent', sent_at = ?, attempts = attempts + 1 WHERE id = ?",
            (now(), outbox_id),
        )
        await self.conn.commit()

    async def mark_attempt_failed(self, outbox_id: int, error: str, max_attempts: int) -> str:
        """Возвращает новый статус: pending (будет ретрай) или failed."""
        await self.conn.execute(
            "UPDATE outbox SET attempts = attempts + 1, error = ? WHERE id = ?",
            (error[:500], outbox_id),
        )
        cur = await self.conn.execute("SELECT attempts FROM outbox WHERE id = ?", (outbox_id,))
        row = await cur.fetchone()
        attempts = row["attempts"] if row else max_attempts
        status = "failed" if attempts >= max_attempts else "pending"
        await self.conn.execute(
            "UPDATE outbox SET status = ?, due_at = ? WHERE id = ?",
            (status, now() + 5, outbox_id),
        )
        await self.conn.commit()
        return status

    # ------------------------------------------------------------------ stats

    async def _scalar(self, sql: str, args: tuple = ()) -> int:
        cur = await self.read_conn.execute(sql, args)
        row = await cur.fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    async def stats(self, *, history_days: int, message_keys: list[str]) -> dict[str, Any]:
        starts = await self._scalar("SELECT COUNT(*) FROM users")
        phones = await self._scalar("SELECT COUNT(*) FROM users WHERE phone IS NOT NULL")
        declined = await self._scalar(
            "SELECT COUNT(DISTINCT tg_id) FROM events WHERE type = ?", (EV_PHONE_DECLINED,)
        )
        webapp_opens = await self._scalar(
            "SELECT COUNT(*) FROM events WHERE type = ?", (EV_WEBAPP_OPEN,)
        )
        day_ago = now() - 86400
        starts_24h = await self._scalar("SELECT COUNT(*) FROM users WHERE started_at >= ?", (day_ago,))
        phones_24h = await self._scalar(
            "SELECT COUNT(*) FROM users WHERE phone_at >= ?", (day_ago,)
        )

        # медиана-ish: среднее время от /start до телефона
        avg_to_phone = await self._scalar(
            "SELECT CAST(AVG(phone_at - started_at) AS INTEGER) FROM users WHERE phone_at IS NOT NULL"
        )

        # Разбивка очереди по ключам. Отдельно считаем уникальных получателей:
        # повторный проход воронки шлёт сообщение второй раз, и без DISTINCT
        # шаг воронки раздувается выше числа зарегистрировавшихся.
        cur = await self.read_conn.execute(
            """SELECT message_key, status, COUNT(*) AS n,
                      COUNT(DISTINCT tg_id) AS people
               FROM outbox GROUP BY message_key, status"""
        )
        empty = {"sent": 0, "pending": 0, "failed": 0, "cancelled": 0, "users": 0}
        per_key: dict[str, dict[str, int]] = {key: dict(empty) for key in message_keys}
        for row in await cur.fetchall():
            bucket = per_key.setdefault(row["message_key"], dict(empty))
            bucket[row["status"]] = row["n"]
            if row["status"] == "sent":
                bucket["users"] = row["people"]

        # регистрации по дням
        cur = await self.read_conn.execute(
            """SELECT date(started_at, 'unixepoch') AS d, COUNT(*) AS n
               FROM users WHERE started_at >= ? GROUP BY d ORDER BY d""",
            (now() - history_days * 86400,),
        )
        starts_by_day = {row["d"]: row["n"] for row in await cur.fetchall()}
        cur = await self.read_conn.execute(
            """SELECT date(phone_at, 'unixepoch') AS d, COUNT(*) AS n
               FROM users WHERE phone_at >= ? GROUP BY d ORDER BY d""",
            (now() - history_days * 86400,),
        )
        phones_by_day = {row["d"]: row["n"] for row in await cur.fetchall()}

        # последние пользователи
        cur = await self.read_conn.execute(
            """SELECT tg_id, username, first_name, phone, started_at, phone_at
               FROM users ORDER BY started_at DESC LIMIT 20"""
        )
        recent_users = [dict(row) for row in await cur.fetchall()]

        # лента событий
        cur = await self.read_conn.execute(
            """SELECT e.type, e.payload, e.created_at, e.tg_id,
                      u.username, u.first_name
               FROM events e LEFT JOIN users u ON u.tg_id = e.tg_id
               ORDER BY e.id DESC LIMIT 25"""
        )
        recent_events = [dict(row) for row in await cur.fetchall()]

        return {
            "totals": {
                "starts": starts,
                "phones": phones,
                "declined": declined,
                "webapp_opens": webapp_opens,
                "starts_24h": starts_24h,
                "phones_24h": phones_24h,
                "avg_seconds_to_phone": avg_to_phone,
                "conversion": round(phones / starts * 100, 1) if starts else 0.0,
            },
            "messages": per_key,
            "by_day": {
                "starts": starts_by_day,
                "phones": phones_by_day,
            },
            "recent_users": recent_users,
            "recent_events": recent_events,
            "generated_at": now(),
        }
