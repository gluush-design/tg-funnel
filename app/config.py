"""Загрузка config.yaml и .env в типизированные объекты."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class PhoneRequest:
    text: str
    button: str
    skip_button: str


@dataclass(frozen=True)
class BotTexts:
    welcome: str
    phone_request: PhoneRequest
    phone_saved: str
    phone_declined: str
    phone_already_saved: str
    dashboard_button: str
    dashboard_hint: str
    fallback: str


@dataclass(frozen=True)
class ScheduledMessage:
    key: str
    delay_seconds: int
    text: str


@dataclass(frozen=True)
class Funnel:
    start_from: str
    rearm_on_restart: bool
    messages: list[ScheduledMessage]

    def by_key(self, key: str) -> ScheduledMessage | None:
        return next((m for m in self.messages if m.key == key), None)


@dataclass(frozen=True)
class SchedulerSettings:
    tick_seconds: float
    batch_size: int
    max_attempts: int


@dataclass(frozen=True)
class DashboardSettings:
    title: str
    refresh_seconds: int
    history_days: int
    cache_seconds: float


@dataclass(frozen=True)
class Settings:
    """Секреты и рантайм-параметры, приходят из окружения."""

    bot_token: str
    db_path: Path
    web_host: str
    web_port: int
    public_url: str
    webapp_dev_mode: bool
    proxy: str = ""
    admin_ids: set[int] = field(default_factory=set)

    @property
    def webapp_url(self) -> str:
        """URL, который уезжает в Telegram как web_app.url. Пустой = кнопки не будет."""
        return f"{self.public_url.rstrip('/')}/webapp/" if self.public_url else ""


@dataclass(frozen=True)
class Config:
    bot: BotTexts
    funnel: Funnel
    scheduler: SchedulerSettings
    dashboard: DashboardSettings
    settings: Settings


def _load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} должен быть YAML-словарём")
    return data


def _parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for chunk in raw.replace(";", ",").split(","):
        chunk = chunk.strip()
        if chunk:
            ids.add(int(chunk))
    return ids


def _resolve_proxy() -> str:
    """Прокси до Telegram API.

    aiohttp, в отличие от urllib, не смотрит в HTTP_PROXY сам, поэтому адрес
    приходится доставать руками и отдавать сессии явно. Пригодится там, где
    api.telegram.org закрыт напрямую.
    """
    for name in ("TELEGRAM_PROXY", "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.getenv(name, "").strip()
        if value:
            return value
    return ""


def _resolve_db_path(raw: str) -> Path:
    """Относительный DB_PATH считаем от корня проекта, а не от текущей папки."""
    path = Path(raw).expanduser()
    return path if path.is_absolute() else ROOT / path


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "BOT_TOKEN не задан. Скопируй .env.example в .env и вставь токен от @BotFather."
        )
    return Settings(
        bot_token=token,
        db_path=_resolve_db_path(os.getenv("DB_PATH", "funnel.db")),
        web_host=os.getenv("WEB_HOST", "127.0.0.1"),
        web_port=int(os.getenv("WEB_PORT", "8080")),
        public_url=os.getenv("PUBLIC_URL", "").strip(),
        webapp_dev_mode=os.getenv("WEBAPP_DEV_MODE", "1") == "1",
        proxy=_resolve_proxy(),
        admin_ids=_parse_admin_ids(os.getenv("ADMIN_IDS", "")),
    )


def load_config(path: Path | None = None, *, with_settings: bool = True) -> Config:
    raw = _load_yaml(path or ROOT / "config.yaml")

    bot_raw = raw["bot"]
    phone_raw = bot_raw["phone_request"]
    bot = BotTexts(
        welcome=bot_raw["welcome"].strip(),
        phone_request=PhoneRequest(
            text=phone_raw["text"].strip(),
            button=phone_raw["button"],
            skip_button=phone_raw["skip_button"],
        ),
        phone_saved=bot_raw["phone_saved"].strip(),
        phone_declined=bot_raw["phone_declined"].strip(),
        phone_already_saved=bot_raw["phone_already_saved"].strip(),
        dashboard_button=bot_raw["dashboard_button"],
        dashboard_hint=bot_raw["dashboard_hint"].strip(),
        fallback=bot_raw["fallback"].strip(),
    )

    funnel_raw = raw["funnel"]
    start_from = funnel_raw.get("start_from", "phone_shared")
    if start_from not in {"start", "phone_shared"}:
        raise ValueError("funnel.start_from должен быть start или phone_shared")

    messages = [
        ScheduledMessage(
            key=str(item["key"]),
            delay_seconds=int(item["delay_seconds"]),
            text=item["text"].strip(),
        )
        for item in funnel_raw["messages"]
    ]
    if not messages:
        raise ValueError("funnel.messages пуст, воронке нечего отправлять")
    keys = [m.key for m in messages]
    if len(keys) != len(set(keys)):
        raise ValueError("funnel.messages содержит дублирующиеся key")

    funnel = Funnel(
        start_from=start_from,
        rearm_on_restart=bool(funnel_raw.get("rearm_on_restart", True)),
        messages=messages,
    )

    sched_raw = raw.get("scheduler", {})
    scheduler = SchedulerSettings(
        tick_seconds=float(sched_raw.get("tick_seconds", 1)),
        batch_size=int(sched_raw.get("batch_size", 50)),
        max_attempts=int(sched_raw.get("max_attempts", 3)),
    )

    dash_raw = raw.get("dashboard", {})
    dashboard = DashboardSettings(
        title=dash_raw.get("title", "Воронка регистраций"),
        refresh_seconds=int(dash_raw.get("refresh_seconds", 15)),
        history_days=int(dash_raw.get("history_days", 14)),
        cache_seconds=float(dash_raw.get("cache_seconds", 3)),
    )

    settings = load_settings() if with_settings else Settings(
        bot_token="test", db_path=ROOT / "funnel.db", web_host="127.0.0.1",
        web_port=8080, public_url="", webapp_dev_mode=True,
    )

    return Config(bot=bot, funnel=funnel, scheduler=scheduler,
                  dashboard=dashboard, settings=settings)
