"""Нагрузочный стенд воронки.

Проверяет три вещи, каждая из которых упиралась в свой потолок:
запись регистраций, пересчёт статистики для дашборда и разбор очереди воркером.
Telegram не дёргается, вместо бота подставлена заглушка.

    python tools/loadtest.py                       # быстрый прогон
    python tools/loadtest.py --users 20000 --queue 20000
    python tools/loadtest.py --scale              # как растёт дашборд с базой
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as dbm  # noqa: E402
from app.config import ROOT, load_config  # noqa: E402
from app.db import Database  # noqa: E402
from app.scheduler import run_scheduler  # noqa: E402


class SilentBot:
    """Считает отправки вместо похода в Telegram."""

    def __init__(self):
        self.sent = 0

    async def send_message(self, chat_id: int, text: str) -> None:
        self.sent += 1


def pct(values: list[float], p: int) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * p / 100))]


async def register(db: Database, cfg, tg_id: int) -> None:
    """Ровно те запросы, которые делает бот на живой регистрации."""
    await db.upsert_user({"tg_id": tg_id, "first_name": f"u{tg_id}", "username": f"u{tg_id}"})
    await db.log_event(tg_id, dbm.EV_START, {"is_new": True})
    await db.set_phone(tg_id, f"+7999{tg_id % 10_000_000:07d}")
    await db.log_event(tg_id, dbm.EV_PHONE_SHARED, {"phone": "hidden"})
    await db.schedule(tg_id, [(m.key, m.delay_seconds) for m in cfg.funnel.messages])


async def phase_write(db, cfg, users: int, concurrency: int) -> None:
    print(f"\n[ЗАПИСЬ] {users} регистраций, параллельность {concurrency}")
    latencies: list[float] = []
    sem = asyncio.Semaphore(concurrency)

    async def one(i: int) -> None:
        async with sem:
            t = time.perf_counter()
            await register(db, cfg, 1_000_000 + i)
            latencies.append((time.perf_counter() - t) * 1000)

    t0 = time.perf_counter()
    await asyncio.gather(*(one(i) for i in range(users)))
    elapsed = time.perf_counter() - t0
    print(f"  {users / elapsed:.0f} регистраций/сек за {elapsed:.2f} с")
    print(f"  латентность: p50 {pct(latencies, 50):.0f} мс, p95 {pct(latencies, 95):.0f} мс, "
          f"p99 {pct(latencies, 99):.0f} мс")


async def phase_stats(db, cfg, runs: int = 20) -> None:
    keys = [m.key for m in cfg.funnel.messages]
    total = await db._scalar("SELECT COUNT(*) FROM users")
    events = await db._scalar("SELECT COUNT(*) FROM events")
    times = []
    for _ in range(runs):
        t = time.perf_counter()
        await db.stats(history_days=cfg.dashboard.history_days, message_keys=keys)
        times.append((time.perf_counter() - t) * 1000)
    print(f"\n[ДАШБОРД] база {total} пользователей, {events} событий")
    print(f"  db.stats(): среднее {statistics.mean(times):.0f} мс, p95 {pct(times, 95):.0f} мс")
    print(f"  кеш на {cfg.dashboard.cache_seconds} с превращает это в один пересчёт "
          f"на всех зрителей")


async def phase_queue(db, cfg, count: int) -> None:
    print(f"\n[ВОРКЕР] разбор очереди из {count} просроченных сообщений")
    ts = dbm.now() - 10
    await db.conn.executemany(
        "INSERT INTO outbox (tg_id, message_key, due_at, created_at) VALUES (?, ?, ?, ?)",
        [(2_000_000 + i, cfg.funnel.messages[0].key, ts, ts) for i in range(count)],
    )
    await db.conn.commit()

    bot = SilentBot()
    stop = asyncio.Event()
    t0 = time.perf_counter()
    worker = asyncio.create_task(run_scheduler(bot, db, cfg, stop))
    while bot.sent < count and time.perf_counter() - t0 < 300:
        await asyncio.sleep(0.1)
    elapsed = time.perf_counter() - t0
    stop.set()
    await worker
    print(f"  {bot.sent} сообщений за {elapsed:.2f} с = {bot.sent / elapsed:.0f} сообщ/сек")
    print("  напоминание: Telegram сам режет примерно на 30 сообщ/сек, "
          "так что упрёмся в него, а не в очередь")


async def phase_contention(db, cfg) -> None:
    print("\n[КОНКУРЕНЦИЯ] дашборд читает, пока воронка пишет")
    keys = [m.key for m in cfg.funnel.messages]
    errors: list[str] = []
    stop = False

    async def writer() -> int:
        i = 0
        while not stop:
            try:
                await register(db, cfg, 3_000_000 + i)
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))
            i += 1
            await asyncio.sleep(0)
        return i

    task = asyncio.create_task(writer())
    times = []
    for _ in range(30):
        t = time.perf_counter()
        try:
            await db.stats(history_days=cfg.dashboard.history_days, message_keys=keys)
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))
        times.append((time.perf_counter() - t) * 1000)
    stop = True
    written = await task

    print(f"  за 30 чтений записалось {written} регистраций")
    print(f"  чтение под нагрузкой: среднее {statistics.mean(times):.0f} мс, "
          f"p95 {pct(times, 95):.0f} мс")
    print(f"  ошибок блокировки базы: {len(errors)}")
    if errors:
        print(f"  пример: {errors[0]}")


async def phase_scale(db, cfg) -> None:
    """Насколько дорожает дашборд с ростом базы."""
    print(f"\n[МАСШТАБ] {'пользователей':>14}{'событий':>10}{'db.stats()':>14}")
    keys = [m.key for m in cfg.funnel.messages]
    ts = dbm.now()
    at = 0
    for target in (5_000, 20_000, 50_000):
        users, events, outbox = [], [], []
        for i in range(at, target):
            started = ts - (i % (14 * 86400))
            users.append((i, f"u{i}", f"n{i}", started, started + 30, started, "+79990000000"))
            events.append((i, dbm.EV_START, started))
            for m in cfg.funnel.messages:
                outbox.append((i, m.key, started + 30 + m.delay_seconds, "sent", started))
        await db.conn.executemany(
            """INSERT OR REPLACE INTO users (tg_id, username, first_name, started_at,
                   phone_at, last_seen_at, phone) VALUES (?, ?, ?, ?, ?, ?, ?)""", users)
        await db.conn.executemany(
            "INSERT INTO events (tg_id, type, created_at) VALUES (?, ?, ?)", events)
        await db.conn.executemany(
            """INSERT INTO outbox (tg_id, message_key, due_at, status, created_at)
               VALUES (?, ?, ?, ?, ?)""", outbox)
        await db.conn.commit()
        at = target

        times = []
        for _ in range(10):
            t = time.perf_counter()
            await db.stats(history_days=cfg.dashboard.history_days, message_keys=keys)
            times.append((time.perf_counter() - t) * 1000)
        total_events = await db._scalar("SELECT COUNT(*) FROM events")
        print(f"{'':>10}{target:>14}{total_events:>10}{statistics.mean(times):>11.0f} мс")


async def main(args) -> None:
    cfg = load_config(ROOT / "config.yaml", with_settings=False)
    path = Path(tempfile.mkdtemp()) / "loadtest.db"
    db = Database(path)
    await db.connect()
    print(f"временная база: {path}")

    if args.scale:
        await phase_scale(db, cfg)
    else:
        await phase_write(db, cfg, args.users, args.concurrency)
        await phase_stats(db, cfg)
        await phase_queue(db, cfg, args.queue)
        await phase_contention(db, cfg)

    print(f"\nразмер базы: {path.stat().st_size / 1024 / 1024:.1f} МБ")
    await db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Нагрузочный стенд воронки")
    parser.add_argument("--users", type=int, default=5000, help="сколько регистраций прогнать")
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--queue", type=int, default=3000, help="размер завала в очереди")
    parser.add_argument("--scale", action="store_true", help="только замер роста дашборда")
    asyncio.run(main(parser.parse_args()))
