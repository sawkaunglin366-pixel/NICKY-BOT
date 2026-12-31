import re

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes,
    MessageHandler,
    CallbackQueryHandler,
    filters,
)
from telegram.constants import ParseMode
from config import OWNER_ID
from handlers.private import send_custom_welcome


USER_HELP = """
<blockquote>
<code>/start</code> — Bot ကို စတင်အသုံးပြုရန်
<code>/info</code> — User အချက်အလက် ကြည့်ရန်
<code>/add</code> — Member Add Report ကြည့်ရန်

<code>/mute</code> — Member ကို Mute လုပ်ရန်
<code>/unmute</code> — Mute ဖြုတ်ရန်
<code>/tmute</code> — အချိန်သတ်မှတ်ပြီး Mute လုပ်ရန်
<code>/smute</code> — Silent Mute ပြုလုပ်ရန်
<code>/dmute</code> — စာများဖျက်ပြီး Mute လုပ်ရန်

<code>/ban</code> — Member ကို Ban လုပ်ရန်
<code>/unban</code> — Ban ဖြုတ်ရန်
<code>/tban</code> — အချိန်သတ်မှတ်ပြီး Ban လုပ်ရန်
<code>/sban</code> — Silent Ban ပြုလုပ်ရန်
<code>/dban</code> — စာများဖျက်ပြီး Ban လုပ်ရန်

<code>/kick</code> — Member ကို Group မှ ထုတ်ရန်
<code>/skick</code> — Silent Kick ပြုလုပ်ရန်
<code>/pin</code> — Reply ထားသောစာကို Pin လုပ်ရန်
<code>/unpin</code> — Pin ဖြုတ်ရန်
<code>/promote</code> — Admin ခန့်ရန်
<code>/demote</code> — Admin ရာထူးမှ ဖြုတ်ရန်
<code>/warn</code> — သတိပေးရန်
<code>/unwarn</code> — သတိပေးချက် ဖြုတ်ရန်

<code>/clearon</code> — Media Auto Delete ဖွင့်ရန်
<code>/clearoff</code> — Media Auto Delete ပိတ်ရန်
<code>/gstats</code> — Group Activity ကြည့်ရန်

<code>.p</code> / <code>.c</code> — Group ဖွင့်/ပိတ်ရန်
<code>.ron</code> — Group Auto Reply ဖွင့်ရန်
<code>.roff</code> — Group Auto Reply ပိတ်ရန်

<b>🤖 BOT AUTO DELETE</b>
<code>.bad @username</code> — သတ်မှတ်ထားသော Bot ကို Auto Delete စာရင်းထည့်ရန်
<code>.bad</code> — Bot စာကို Reply ထောက်ပြီး စာရင်းထည့်ရန်
<code>.bre @username</code> — Bot ကို စာရင်းမှ ဖယ်ရန်
<code>.bre</code> — Reply ထောက်ပြီး Bot ကို ဖယ်ရန်
<code>.bl</code> — Auto Delete Bot စာရင်းကြည့်ရန်

မှတ်ချက် — Bot Filter အမြဲ ON ဖြစ်သည်။
Group Admin များသာ အသုံးပြုနိုင်သည်။
</blockquote>
"""

