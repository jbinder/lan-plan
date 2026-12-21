from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from lanbot.config import Config, ConfigError
from lanbot.service import UserError
from lanbot.timeparse import parse_end, parse_start

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 19, 15, 0, tzinfo=timezone.utc)


def test_only_token_is_required():
    config = Config.from_env({"DISCORD_TOKEN": "x"})
    assert config.veto_limit == 2
    assert config.veto_threshold == 1
    assert config.pool_size == 20
    assert config.vote_lead_minutes == 30
    assert config.ratings_public is False
    assert config.db_path == "/data/lanbot.sqlite3"
    assert config.guild_id is None


def test_missing_token_fails():
    with pytest.raises(ConfigError, match="DISCORD_TOKEN"):
        Config.from_env({})


def test_bad_values_fail_clearly():
    with pytest.raises(ConfigError, match="VETO_LIMIT"):
        Config.from_env({"DISCORD_TOKEN": "x", "VETO_LIMIT": "two"})
    with pytest.raises(ConfigError, match="TZ"):
        Config.from_env({"DISCORD_TOKEN": "x", "TZ": "Mars/Base"})
    with pytest.raises(ConfigError, match="RATINGS_PUBLIC"):
        Config.from_env({"DISCORD_TOKEN": "x", "RATINGS_PUBLIC": "maybe"})


def test_pool_size_capped_at_discord_button_limit():
    assert Config.from_env({"DISCORD_TOKEN": "x", "POOL_SIZE": "99"}).pool_size == 25


@pytest.mark.parametrize("text", ["2026-12-27 14:00", "27.12.2026 14:00", "27.12. 14:00", "27.12 14:00"])
def test_parse_start_formats(text):
    assert parse_start(text, BERLIN, NOW) == datetime(2026, 12, 27, 14, 0, tzinfo=BERLIN)


def test_short_date_in_the_past_means_next_year():
    assert parse_start("02.01. 14:00", BERLIN, NOW).year == 2027


def test_parse_start_rejects_garbage():
    with pytest.raises(UserError, match="couldn't read"):
        parse_start("tomorrow", BERLIN, NOW)


def test_parse_end_same_day_and_over_midnight():
    start = datetime(2026, 12, 27, 22, 0, tzinfo=BERLIN)
    assert parse_end("23:30", start) == datetime(2026, 12, 27, 23, 30, tzinfo=BERLIN)
    assert parse_end("01:00", start) == datetime(2026, 12, 28, 1, 0, tzinfo=BERLIN)
    with pytest.raises(UserError):
        parse_end("25:00", start)


def test_24_00_means_midnight_after_the_start():
    start = datetime(2026, 12, 27, 14, 0, tzinfo=BERLIN)
    assert parse_end("24:00", start) == datetime(2026, 12, 28, 0, 0, tzinfo=BERLIN)


def test_slot_minutes_default_and_minimum():
    assert Config.from_env({"DISCORD_TOKEN": "x"}).slot_minutes == 60
    with pytest.raises(ConfigError, match="SLOT_MINUTES"):
        Config.from_env({"DISCORD_TOKEN": "x", "SLOT_MINUTES": "2"})


@pytest.mark.parametrize("text", ["9999-12-31 00:00", "0001-01-01 00:00", "01.01.2099 12:00"])
def test_parse_start_rejects_far_away_dates(text):
    with pytest.raises(UserError, match="too far away"):
        parse_start(text, BERLIN, NOW)


def test_parse_end_rejects_far_away_dates():
    start = parse_start("2026-12-27 14:00", BERLIN, NOW)
    with pytest.raises(UserError, match="too far away"):
        parse_end("9999-12-31 00:00", start)
