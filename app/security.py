"""Проверка Telegram WebApp initData.

Алгоритм из документации Telegram: secret = HMAC_SHA256("WebAppData", bot_token),
дальше HMAC_SHA256(secret, data_check_string) сравнивается с полем hash.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl


class InitDataError(Exception):
    pass


def parse_init_data(init_data: str, bot_token: str, *, max_age_seconds: int = 86400) -> dict:
    """Валидирует подпись и возвращает распарсенный payload с ключом `user`."""
    if not init_data:
        raise InitDataError("initData пуст")

    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        raise InitDataError("в initData нет поля hash")

    data_check_string = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, data_check_string.encode(), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected, received_hash):
        raise InitDataError("подпись initData не сошлась")

    auth_date = int(pairs.get("auth_date", "0"))
    if max_age_seconds and auth_date and time.time() - auth_date > max_age_seconds:
        raise InitDataError("initData протух")

    result: dict = dict(pairs)
    if "user" in pairs:
        result["user"] = json.loads(pairs["user"])
    return result
