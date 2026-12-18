from __future__ import annotations

import argparse
import asyncio
import csv
import io
import logging
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, KeyboardButtonRequestChat, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove,
)

from . import core
from .config import Config
from .db import DB
from .service import GiveawayService

log = logging.getLogger("giveaway")

LIMITS = {"title": 60, "prize": 100, "description": 400}

HELP_TEXT = (
    "<b>Giveaway bot</b>\n\n"
    "Admins create giveaways with /giveaway. Members of the destination group or channel "
    "press 🎉 <b>Participate</b> under the announcement. Each person can enter once.\n\n"
    "<b>Admin commands</b>\n"
    "/giveaway - create a giveaway\n"
    "/giveaways - list active giveaways\n"
    "/end &lt;id&gt; - end now and draw winners\n"
    "/reroll &lt;id&gt; - pick one extra winner\n"
    "/stop &lt;id&gt; - cancel a giveaway\n"
    "/export &lt;id&gt; - entrants as a CSV\n"
    "/cancel - abort the giveaway you're creating\n"
    "/id - show your Telegram ID\n"
    "/chatid - send in a group to get the group's ID\n\n"
    "All times are {label}."
)


class Create(StatesGroup):
    dest = State()
    title = State()
    prize = State()
    desc = State()
    winners = State()
    ends = State()
    banner = State()
    confirm = State()


