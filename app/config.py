from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


def load_env_file(path: str | None) -> None:
    """Tiny .env loader (no extra dependency). Real env vars win."""
    if not path:
        return
    p = Path(path)
    if not p.is_file():
        raise SystemExit(f"Env file not found: {path}")
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: frozenset[int]
    tz: ZoneInfo
    tz_label: str
    db_path: str
    banner_path: str
    winner_note: str
    update_interval: float

    @classmethod
    def load(cls, env_file: str | None = None) -> "Config":
        load_env_file(env_file)
        token = os.environ.get("BOT_TOKEN", "").strip()
        if not token or "your-token" in token:
            raise SystemExit("BOT_TOKEN is missing. Put it in your .env file.")
        ids = set()
        for part in os.environ.get("ADMIN_IDS", "").split(","):
            part = part.strip()
            if part:
                try:
                    ids.add(int(part))
                except ValueError:
                    raise SystemExit(f"ADMIN_IDS has a non-numeric value: {part!r}")
        tz_name = os.environ.get("TIMEZONE", "Australia/Brisbane").strip()
        return cls(
            bot_token=token,
            admin_ids=frozenset(ids),
            tz=ZoneInfo(tz_name),
            tz_label=os.environ.get("TIMEZONE_LABEL", "AEST (Queensland)").strip(),
            db_path=os.environ.get("DB_PATH", "giveaways.db").strip(),
            banner_path=os.environ.get("BANNER_PATH", "").strip(),
            winner_note=os.environ.get(
                "WINNER_NOTE", "Congrats! 🎉 An admin will be in touch to sort your prize."
            ).strip(),
            update_interval=float(os.environ.get("UPDATE_INTERVAL", "8")),
        )