OWNER_HELP = """
<b>👑 BOT OWNER HELP</b>
<blockquote>
<code>/delete</code> — သိမ်းထားသော အချက်အလက် ဖျက်ရန်
<code>/search</code> — ရှာဖွေရန်
<code>/list</code> — သိမ်းထားသောစာရင်း ကြည့်ရန်
<code>/dashboard</code> — Dashboard ကြည့်ရန်
<code>/users</code> — User စာရင်း ကြည့်ရန်
<code>/groups</code> — Group စာရင်း ကြည့်ရန်
<code>/logs</code> — Bot မှတ်တမ်း ကြည့်ရန်
<code>/settings</code> — Bot Settings ကြည့်ရန်
<code>/stats</code> — Statistics ကြည့်ရန်
<code>/backup</code> — Database Backup ပြုလုပ်ရန်

<code>/addreply</code> — Auto Reply အသစ် သိမ်းရန်
<code>/addreplysame</code> — Reply များ ကူးရန်
<code>/delreply</code> — သိမ်းထားသော Reply ဖျက်ရန်
<code>/dt</code> — Trigger ဖျက်ရန်

<code>/setwelcome</code> — Welcome စာ သတ်မှတ်ရန်
<code>/setgroupwelcome</code> — Group Welcome သတ်မှတ်ရန်
<code>/setgroupgoodbye</code> — Group Goodbye သတ်မှတ်ရန်
<code>/joinsend</code> — Join စာ သတ်မှတ်ရန်

<code>.raon</code> — Group အားလုံး Auto Reply ဖွင့်ရန်
<code>.raoff</code> — Group အားလုံး Auto Reply ပိတ်ရန်

<b>📢 ADS BROADCAST</b>
<code>/ads</code> — Copy Broadcast ပို့ရန်
<code>/adsfor</code> — Forward Broadcast ပို့ရန်
<code>/adsbu</code> — Button ကြော်ငြာ ပို့ရန်

<b>🚫 GROUP BLOCK MANAGEMENT</b>
<code>/followme</code> — Group ကို Block လုပ်ရန်
<code>/unbg</code> — Block Group ကို Unblock လုပ်ရန်
<code>/bgs</code> — Block Group စာရင်းကြည့်ရန်
</blockquote>
"""


async def build_help_text(context, user, chat):
    parts = [
        "<blockquote><b>📖 NICKY BOT အသုံးပြုပုံလမ်းညွှန်</b></blockquote>",
        USER_HELP,
    ]

    if int(user.id) == int(OWNER_ID):
        parts.append(OWNER_HELP)

    return "\n".join(parts)


def help_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ BACK", callback_data="help:back", style="primary")]
    ])


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat

    if not message or not user or not chat:
        return

    if context.user_data.get("nicky_start_chat_id") != chat.id:
        context.user_data["nicky_start_message_id"] = message.message_id
        context.user_data["nicky_start_chat_id"] = chat.id

    text = await build_help_text(context, user, chat)

    await message.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=help_keyboard(),
        disable_web_page_preview=True,
    )


async def help_button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query

    if not query or not query.message:
        return

    if query.from_user.id != query.message.reply_to_message.from_user.id if query.message.reply_to_message else False:
        await query.answer("ဒီ Help Menu ကို သင်အသုံးပြုခွင့်မရှိပါ။", show_alert=True)
        return

    await query.answer()

    text = await build_help_text(
        context,
        query.from_user,
        query.message.chat,
    )

    try:
        await query.message.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=help_keyboard(),
            disable_web_page_preview=True,
        )
    except Exception as e:
        print(f"HELP PAGE ERROR: {e}")


async def help_back_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.message:
        return

    await query.answer()

    chat_id = query.message.chat.id
    reply_id = context.user_data.get("nicky_start_message_id")

    if context.user_data.get("nicky_start_chat_id") != chat_id:
        reply_id = None

    try:
        await query.message.delete()
        await send_custom_welcome(
            context,
            chat_id,
            reply_to_message_id=reply_id
        )
    except Exception as e:
        print(f"HELP BACK ERROR: {e}")


def register_help_handler(app):
    app.add_handler(
        MessageHandler(
            filters.COMMAND
            & filters.Regex(re.compile(r"^/help(?:@\w+)?(?:\s|$)", re.I)),
            help_command,
        ),
        group=-3,
    )

    app.add_handler(
        CallbackQueryHandler(
            help_button_callback,
            pattern=r"^help:all$",
        ),
        group=-3,
    )

    app.add_handler(
        CallbackQueryHandler(
            help_back_callback,
            pattern=r"^help:back$",
        ),
        group=-3,
    )
