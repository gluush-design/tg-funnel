import asyncio

import pytest

from app import db as dbm
from app.bot import arm_funnel
from app.config import ROOT, load_config
from app.db import Database
from app.scheduler import run_scheduler


class FakeBot:
    """Ловит send_message вместо похода в Telegram."""

    def __init__(self, fail_times: int = 0):
        self.sent: list[tuple[int, str]] = []
        self.fail_times = fail_times

    async def send_message(self, chat_id: int, text: str):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("телеграм прилёг")
        self.sent.append((chat_id, text))


@pytest.fixture
def cfg():
    return load_config(ROOT / "config.yaml", with_settings=False)


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "test.db")
    await database.connect()
    yield database
    await database.close()


async def test_user_is_new_only_once(db):
    payload = {"tg_id": 1, "first_name": "Аня", "username": "anya"}
    assert await db.upsert_user(payload) is True
    assert await db.upsert_user(payload) is False


async def test_due_respects_delay(db):
    await db.schedule(1, [("now", 0), ("later", 3600)])
    due = await db.take_due(10)
    assert [row["message_key"] for row in due] == ["now"]


async def test_arm_funnel_only_on_configured_trigger(db, cfg):
    await db.upsert_user({"tg_id": 7, "first_name": "Пётр"})
    assert cfg.funnel.start_from == "phone_shared"
    assert await arm_funnel(db, cfg, 7, "start") is False
    assert await arm_funnel(db, cfg, 7, "phone_shared") is True
    stats = await db.stats(history_days=14, message_keys=[m.key for m in cfg.funnel.messages])
    assert sum(v["pending"] for v in stats["messages"].values()) == len(cfg.funnel.messages)


async def test_restart_rearms_without_duplicates(db, cfg):
    await db.upsert_user({"tg_id": 7, "first_name": "Пётр"})
    await arm_funnel(db, cfg, 7, "phone_shared")
    await arm_funnel(db, cfg, 7, "phone_shared")
    stats = await db.stats(history_days=14, message_keys=[m.key for m in cfg.funnel.messages])
    pending = sum(v["pending"] for v in stats["messages"].values())
    cancelled = sum(v["cancelled"] for v in stats["messages"].values())
    assert pending == len(cfg.funnel.messages)
    assert cancelled == len(cfg.funnel.messages)


async def test_scheduler_delivers_due_message(db, cfg):
    await db.upsert_user({"tg_id": 5, "first_name": "Ева"})
    await db.schedule(5, [(cfg.funnel.messages[0].key, 0)])

    bot = FakeBot()
    stop = asyncio.Event()
    task = asyncio.create_task(run_scheduler(bot, db, cfg, stop))
    for _ in range(50):
        await asyncio.sleep(0.05)
        if bot.sent:
            break
    stop.set()
    await task

    assert bot.sent == [(5, cfg.funnel.messages[0].text)]
    stats = await db.stats(history_days=14, message_keys=[cfg.funnel.messages[0].key])
    assert stats["messages"][cfg.funnel.messages[0].key]["sent"] == 1


async def test_failed_send_retries_then_gives_up(db, cfg):
    await db.upsert_user({"tg_id": 9, "first_name": "Лиза"})
    await db.schedule(9, [(cfg.funnel.messages[0].key, 0)])

    row = (await db.take_due(1))[0]
    for _ in range(cfg.scheduler.max_attempts - 1):
        status = await db.mark_attempt_failed(row["id"], "boom", cfg.scheduler.max_attempts)
        assert status == "pending"
    assert await db.mark_attempt_failed(row["id"], "boom", cfg.scheduler.max_attempts) == "failed"


async def test_stats_conversion(db, cfg):
    for i in range(4):
        await db.upsert_user({"tg_id": i, "first_name": f"u{i}"})
        await db.log_event(i, dbm.EV_START)
    await db.set_phone(1, "+79990000001")
    stats = await db.stats(history_days=14, message_keys=[])
    assert stats["totals"]["starts"] == 4
    assert stats["totals"]["phones"] == 1
    assert stats["totals"]["conversion"] == 25.0
