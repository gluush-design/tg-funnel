"""Телеграм-бот воронки на aiogram 3."""

from __future__ import annotations

import html
import logging

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    WebAppInfo,
)

from . import db as dbm
from .config import Config
from .db import Database

log = logging.getLogger("bot")
router = Router()


def phone_keyboard(cfg: Config) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=cfg.bot.phone_request.button, request_contact=True)],
            [KeyboardButton(text=cfg.bot.phone_request.skip_button)],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def dashboard_keyboard(cfg: Config) -> InlineKeyboardMarkup | None:
    """Кнопка мини-аппа. Telegram принимает только https, локально её просто не будет."""
    url = cfg.settings.webapp_url
    if not url.startswith("https://"):
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(text=cfg.bot.dashboard_button, web_app=WebAppInfo(url=url))
        ]]
    )


async def send_dashboard_offer(message: Message, cfg: Config) -> None:
    kb = dashboard_keyboard(cfg)
    if kb:
        await message.answer(cfg.bot.dashboard_hint, reply_markup=kb)
    else:
        local = f"http://{cfg.settings.web_host}:{cfg.settings.web_port}/webapp/"
        await message.answer(
            f"{cfg.bot.dashboard_hint}\n\n"
            f"PUBLIC_URL не задан, поэтому кнопки мини-аппа нет. "
            f"Локально дашборд открывается тут: {local}"
        )


async def arm_funnel(db: Database, cfg: Config, tg_id: int, trigger: str) -> bool:
    """Ставит отложенные сообщения в очередь. False, если ставить не надо."""
    if cfg.funnel.start_from != trigger:
        return False
    if await db.has_pending_or_sent(tg_id):
        if not cfg.funnel.rearm_on_restart:
            return False
        await db.cancel_pending(tg_id)
    await db.schedule(tg_id, [(m.key, m.delay_seconds) for m in cfg.funnel.messages])
    log.info("armed funnel for %s by %s", tg_id, trigger)
    return True


@router.message(CommandStart())
async def on_start(message: Message, db: Database, cfg: Config) -> None:
    user = message.from_user
    is_new = await db.upsert_user({
        "tg_id": user.id,
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "language_code": user.language_code,
    })
    await db.log_event(user.id, dbm.EV_START, {"is_new": is_new})

    await message.answer(
        cfg.bot.welcome.format(first_name=html.escape(user.first_name or "друг")),
        reply_markup=ReplyKeyboardRemove(),
    )

    row = await db.get_user(user.id)
    if row and row["phone"]:
        await message.answer(cfg.bot.phone_already_saved.format(phone=row["phone"]))
        await arm_funnel(db, cfg, user.id, "phone_shared")
        await send_dashboard_offer(message, cfg)
    else:
        await message.answer(cfg.bot.phone_request.text, reply_markup=phone_keyboard(cfg))

    await arm_funnel(db, cfg, user.id, "start")


@router.message(F.contact)
async def on_contact(message: Message, db: Database, cfg: Config) -> None:
    contact = message.contact
    if contact.user_id != message.from_user.id:
        await message.answer("Нужен именно твой номер, чужой контакт не подойдёт.")
        return

    await db.set_phone(message.from_user.id, contact.phone_number)
    await db.log_event(message.from_user.id, dbm.EV_PHONE_SHARED, {"phone": contact.phone_number})
    await message.answer(
        cfg.bot.phone_saved.format(phone=contact.phone_number),
        reply_markup=ReplyKeyboardRemove(),
    )
    await arm_funnel(db, cfg, message.from_user.id, "phone_shared")
    await send_dashboard_offer(message, cfg)


@router.message(Command("dashboard"))
async def on_dashboard(message: Message, db: Database, cfg: Config) -> None:
    await db.log_event(message.from_user.id, "dashboard_command")
    await send_dashboard_offer(message, cfg)


@router.message(Command("stats"))
async def on_stats(message: Message, db: Database, cfg: Config) -> None:
    data = await db.stats(
        history_days=cfg.dashboard.history_days,
        message_keys=[m.key for m in cfg.funnel.messages],
    )
    t = data["totals"]
    sent = sum(v["sent"] for v in data["messages"].values())
    pending = sum(v["pending"] for v in data["messages"].values())
    await message.answer(
        f"<b>{cfg.dashboard.title}</b>\n\n"
        f"Стартов: {t['starts']}\n"
        f"Телефонов: {t['phones']} ({t['conversion']}%)\n"
        f"Отправлено сообщений: {sent}, в очереди: {pending}\n"
        f"Открытий дашборда: {t['webapp_opens']}"
    )


@router.message(F.text)
async def on_text(message: Message, db: Database, cfg: Config) -> None:
    if message.text.strip() == cfg.bot.phone_request.skip_button:
        await db.log_event(message.from_user.id, dbm.EV_PHONE_DECLINED)
        await message.answer(cfg.bot.phone_declined, reply_markup=ReplyKeyboardRemove())
        await arm_funnel(db, cfg, message.from_user.id, "phone_shared")
        await send_dashboard_offer(message, cfg)
        return
    await message.answer(cfg.bot.fallback)


def build_dispatcher(db: Database, cfg: Config) -> Dispatcher:
    dp = Dispatcher()
    dp["db"] = db
    dp["cfg"] = cfg
    dp.include_router(router)
    return dp


def build_bot(cfg: Config) -> Bot:
    from aiogram.client.default import DefaultBotProperties
    from aiogram.client.session.aiohttp import AiohttpSession

    session = AiohttpSession(proxy=cfg.settings.proxy) if cfg.settings.proxy else None
    if cfg.settings.proxy:
        log.info("Telegram API через прокси %s", cfg.settings.proxy)
    return Bot(
        cfg.settings.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode="HTML"),
    )
