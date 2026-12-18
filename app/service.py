"""Giveaway logic that talks to Telegram. Kept separate from handlers so it can be tested."""
from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime

from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import (
    FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, ReplyParameters,
)

from . import core
from .config import Config
from .db import DB

log = logging.getLogger("giveaway")

MEMBER_STATUSES = {ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.MEMBER}


def join_keyboard(gid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🎉 Participate", callback_data=f"gw:{gid}")]]
    )


class GiveawayService:
    def __init__(self, bot: Bot, db: DB, cfg: Config, rng: random.Random | None = None):
        self.bot, self.db, self.cfg = bot, db, cfg
        self.rng = rng or random.SystemRandom()
        self.dirty: set[int] = set()

    # ---------- helpers ----------
    def now(self) -> datetime:
        return datetime.now(self.cfg.tz)

    def render(self, g: dict, count: int | None = None) -> str:
        return core.build_post(
            title=g["title"],
            prize=g["prize"],
            description=g["description"],
            winners=g["winners"],
            count=self.db.count_entries(g["id"]) if count is None else count,
            end_dt=datetime.fromtimestamp(g["end_ts"], self.cfg.tz),
            status=g["status"],
            label=self.cfg.tz_label,
        )

    async def is_member(self, chat_id: int, user_id: int) -> bool:
        try:
            m = await self.bot.get_chat_member(chat_id, user_id)
        except (TelegramBadRequest, TelegramForbiddenError):
            return False
        if m.status in MEMBER_STATUSES:
            return True
        return m.status == ChatMemberStatus.RESTRICTED and bool(getattr(m, "is_member", False))

    async def check_destination(self, chat_id: int | str):
        """Return (chat, error_message). Bot must be an admin that can post."""
        try:
            chat = await self.bot.get_chat(chat_id)
        except (TelegramBadRequest, TelegramForbiddenError):
            return None, "I can't find that chat. Add me to it first, then try again."
        try:
            me = await self.bot.get_chat_member(chat.id, self.bot.id)
        except (TelegramBadRequest, TelegramForbiddenError):
            return None, "I'm not in that chat. Add me as an admin first."
        if me.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR):
            return None, "Make me an admin there first (I need it to check who is a member), then try again."
        if chat.type == "channel" and not getattr(me, "can_post_messages", True):
            return None, "Give me the 'Post messages' permission in that channel, then try again."
        return chat, None

    # ---------- publish ----------
    async def publish(self, *, chat_id: int, title: str, prize: str, description: str,
                      winners: int, end_ts: int, created_by: int, photo) -> int:
        gid = self.db.create(
            chat_id=chat_id, title=title, prize=prize, description=description,
            winners=winners, end_ts=end_ts, created_by=created_by, has_photo=photo is not None,
        )
        g = self.db.get(gid)
        text = self.render(g, count=0)
        try:
            if photo is not None:
                msg = await self.bot.send_photo(chat_id, photo, caption=text, reply_markup=join_keyboard(gid))
            else:
                msg = await self.bot.send_message(chat_id, text, reply_markup=join_keyboard(gid))
        except Exception:
            self.db.delete(gid)
            raise
        self.db.set_message(gid, msg.message_id)
        return gid

    def banner_photo(self):
        if self.cfg.banner_path:
            return FSInputFile(self.cfg.banner_path)
        return None

    # ---------- live post ----------
    async def refresh(self, gid: int) -> None:
        g = self.db.get(gid)
        if not g or not g["message_id"]:
            return
        text = self.render(g)
        kb = join_keyboard(gid) if g["status"] == "active" else None
        for attempt in range(2):
            try:
                if g["has_photo"]:
                    await self.bot.edit_message_caption(
                        chat_id=g["chat_id"], message_id=g["message_id"], caption=text, reply_markup=kb
                    )
                else:
                    await self.bot.edit_message_text(
                        text=text, chat_id=g["chat_id"], message_id=g["message_id"], reply_markup=kb
                    )
                return
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except TelegramBadRequest as e:
                if "not modified" not in str(e).lower():
                    log.warning("refresh %s failed: %s", gid, e)
                return
            except TelegramForbiddenError as e:
                log.warning("refresh %s forbidden: %s", gid, e)
                return

    # ---------- entering ----------
    async def enter(self, gid: int, user) -> tuple[str, bool]:
        """Returns (toast text, show_alert)."""
        g = self.db.get(gid)
        if not g or g["status"] != "active" or g["end_ts"] <= int(self.now().timestamp()):
            return "This giveaway has ended.", True
        if user.is_bot:
            return "Bots can't enter.", True
        if not await self.is_member(g["chat_id"], user.id):
            return "You must be a member of this group or channel to enter.", True
        if self.db.add_entry(gid, user.id, user.first_name, user.username):
            self.dirty.add(gid)
            return "🎉 You're in! Good luck.", False
        return "You've already entered ✅", False

    # ---------- drawing ----------
    def _mention(self, entry: dict) -> str:
        return core.mention(entry["user_id"], entry.get("first_name"), entry.get("username"))

    async def _draw(self, g: dict, how_many: int, exclude: set[int]) -> list[dict]:
        entries = {e["user_id"]: e for e in self.db.entries(g["id"]) if e["user_id"] not in exclude}
        picked: list[dict] = []
        for uid in core.draw_order(list(entries), self.rng):
            if len(picked) >= how_many:
                break
            if await self.is_member(g["chat_id"], uid):
                picked.append(entries[uid])
            await asyncio.sleep(0.05)
        return picked

    async def _announce(self, g: dict, text: str) -> None:
        for chunk in core.chunk_text(text):
            await self.bot.send_message(
                g["chat_id"], chunk,
                reply_parameters=ReplyParameters(message_id=g["message_id"], allow_sending_without_reply=True),
            )

    async def finish(self, gid: int) -> list[dict] | None:
        """End a giveaway and draw winners. None if it wasn't active."""
        if not self.db.set_status(gid, "ended", only_if="active"):
            return None
        g = self.db.get(gid)
        winners = await self._draw(g, g["winners"], exclude=set())
        for w in winners:
            self.db.add_winner(gid, w["user_id"], 0)
        await self.refresh(gid)
        post = core.build_winners_post(
            title=g["title"], prize=g["prize"],
            winner_mentions=[self._mention(w) for w in winners], note=self.cfg.winner_note,
        )
        await self._announce(g, post)
        await self._tell_creator(g, winners)
        return winners

    async def reroll(self, gid: int) -> list[dict] | None:
        g = self.db.get(gid)
        if not g or g["status"] != "ended":
            return None
        exclude = set(self.db.winner_ids(gid))
        new = await self._draw(g, 1, exclude)
        rnd = self.db.max_round(gid) + 1
        for w in new:
            self.db.add_winner(gid, w["user_id"], rnd)
        post = core.build_winners_post(
            title=g["title"], prize=g["prize"],
            winner_mentions=[self._mention(w) for w in new], note=self.cfg.winner_note, reroll=True,
        )
        await self._announce(g, post)
        await self._tell_creator(g, new, reroll=True)
        return new

    async def cancel(self, gid: int) -> bool:
        if not self.db.set_status(gid, "cancelled", only_if="active"):
            return False
        await self.refresh(gid)
        return True

    async def _tell_creator(self, g: dict, winners: list[dict], reroll: bool = False) -> None:
        lines = [f"{'🔁 Reroll for' if reroll else '✅'} giveaway #{g['id']} ({core.esc(g['title'])})"]
        if winners:
            for w in winners:
                tag = f"@{w['username']}" if w.get("username") else core.esc(w.get("first_name") or "no name")
                lines.append(f"• {tag} (ID {w['user_id']})")
        else:
            lines.append("No valid entries.")
        try:
            await self.bot.send_message(g["created_by"], "\n".join(lines))
        except (TelegramBadRequest, TelegramForbiddenError):
            pass

    # ---------- background loops ----------
    async def scheduler_loop(self) -> None:
        while True:
            try:
                for gid in self.db.due(int(self.now().timestamp())):
                    await self.finish(gid)
            except Exception:
                log.exception("scheduler error")
            await asyncio.sleep(5)

    async def refresher_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.update_interval)
            for gid in list(self.dirty):
                self.dirty.discard(gid)
                try:
                    await self.refresh(gid)
                except Exception:
                    log.exception("refresh error")
