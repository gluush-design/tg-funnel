"""Воркер отложенных сообщений.

Очередь лежит в таблице outbox, а не в памяти процесса. Поэтому перезапуск
бота не теряет запланированные сообщения: воркер поднимется и разберёт всё,
что просрочилось, пока процесс лежал.
"""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter

from . import db as dbm
from .config import Config
from .db import Database

log = logging.getLogger("scheduler")


async def _deliver(bot: Bot, db: Database, cfg: Config, row) -> None:
    message = cfg.funnel.by_key(row["message_key"])
    if message is None:
        # ключ выпилили из конфига между запусками, молча закрываем задачу
        await db.mark_attempt_failed(row["id"], "нет такого key в config.yaml",
                                     max_attempts=1)
        return

    try:
        await bot.send_message(row["tg_id"], message.text)
    except TelegramRetryAfter as exc:
        log.warning("flood control, ждём %s c", exc.retry_after)
        await asyncio.sleep(exc.retry_after)
        raise
    except TelegramForbiddenError as exc:
        # пользователь заблокировал бота, ретраить бессмысленно
        await db.mark_attempt_failed(row["id"], str(exc), max_attempts=1)
        await db.log_event(row["tg_id"], dbm.EV_MESSAGE_FAILED,
                           {"key": row["message_key"], "reason": "blocked"})
        return

    await db.mark_sent(row["id"])
    await db.log_event(row["tg_id"], dbm.EV_MESSAGE_SENT, {"key": row["message_key"]})
    log.info("sent %s to %s", row["message_key"], row["tg_id"])


async def run_scheduler(bot: Bot, db: Database, cfg: Config, stop: asyncio.Event) -> None:
    log.info("scheduler запущен, тик %.1f c", cfg.scheduler.tick_seconds)
    while not stop.is_set():
        backlog = False
        try:
            due = await db.take_due(cfg.scheduler.batch_size)
            # Полная пачка означает, что очередь длиннее батча: досыпать секунду
            # перед следующим заходом значит растянуть разбор завала на минуты.
            backlog = len(due) >= cfg.scheduler.batch_size
            for row in due:
                try:
                    await _deliver(bot, db, cfg, row)
                except Exception as exc:  # noqa: BLE001 - ретрай решает статус
                    status = await db.mark_attempt_failed(
                        row["id"], repr(exc), cfg.scheduler.max_attempts
                    )
                    log.warning("доставка %s -> %s: %s", row["id"], status, exc)
                    if status == "failed":
                        await db.log_event(row["tg_id"], dbm.EV_MESSAGE_FAILED,
                                           {"key": row["message_key"], "error": repr(exc)})
        except Exception:  # noqa: BLE001 - воркер не должен умирать
            log.exception("тик планировщика упал")
            backlog = False

        if backlog:
            await asyncio.sleep(0)  # уступаем луп и сразу берём следующую пачку
            continue
        try:
            await asyncio.wait_for(stop.wait(), timeout=cfg.scheduler.tick_seconds)
        except asyncio.TimeoutError:
            pass
    log.info("scheduler остановлен")
