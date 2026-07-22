import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest

from app.security import InitDataError, parse_init_data

TOKEN = "123456:TEST-TOKEN"


def make_init_data(token=TOKEN, **overrides) -> str:
    fields = {
        "auth_date": str(int(time.time())),
        "query_id": "AAF",
        "user": json.dumps({"id": 42, "username": "tester"}, separators=(",", ":")),
    }
    fields.update(overrides)
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def test_valid_init_data_passes():
    data = parse_init_data(make_init_data(), TOKEN)
    assert data["user"]["id"] == 42
    assert data["user"]["username"] == "tester"


def test_tampered_payload_rejected():
    raw = make_init_data()
    tampered = raw.replace("tester", "hacker")
    with pytest.raises(InitDataError, match="подпись"):
        parse_init_data(tampered, TOKEN)


def test_wrong_token_rejected():
    with pytest.raises(InitDataError, match="подпись"):
        parse_init_data(make_init_data(token="999:OTHER"), TOKEN)


def test_missing_hash_rejected():
    with pytest.raises(InitDataError, match="hash"):
        parse_init_data("user=%7B%7D&auth_date=1", TOKEN)


def test_stale_init_data_rejected():
    old = make_init_data(auth_date=str(int(time.time()) - 7200))
    with pytest.raises(InitDataError, match="протух"):
        parse_init_data(old, TOKEN, max_age_seconds=3600)


def test_empty_init_data_rejected():
    with pytest.raises(InitDataError):
        parse_init_data("", TOKEN)