def build_router(svc: GiveawayService) -> Router:
    r = Router()
    cfg = svc.cfg
    private = F.chat.type == "private"

    def is_admin(user_id: int) -> bool:
        return user_id in cfg.admin_ids

    async def admin_only(m: Message) -> bool:
        if is_admin(m.from_user.id):
            return True
        await m.answer("Admins only. Send /id and give that number to whoever runs this bot.")
        return False

    # ---------------- general ----------------
    @r.message(Command("start", "help"), private)
    async def start(m: Message):
        await m.answer(HELP_TEXT.format(label=cfg.tz_label))

    @r.message(Command("id"), private)
    async def my_id(m: Message):
        await m.answer(f"Your Telegram ID: <code>{m.from_user.id}</code>")

    @r.message(Command("chatid"))
    async def chat_id(m: Message):
        # Works in groups too: send /chatid in the group to get its ID.
        await m.answer(f"This chat's ID: <code>{m.chat.id}</code>")

    @r.message(Command("cancel"), private, StateFilter("*"))
    async def cancel_flow(m: Message, state: FSMContext):
        if await state.get_state() is None:
            await m.answer("Nothing to cancel.")
            return
        await state.clear()
        await m.answer("Cancelled.", reply_markup=ReplyKeyboardRemove())

    # ---------------- entering (button press) ----------------
    @r.callback_query(F.data.startswith("gw:"))
    async def on_participate(cb: CallbackQuery):
        try:
            gid = int(cb.data.split(":", 1)[1])
        except ValueError:
            await cb.answer()
            return
        text, alert = await svc.enter(gid, cb.from_user)
        await cb.answer(text, show_alert=alert)

    # ---------------- admin: lists / actions ----------------
    def parse_id(command: CommandObject) -> int | None:
        try:
            return int((command.args or "").strip().lstrip("#"))
        except ValueError:
            return None

    @r.message(Command("giveaways"), private)
    async def list_active(m: Message):
        if not await admin_only(m):
            return
        rows = svc.db.list_active()
        if not rows:
            await m.answer("No active giveaways.")
            return
        lines = []
        for g in rows:
            end = core.format_end(datetime.fromtimestamp(g["end_ts"], cfg.tz), cfg.tz_label)
            lines.append(
                f"#{g['id']} <b>{core.esc(g['title'])}</b> - {svc.db.count_entries(g['id'])} entries\n"
                f"   ends {end}"
            )
        await m.answer("\n\n".join(lines))

    @r.message(Command("end"), private)
    async def end_now(m: Message, command: CommandObject):
        if not await admin_only(m):
            return
        gid = parse_id(command)
        if gid is None:
            await m.answer("Usage: /end &lt;id&gt;")
            return
        res = await svc.finish(gid)
        await m.answer("Ended and winners announced." if res is not None else "That giveaway isn't active.")

    @r.message(Command("reroll"), private)
    async def reroll(m: Message, command: CommandObject):
        if not await admin_only(m):
            return
        gid = parse_id(command)
        if gid is None:
            await m.answer("Usage: /reroll &lt;id&gt;")
            return
        res = await svc.reroll(gid)
        if res is None:
            await m.answer("That giveaway hasn't ended yet (or doesn't exist).")
        elif not res:
            await m.answer("No more eligible entrants to pick from.")
        else:
            await m.answer("New winner announced.")

    @r.message(Command("stop"), private)
    async def stop(m: Message, command: CommandObject):
        if not await admin_only(m):
            return
        gid = parse_id(command)
        if gid is None:
            await m.answer("Usage: /stop &lt;id&gt;")
            return
        await m.answer("Cancelled." if await svc.cancel(gid) else "That giveaway isn't active.")

    @r.message(Command("export"), private)
    async def export(m: Message, command: CommandObject):
        if not await admin_only(m):
            return
        gid = parse_id(command)
        g = svc.db.get(gid) if gid is not None else None
        if not g:
            await m.answer("Usage: /export &lt;id&gt;")
            return
        winners = set(svc.db.winner_ids(gid))
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["user_id", "username", "first_name", "entered_at", "winner"])
        for e in svc.db.entries(gid):
            when = datetime.fromtimestamp(e["ts"], cfg.tz).strftime("%Y-%m-%d %H:%M:%S")
            w.writerow([e["user_id"], e["username"] or "", e["first_name"] or "", when,
                        "yes" if e["user_id"] in winners else ""])
        await m.answer_document(
            BufferedInputFile(buf.getvalue().encode("utf-8"), filename=f"giveaway_{gid}_entries.csv")
        )

    # ---------------- admin: create flow ----------------
    @r.message(Command("giveaway"), private, StateFilter("*"))
    async def create_start(m: Message, state: FSMContext):
        if not await admin_only(m):
            return
        await state.clear()
        await state.set_state(Create.dest)
        kb = ReplyKeyboardMarkup(
            keyboard=[[
                KeyboardButton(text="📣 Choose channel",
                               request_chat=KeyboardButtonRequestChat(request_id=1, chat_is_channel=True, bot_is_member=True)),
                KeyboardButton(text="👥 Choose group",
                               request_chat=KeyboardButtonRequestChat(request_id=2, chat_is_channel=False, bot_is_member=True)),
            ]],
            resize_keyboard=True, one_time_keyboard=True,
        )
        await m.answer(
            "Where should the giveaway be posted? Tap a button, or send the @username / ID.\n"
            "I need to be an admin there. /cancel to stop.",
            reply_markup=kb,
        )

    async def accept_destination(m: Message, state: FSMContext, target):
        chat, err = await svc.check_destination(target)
        if err:
            await m.answer(err)
            return
        await state.update_data(chat_id=chat.id, chat_title=chat.title or str(chat.id))
        await state.set_state(Create.title)
        await m.answer(
            f"Posting to <b>{core.esc(chat.title or str(chat.id))}</b>.\n\n"
            f"Give it a headline, e.g. <code>$500</code> or <code>Signed book</code> "
            f"(max {LIMITS['title']} characters).",
            reply_markup=ReplyKeyboardRemove(),
        )

    @r.message(Create.dest, F.chat_shared)
    async def dest_shared(m: Message, state: FSMContext):
        await accept_destination(m, state, m.chat_shared.chat_id)

    @r.message(Create.dest, F.text)
    async def dest_text(m: Message, state: FSMContext):
        t = m.text.strip()
        target: int | str = int(t) if t.lstrip("-").isdigit() else t
        if isinstance(target, str) and not target.startswith("@"):
            target = "@" + target
        await accept_destination(m, state, target)

    async def take_text(m: Message, state: FSMContext, key: str, nxt, prompt: str):
        text = (m.text or "").strip()
        if not text:
            await m.answer("Send it as text.")
            return
        if len(text) > LIMITS[key]:
            await m.answer(f"Too long ({len(text)}). Keep it under {LIMITS[key]} characters.")
            return
        await state.update_data(**{key: text})
        await state.set_state(nxt)
        await m.answer(prompt)

    @r.message(Create.title)
    async def got_title(m: Message, state: FSMContext):
        await take_text(m, state, "title", Create.prize, f"Prize? (max {LIMITS['prize']} characters)")

    @r.message(Create.prize)
    async def got_prize(m: Message, state: FSMContext):
        await take_text(
            m, state, "prize", Create.desc,
            f"Description? e.g. <i>2 people $250 each</i> (max {LIMITS['description']}). Send /skip for none.",
        )

    @r.message(Create.desc, Command("skip"))
    async def skip_desc(m: Message, state: FSMContext):
        await state.update_data(description="")
        await state.set_state(Create.winners)
        await m.answer("How many winners? (1-100)")

    @r.message(Create.desc)
    async def got_desc(m: Message, state: FSMContext):
        await take_text(m, state, "description", Create.winners, "How many winners? (1-100)")

    @r.message(Create.winners)
    async def got_winners(m: Message, state: FSMContext):
        t = (m.text or "").strip()
        if not t.isdigit() or not 1 <= int(t) <= 100:
            await m.answer("Send a number between 1 and 100.")
            return
        await state.update_data(winners=int(t))
        await state.set_state(Create.ends)
        await m.answer(core.HELP_TIME + f"\n\nTimes are {cfg.tz_label}.")

    @r.message(Create.ends)
    async def got_end(m: Message, state: FSMContext):
        try:
            end = core.parse_end(m.text or "", svc.now(), cfg.tz)
        except ValueError as e:
            await m.answer(f"{e}\n\n{core.HELP_TIME}")
            return
        await state.update_data(end_ts=int(end.timestamp()))
        await state.set_state(Create.banner)
        default = " Or /skip to use the default banner." if cfg.banner_path else " Or /skip for no banner."
        await m.answer("Send a banner image for the post." + default)

    async def show_preview(m: Message, state: FSMContext, photo):
        d = await state.get_data()
        g = {
            "id": 0, "title": d["title"], "prize": d["prize"], "description": d.get("description", ""),
            "winners": d["winners"], "end_ts": d["end_ts"], "status": "active",
        }
        text = svc.render(g, count=0)
        if photo is not None:
            await m.answer_photo(photo, caption=text)
        else:
            await m.answer(text)
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Post it", callback_data="create:ok"),
            InlineKeyboardButton(text="❌ Cancel", callback_data="create:no"),
        ]])
        await state.set_state(Create.confirm)
        await m.answer(f"Post this to <b>{core.esc(d['chat_title'])}</b>?", reply_markup=kb)

    @r.message(Create.banner, Command("skip"))
    async def skip_banner(m: Message, state: FSMContext):
        photo = svc.banner_photo()
        await state.update_data(photo_id=None, use_default=photo is not None)
        await show_preview(m, state, photo)

    @r.message(Create.banner, F.photo)
    async def got_banner(m: Message, state: FSMContext):
        file_id = m.photo[-1].file_id
        await state.update_data(photo_id=file_id, use_default=False)
        await show_preview(m, state, file_id)

    @r.message(Create.banner)
    async def banner_wrong(m: Message):
        await m.answer("Send an image, or /skip.")

    async def clear_buttons(cb: CallbackQuery) -> None:
        # Old messages can be "inaccessible"; never let that break the flow.
        if isinstance(cb.message, Message):
            try:
                await cb.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001
                pass

    @r.callback_query(Create.confirm, F.data == "create:no")
    async def confirm_no(cb: CallbackQuery, state: FSMContext):
        await state.clear()
        await clear_buttons(cb)
        await cb.bot.send_message(cb.from_user.id, "Cancelled.")
        await cb.answer()

    @r.callback_query(Create.confirm, F.data == "create:ok")
    async def confirm_ok(cb: CallbackQuery, state: FSMContext):
        d = await state.get_data()
        await state.clear()
        await clear_buttons(cb)
        photo = d.get("photo_id") or (svc.banner_photo() if d.get("use_default") else None)
        try:
            gid = await svc.publish(
                chat_id=d["chat_id"], title=d["title"], prize=d["prize"],
                description=d.get("description", ""), winners=d["winners"], end_ts=d["end_ts"],
                created_by=cb.from_user.id, photo=photo,
            )
        except Exception as e:  # noqa: BLE001 - report any send failure to the admin
            log.exception("publish failed")
            await cb.bot.send_message(cb.from_user.id, f"Couldn't post it: {core.esc(str(e))}")
            await cb.answer()
            return
        await cb.bot.send_message(
            cb.from_user.id,
            f"✅ Posted as giveaway <b>#{gid}</b>. It ends automatically.\n"
            f"/end {gid} to finish early, /export {gid} for the entrant list."
        )
        await cb.answer()

    return r


async def run(env_file: str | None) -> None:
    cfg = Config.load(env_file)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bot = Bot(
        cfg.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )
    svc = GiveawayService(bot, DB(cfg.db_path), cfg)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(build_router(svc))

    me = await bot.get_me()
    log.info("Running as @%s (timezone %s)", me.username, cfg.tz_label)
    if not cfg.admin_ids:
        log.warning("ADMIN_IDS is empty: nobody can create giveaways yet. Send /id to the bot.")

    tasks = [asyncio.create_task(svc.scheduler_loop()), asyncio.create_task(svc.refresher_loop())]
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        for t in tasks:
            t.cancel()
        await bot.session.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Telegram giveaway bot")
    ap.add_argument("--env", default=".env", help="path to the .env file for this bot (default: .env)")
    args = ap.parse_args()
    asyncio.run(run(args.env))


if __name__ == "__main__":
    main()
