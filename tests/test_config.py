import copy

import pytest
import yaml

from app.config import ROOT, load_config

BASE = {
    "bot": {
        "welcome": "hi {first_name}",
        "phone_request": {"text": "t", "button": "b", "skip_button": "s"},
        "phone_saved": "ok {phone}",
        "phone_declined": "no",
        "phone_already_saved": "have {phone}",
        "dashboard_button": "d",
        "dashboard_hint": "h",
        "fallback": "f",
    },
    "funnel": {
        "start_from": "phone_shared",
        "messages": [
            {"key": "a", "delay_seconds": 10, "text": "one"},
            {"key": "b", "delay_seconds": 60, "text": "two"},
        ],
    },
}


def write(tmp_path, mutate=None):
    data = copy.deepcopy(BASE)
    if mutate:
        mutate(data)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def test_real_config_matches_the_brief():
    cfg = load_config(ROOT / "config.yaml", with_settings=False)
    assert len(cfg.funnel.messages) == 2, "по заданию ровно два сообщения по расписанию"
    assert [m.delay_seconds for m in cfg.funnel.messages] == [10, 60]
    assert "{first_name}" in cfg.bot.welcome
    assert cfg.funnel.by_key("tip_1") is not None


def test_defaults_fill_optional_sections(tmp_path):
    cfg = load_config(write(tmp_path), with_settings=False)
    assert cfg.scheduler.tick_seconds == 1
    assert cfg.scheduler.max_attempts == 3
    assert cfg.dashboard.history_days == 14
    assert cfg.funnel.rearm_on_restart is True


def test_duplicate_keys_rejected(tmp_path):
    def mutate(d):
        d["funnel"]["messages"][1]["key"] = "a"

    with pytest.raises(ValueError, match="дублирующиеся"):
        load_config(write(tmp_path, mutate), with_settings=False)


def test_bad_start_from_rejected(tmp_path):
    def mutate(d):
        d["funnel"]["start_from"] = "whenever"

    with pytest.raises(ValueError, match="start_from"):
        load_config(write(tmp_path, mutate), with_settings=False)


def test_empty_messages_rejected(tmp_path):
    def mutate(d):
        d["funnel"]["messages"] = []

    with pytest.raises(ValueError, match="пуст"):
        load_config(write(tmp_path, mutate), with_settings=False)
