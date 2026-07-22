"""Наливает демо-данные в базу, чтобы дашборд не выглядел пустым.

    python tools/seed_demo.py            # 25 пользователей за две недели
    python tools/seed_demo.py --users 60
    python tools/seed_demo.py --wipe     # сначала очистить

Живые события бота это не трогает: демо-пользователи получают tg_id из
диапазона 900000000+, их всегда видно и легко снести через --wipe.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as dbm  # noqa: E402
from app.config import load_config  # noqa: E402
from app.db import Database  # noqa: E402

DEMO_ID_BASE = 900_000_000
NAMES = ["Аня", "Борис", "Вика", "Глеб", "Дина", "Егор", "Жанна", "Захар",
         "Ира", "Костя", "Лена", "Миша", "Настя", "Олег", "Полина", "Рома"]


async def seed(users: int, wipe: bool) -> None:
    try:
        cfg = load_config()  # берём DB_PATH из .env
    except RuntimeError:
        cfg = load_config(with_settings=False)  # без токена берём дефолтный funnel.db
    db = Database(cfg.settings.db_path)
    await db.connect()

    if wipe:
        for table in ("outbox", "events", "users"):
            await db.conn.execute(f"DELETE FROM {table} WHERE tg_id >= ?", (DEMO_ID_BASE,))
        await db.conn.commit()
        print("демо-данные удалены")

    now = int(time.time())
    keys = [m.key for m in cfg.funnel.messages]
    created = 0

    for i in range(users):
        tg_id = DEMO_ID_BASE + i
        started = now - random.randint(0, 13 * 86400) - random.randint(0, 86000)
        name = random.choice(NAMES)
        await db.conn.execute(
            """INSERT OR REPLACE INTO users
               (tg_id, username, first_name, started_at, last_seen_at)
               VALUES (?, ?, ?, ?, ?)""",
            (tg_id, f"demo_{i}", name, started, started),
        )
        await db.conn.execute(
            "INSERT INTO events (tg_id, type, created_at) VALUES (?, ?, ?)",
            (tg_id, dbm.EV_START, started),
        )

        gave_phone = random.random() < 0.62
        if gave_phone:
            phone_at = started + random.randint(8, 400)
            await db.conn.execute(
                "UPDATE users SET phone = ?, phone_at = ? WHERE tg_id = ?",
                (f"+7999{random.randint(1000000, 9999999)}", phone_at, tg_id),
            )
            await db.conn.execute(
                "INSERT INTO events (tg_id, type, created_at) VALUES (?, ?, ?)",
                (tg_id, dbm.EV_PHONE_SHARED, phone_at),
            )
            for msg in cfg.funnel.messages:
                due = phone_at + msg.delay_seconds
                delivered = due < now and random.random() < 0.9
                await db.conn.execute(
                    """INSERT INTO outbox (tg_id, message_key, due_at, status, attempts,
                                           created_at, sent_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (tg_id, msg.key, due, "sent" if delivered else "pending",
                     1 if delivered else 0, phone_at, due if delivered else None),
                )
                if delivered:
                    await db.conn.execute(
                        "INSERT INTO events (tg_id, type, payload, created_at) VALUES (?, ?, ?, ?)",
                        (tg_id, dbm.EV_MESSAGE_SENT, f'{{"key": "{msg.key}"}}', due),
                    )
        else:
            await db.conn.execute(
                "INSERT INTO events (tg_id, type, created_at) VALUES (?, ?, ?)",
                (tg_id, dbm.EV_PHONE_DECLINED, started + random.randint(5, 60)),
            )
        created += 1

    await db.conn.commit()
    stats = await db.stats(history_days=cfg.dashboard.history_days, message_keys=keys)
    await db.close()
    print(f"создано демо-пользователей: {created}")
    print(f"итого в базе: {stats['totals']['starts']} стартов, "
          f"{stats['totals']['phones']} телефонов, "
          f"конверсия {stats['totals']['conversion']}%")


def main() -> None:
    parser = argparse.ArgumentParser(description="Демо-данные для дашборда")
    parser.add_argument("--users", type=int, default=25)
    parser.add_argument("--wipe", action="store_true", help="снести старые демо-данные")
    args = parser.parse_args()
    asyncio.run(seed(args.users, args.wipe))


if __name__ == "__main__":
    main()
