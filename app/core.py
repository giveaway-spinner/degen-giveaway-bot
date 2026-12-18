"""Pure helpers: formatting, parsing, drawing. No Telegram or database calls."""
from __future__ import annotations

import html
import random
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MONTHS = [
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
]
STATUS_LABEL = {"active": "Active", "ended": "Ended", "cancelled": "Cancelled"}

MIN_DURATION = timedelta(minutes=1)
MAX_DURATION = timedelta(days=60)


def esc(text: str) -> str:
    return html.escape(text or "", quote=False)


def format_end(dt: datetime, label: str) -> str:
    """11 December 2026 at 10:36 PM AEST (Queensland)"""
    hour12 = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{dt.day} {MONTHS[dt.month - 1]} {dt.year} at {hour12}:{dt.minute:02d} {ampm} {label}"


def build_post(
    *,
    title: str,
    prize: str,
    description: str,
    winners: int,
    count: int,
    end_dt: datetime,
    status: str,
    label: str,
) -> str:
    lines = [
        "🎉 <b>GIVEAWAY TIME!</b> 🎉",
        "",
        f"<b>{esc(title)}</b>",
        "",
        f"🏆 Prize: {esc(prize)}",
        "",
    ]
    if description:
        lines += ["📝 Description:", esc(description), ""]
    lines += [
        f"👑 Winners: {winners}",
        f"👥 Participants: {count}",
        f"⏰ Ends: {format_end(end_dt, label)}",
        f"📌 Status: {STATUS_LABEL.get(status, status)}",
    ]
    if status == "active":
        lines += [
            "",
            "You must be a member of this group or channel to enter.",
            "Press the button below to enter!",
        ]
    elif status == "ended":
        lines += ["", "This giveaway has ended. Thanks for entering! 🙌"]
    elif status == "cancelled":
        lines += ["", "This giveaway was cancelled."]
    return "\n".join(lines)


def mention(user_id: int, first_name: str | None, username: str | None) -> str:
    if username:
        return f"@{username}"
    name = esc(first_name or "Winner")
    return f'<a href="tg://user?id={user_id}">{name}</a>'


def build_winners_post(
    *, title: str, prize: str, winner_mentions: list[str], note: str, reroll: bool = False
) -> str:
    if not winner_mentions:
        return (
            f"🏆 <b>GIVEAWAY ENDED</b> 🏆\n\n<b>{esc(title)}</b>\n\n"
            "😔 No valid entries, so no winners this time."
        )
    head = "🔁 <b>REROLL</b> 🔁" if reroll else "🏆 <b>GIVEAWAY ENDED</b> 🏆"
    lines = [head, "", f"<b>{esc(title)}</b>", f"🎁 Prize: {esc(prize)}", "", "👑 Winners:"]
    lines += [f"{i}. {m}" for i, m in enumerate(winner_mentions, 1)]
    if note:
        lines += ["", esc(note)]
    return "\n".join(lines)


def chunk_text(text: str, limit: int = 3800) -> list[str]:
    """Split on line breaks so long winner lists fit Telegram's 4096 limit."""
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit and cur:
            chunks.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + line
    if cur:
        chunks.append(cur)
    return chunks


def draw_order(user_ids: list[int], rng: random.Random | None = None) -> list[int]:
    """Return entrants in random order. Walk the list until enough eligible winners."""
    rng = rng or random.SystemRandom()
    order = list(user_ids)
    rng.shuffle(order)
    return order


_REL = re.compile(
    r"^\s*(?:(\d+)\s*d(?:ays?)?)?\s*(?:(\d+)\s*h(?:ours?|rs?)?)?\s*(?:(\d+)\s*m(?:ins?|inutes?)?)?\s*$",
    re.I,
)
_ABS = re.compile(
    r"^\s*(?:(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\s+)?(\d{1,2}):(\d{2})\s*(am|pm)?\s*$", re.I
)

HELP_TIME = (
    "Send how long it runs or the exact end time:\n"
    "• <code>2h</code>, <code>1d 6h</code>, <code>90m</code>\n"
    "• <code>25/12 8:00pm</code> or <code>25/12/2026 20:00</code>\n"
    "• just a time like <code>9:30pm</code> for later today"
)


def parse_end(text: str, now: datetime, tz: ZoneInfo) -> datetime:
    """Parse an end time (in tz) from relative or absolute text. Raises ValueError."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Send an end time.")
    now = now.astimezone(tz)

    m = _REL.match(text)
    if m and any(m.groups()):
        d, h, mi = (int(x) if x else 0 for x in m.groups())
        end = now + timedelta(days=d, hours=h, minutes=mi)
    else:
        a = _ABS.match(text)
        if not a:
            raise ValueError("Couldn't read that time.")
        day, month, year, hh, mm, ampm = a.groups()
        hh, mm = int(hh), int(mm)
        if ampm:
            if not 1 <= hh <= 12:
                raise ValueError("Hour must be 1-12 with am/pm.")
            hh = hh % 12 + (12 if ampm.lower() == "pm" else 0)
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError("That isn't a valid time.")
        try:
            if day:
                y = int(year) if year else now.year
                if y < 100:
                    y += 2000
                end = datetime(y, int(month), int(day), hh, mm, tzinfo=tz)
            else:
                end = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        except ValueError:
            raise ValueError("That date doesn't exist.")

    if end < now + MIN_DURATION:
        raise ValueError("That time is in the past (or under a minute away).")
    if end > now + MAX_DURATION:
        raise ValueError("Max length is 60 days.")
    return end.replace(second=0, microsecond=0) if end.second else end
