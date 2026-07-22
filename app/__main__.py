"""Точка входа: бот, планировщик и веб-сервер мини-аппа в одном процессе.

    python -m app            # всё сразу
    python -m app --only web # только дашборд (удобно смотреть без токена)
    python -m app --only bot # только бот с планировщиком
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys

import uvicorn

from .bot import build_bot, build_dispatcher
from .config import load_config
from .db import Database
from .scheduler import run_scheduler
from .web import create_app

log = logging.getLogger("main")


def setup_logging(level: str = "INFO") -> None:
    # Консоль Windows по умолчанию не в UTF-8, и русский лог превращается в кашу
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)-9s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def amain(only: str) -> None:
    cfg = load_config()
    db = Database(cfg.settings.db_path)
    await db.connect()
    log.info("база: %s", cfg.settings.db_path)

    stop = asyncio.Event()
    tasks: list[asyncio.Task] = []
    bot = None

    if only in {"all", "bot"}:
        bot = build_bot(cfg)
        dp = build_dispatcher(db, cfg)
        me = await bot.get_me()
        log.info("бот @%s на связи", me.username)
        tasks.append(asyncio.create_task(dp.start_polling(bot, handle_signals=False),
                                         name="polling"))
        tasks.append(asyncio.create_task(run_scheduler(bot, db, cfg, stop),
                                         name="scheduler"))

    if only in {"all", "web"}:
        server = uvicorn.Server(uvicorn.Config(
            create_app(db, cfg),
            host=cfg.settings.web_host,
            port=cfg.settings.web_port,
            log_level="warning",
        ))
        log.info("дашборд: http://%s:%s/webapp/",
                 cfg.settings.web_host, cfg.settings.web_port)
        if cfg.settings.public_url:
            log.info("web_app.url для Telegram: %s", cfg.settings.webapp_url)
        else:
            log.warning("PUBLIC_URL пуст: кнопки мини-аппа в боте не будет, "
                        "дашборд смотрим в браузере")
        tasks.append(asyncio.create_task(server.serve(), name="uvicorn"))

    try:
        await asyncio.gather(*tasks)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if bot is not None:
            await bot.session.close()
        await db.close()
        log.info("выключились чисто")


def main() -> None:
    parser = argparse.ArgumentParser(prog="app", description="Мини-воронка регистраций в Telegram")
    parser.add_argument("--only", choices=["all", "bot", "web"], default="all")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    setup_logging(args.log_level)
    try:
        asyncio.run(amain(args.only))
    except KeyboardInterrupt:
        pass
    except RuntimeError as exc:
        log.error("%s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
