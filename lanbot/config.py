"""Configuration from environment variables. Only DISCORD_TOKEN is required."""

from __future__ import annotations

import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConfigError(Exception):
    pass


def _int(env: dict[str, str], name: str, default: int, minimum: int = 0) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}, got {value}")
    return value


def _bool(env: dict[str, str], name: str, default: bool) -> bool:
    raw = env.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")


@dataclass(frozen=True)
class Config:
    token: str
    db_path: str
    timezone: ZoneInfo
    admin_role: str | None
    veto_limit: int
    veto_threshold: int
    pool_size: int
    vote_lead_minutes: int
    slot_minutes: int
    rating_grace_minutes: int
    feedback_days: int
    ratings_public: bool
    guild_id: int | None
    store_lookup: bool = True
    end_reminder_minutes: int = 5
    tag_everyone: bool = True

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        env = dict(os.environ if env is None else env)
        token = env.get("DISCORD_TOKEN", "").strip()
        if not token:
            raise ConfigError("DISCORD_TOKEN is not set")
        tz_name = env.get("TZ", "").strip() or "UTC"
        try:
            tz = ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigError(f"TZ {tz_name!r} is not a known time zone") from exc
        return cls(
            token=token,
            db_path=env.get("DB_PATH", "").strip() or "/data/lanbot.sqlite3",
            timezone=tz,
            admin_role=env.get("ADMIN_ROLE", "").strip() or None,
            veto_limit=_int(env, "VETO_LIMIT", 2),
            veto_threshold=_int(env, "VETO_THRESHOLD", 1, minimum=1),
            # Discord allows at most 25 buttons per message.
            pool_size=min(_int(env, "POOL_SIZE", 20, minimum=1), 25),
            vote_lead_minutes=_int(env, "VOTE_LEAD_MINUTES", 30),
            slot_minutes=_int(env, "SLOT_MINUTES", 60, minimum=5),
            rating_grace_minutes=_int(env, "RATING_GRACE_MINUTES", 30),
            feedback_days=_int(env, "FEEDBACK_DAYS", 7),
            ratings_public=_bool(env, "RATINGS_PUBLIC", False),
            guild_id=_int(env, "GUILD_ID", 0) or None,
            store_lookup=_bool(env, "STORE_LOOKUP", True),
            end_reminder_minutes=_int(env, "END_REMINDER_MINUTES", 5),
            tag_everyone=_bool(env, "TAG_EVERYONE", True),
        )
