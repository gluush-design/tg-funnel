"""HTTP-слой мини-аппа: статика дашборда + JSON API со статистикой."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db as dbm
from .config import Config
from .db import Database
from .security import InitDataError, parse_init_data

log = logging.getLogger("web")
WEBAPP_DIR = Path(__file__).resolve().parent.parent / "webapp"


class StatsCache:
    """Короткий кеш пересчёта статистики.

    Дашборд у каждого зрителя обновляется по таймеру, и на большой базе
    пересчёт стоит сотни миллисекунд. Кеш держит результат несколько секунд
    и склеивает одновременные запросы в один поход в базу.
    """

    def __init__(self, ttl: float):
        self.ttl = ttl
        self.hits = 0
        self.misses = 0
        self._lock = asyncio.Lock()
        self._data: dict[str, Any] | None = None
        self._at = 0.0

    def _fresh(self) -> bool:
        return self._data is not None and time.monotonic() - self._at < self.ttl

    async def get(self, compute: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        if self._fresh():
            self.hits += 1
            return self._data  # type: ignore[return-value]
        async with self._lock:
            if self._fresh():  # посчитали, пока мы ждали замок
                self.hits += 1
                return self._data  # type: ignore[return-value]
            self.misses += 1
            self._data = await compute()
            self._at = time.monotonic()
            return self._data


def create_app(db: Database, cfg: Config) -> FastAPI:
    app = FastAPI(title="TG funnel dashboard", docs_url="/api/docs", redoc_url=None)
    cache = StatsCache(cfg.dashboard.cache_seconds)
    app.state.stats_cache = cache

    async def current_user(
        x_telegram_init_data: str | None = Header(default=None),
    ) -> dict | None:
        """Кто дёргает API. В dev-режиме пускаем без подписи, чтобы открывать в браузере."""
        if not x_telegram_init_data:
            if cfg.settings.webapp_dev_mode:
                return None
            raise HTTPException(401, "нет заголовка X-Telegram-Init-Data")
        try:
            data = parse_init_data(x_telegram_init_data, cfg.settings.bot_token)
        except InitDataError as exc:
            if cfg.settings.webapp_dev_mode:
                log.warning("initData не прошла проверку, dev-режим пропускает: %s", exc)
                return None
            raise HTTPException(403, f"initData отклонена: {exc}") from exc

        user = data.get("user")
        if cfg.settings.admin_ids and user and user["id"] not in cfg.settings.admin_ids:
            raise HTTPException(403, "нет доступа к дашборду")
        return user

    @app.get("/health")
    async def health() -> dict:
        return {
            "ok": True,
            "stats_cache": {"hits": cache.hits, "misses": cache.misses, "ttl": cache.ttl},
        }

    @app.get("/api/config")
    async def api_config() -> dict:
        return {
            "title": cfg.dashboard.title,
            "refresh_seconds": cfg.dashboard.refresh_seconds,
            "dev_mode": cfg.settings.webapp_dev_mode,
            "messages": [
                {"key": m.key, "delay_seconds": m.delay_seconds,
                 "preview": m.text.split("\n", 1)[0]}
                for m in cfg.funnel.messages
            ],
        }

    @app.get("/api/stats")
    async def api_stats(user: dict | None = Depends(current_user)) -> JSONResponse:
        data = await cache.get(lambda: db.stats(
            history_days=cfg.dashboard.history_days,
            message_keys=[m.key for m in cfg.funnel.messages],
        ))
        return JSONResponse({**data, "viewer": user})

    @app.post("/api/track/open")
    async def api_track_open(user: dict | None = Depends(current_user)) -> dict:
        if user:
            await db.log_event(user["id"], dbm.EV_WEBAPP_OPEN,
                               {"username": user.get("username")})
        return {"ok": True}

    @app.get("/")
    async def root() -> FileResponse:
        return FileResponse(WEBAPP_DIR / "index.html")

    app.mount("/webapp", StaticFiles(directory=WEBAPP_DIR, html=True), name="webapp")
    return app
