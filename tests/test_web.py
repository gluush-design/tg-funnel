import dataclasses

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import ROOT, load_config
from app.db import Database
from app.web import create_app
from tests.test_security import TOKEN, make_init_data


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "web.db")
    await database.connect()
    await database.upsert_user({"tg_id": 42, "first_name": "Тестер", "username": "tester"})
    await database.set_phone(42, "+79990000000")
    yield database
    await database.close()


@pytest.fixture
def cfg():
    return load_config(ROOT / "config.yaml", with_settings=False)


def with_settings(cfg, **kwargs):
    settings = dataclasses.replace(cfg.settings, bot_token=TOKEN, **kwargs)
    return dataclasses.replace(cfg, settings=settings)


def client(db, cfg):
    app = create_app(db, cfg)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_config_endpoint_exposes_yaml_timings(db, cfg):
    async with client(db, with_settings(cfg)) as http:
        body = (await http.get("/api/config")).json()
    assert [m["delay_seconds"] for m in body["messages"]] == [10, 60]
    assert body["title"] == cfg.dashboard.title


async def test_stats_open_in_dev_mode(db, cfg):
    async with client(db, with_settings(cfg, webapp_dev_mode=True)) as http:
        body = (await http.get("/api/stats")).json()
    assert body["totals"]["starts"] == 1
    assert body["totals"]["phones"] == 1
    assert body["viewer"] is None


async def test_stats_requires_init_data_in_prod_mode(db, cfg):
    async with client(db, with_settings(cfg, webapp_dev_mode=False)) as http:
        assert (await http.get("/api/stats")).status_code == 401

        bad = await http.get("/api/stats",
                             headers={"X-Telegram-Init-Data": "user=%7B%7D&hash=deadbeef"})
        assert bad.status_code == 403

        good = await http.get("/api/stats",
                              headers={"X-Telegram-Init-Data": make_init_data()})
        assert good.status_code == 200
        assert good.json()["viewer"]["username"] == "tester"


async def test_admin_ids_gate_strangers(db, cfg):
    async with client(db, with_settings(cfg, webapp_dev_mode=False, admin_ids={777})) as http:
        res = await http.get("/api/stats", headers={"X-Telegram-Init-Data": make_init_data()})
    assert res.status_code == 403


async def test_webapp_open_is_tracked(db, cfg):
    async with client(db, with_settings(cfg, webapp_dev_mode=False)) as http:
        assert (await http.post("/api/track/open",
                                headers={"X-Telegram-Init-Data": make_init_data()})).status_code == 200
        stats = (await http.get("/api/stats",
                                headers={"X-Telegram-Init-Data": make_init_data()})).json()
    assert stats["totals"]["webapp_opens"] == 1
