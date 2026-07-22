"""Регрессии, найденные ручным прогоном и нагрузкой."""

import asyncio
import dataclasses

import pytest

from app.bot import arm_funnel
from app.config import ROOT, load_config
from app.db import Database
from app.web import StatsCache


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "cache.db")
    await database.connect()
    yield database
    await database.close()


@pytest.fixture
def cfg():
    return load_config(ROOT / "config.yaml", with_settings=False)


async def test_repeat_funnel_does_not_inflate_step(db, cfg):
    """Повторный проход воронки шлёт сообщение второй раз.

    Шаг воронки считаем по уникальным получателям, иначе на дашборде
    «получили сообщение» перевалит за число зарегистрировавшихся.
    """
    await db.upsert_user({"tg_id": 1, "first_name": "Аня"})
    key = cfg.funnel.messages[0].key

    for _ in range(3):
        await arm_funnel(db, cfg, 1, "phone_shared")
        # не ждём реальные 10 и 60 секунд, просто делаем очередь просроченной
        await db.conn.execute("UPDATE outbox SET due_at = 0 WHERE status = 'pending'")
        await db.conn.commit()
        for due in await db.take_due(10):
            await db.mark_sent(due["id"])

    stats = await db.stats(history_days=14, message_keys=[key])
    bucket = stats["messages"][key]
    assert bucket["sent"] == 3, "физически сообщение ушло трижды"
    assert bucket["users"] == 1, "но получатель один, шаг воронки не должен раздуваться"
    assert bucket["users"] <= stats["totals"]["starts"]


async def test_cache_collapses_parallel_requests():
    """50 одновременных запросов должны сходить в базу один раз."""
    calls = 0

    async def compute():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return {"n": calls}

    cache = StatsCache(ttl=5)
    results = await asyncio.gather(*(cache.get(compute) for _ in range(50)))

    assert calls == 1
    assert all(r["n"] == 1 for r in results)
    assert cache.misses == 1
    assert cache.hits == 49


async def test_cache_expires():
    calls = 0

    async def compute():
        nonlocal calls
        calls += 1
        return {"n": calls}

    cache = StatsCache(ttl=0.05)
    await cache.get(compute)
    await cache.get(compute)
    assert calls == 1
    await asyncio.sleep(0.08)
    await cache.get(compute)
    assert calls == 2


async def test_zero_ttl_disables_cache():
    calls = 0

    async def compute():
        nonlocal calls
        calls += 1
        return {"n": calls}

    cache = StatsCache(ttl=0)
    for _ in range(3):
        await cache.get(compute)
    assert calls == 3


async def test_stats_uses_separate_read_connection(db):
    assert db.read_conn is not db.conn, "чтение дашборда не должно занимать пишущее соединение"


async def test_write_pragmas_applied(db):
    cur = await db.conn.execute("PRAGMA journal_mode")
    assert (await cur.fetchone())[0].lower() == "wal"
    cur = await db.conn.execute("PRAGMA synchronous")
    assert (await cur.fetchone())[0] == 1, "NORMAL, иначе fsync на каждый коммит"


async def test_viewer_is_not_cached(db, cfg, tmp_path):
    """Кеш общий на всех, но чужого зрителя в ответе быть не должно."""
    from httpx import ASGITransport, AsyncClient

    from app.web import create_app
    from tests.test_security import TOKEN, make_init_data

    settings = dataclasses.replace(cfg.settings, bot_token=TOKEN, webapp_dev_mode=True)
    app = create_app(db, dataclasses.replace(cfg, settings=settings))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        signed = await http.get("/api/stats", headers={"X-Telegram-Init-Data": make_init_data()})
        anon = await http.get("/api/stats")

    assert signed.json()["viewer"]["id"] == 42
    assert anon.json()["viewer"] is None
