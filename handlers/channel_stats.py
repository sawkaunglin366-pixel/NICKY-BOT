import asyncio
import logging
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo

from config import OWNER_ID
from database import get_group_activity_stats

logger = logging.getLogger(__name__)
TIMEZONE = ZoneInfo("Asia/Yangon")
CHANNEL = "@funksato"


async def send_channel_daily_report(application, report_date):
    try:
        channel = await application.bot.get_chat(CHANNEL)
        stats = get_group_activity_stats(
            channel.id,
            report_date.isoformat()
        )

        joins = stats["joins"]
        leaves = stats["leaves"]
        current_members = await application.bot.get_chat_member_count(
            channel.id
        )
        growth = joins - leaves
        growth_text = f"+{growth}" if growth > 0 else str(growth)

        report = (
            "📊 CHANNEL DAILY STATUS\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📅 Date: {report_date.strftime('%d-%m-%Y')}\n"
            f"🟢 Join: {joins}\n"
            f"🔴 Leave: {leaves}\n"
            f"👥 Current Members: {current_members}\n"
            f"📈 Net growth: {growth_text}\n"
            "━━━━━━━━━━━━━━━━━━"
        )

        await application.bot.send_message(
            chat_id=OWNER_ID,
            text=report
        )
        logger.info(
            "CHANNEL DAILY REPORT SENT: date=%s joins=%s leaves=%s",
            report_date, joins, leaves
        )
        return True

    except Exception:
        logger.exception("CHANNEL DAILY REPORT FAILED")
        return False


async def channel_daily_report_loop(application):
    logger.info("CHANNEL DAILY REPORT SCHEDULER: READY")

    while True:
        now = datetime.now(TIMEZONE)
        tomorrow = now.date() + timedelta(days=1)
        next_midnight = datetime.combine(
            tomorrow,
            time.min,
            tzinfo=TIMEZONE
        )

        wait_seconds = max(
            1,
            (next_midnight - now).total_seconds()
        )
        await asyncio.sleep(wait_seconds)

        report_date = datetime.now(TIMEZONE).date() - timedelta(days=1)
        await send_channel_daily_report(application, report_date)



async def channel_stats_command(update, context):
    user = update.effective_user
    message = update.effective_message

    if not user or user.id != OWNER_ID:
        if message:
            await message.reply_text("⛔ Owner သာ အသုံးပြုနိုင်ပါတယ်။")
        return

    if not message:
        return

    if len(context.args) > 1:
        await message.reply_text("အသုံးပြုပုံ: /cs သို့မဟုတ် /cs 13-12-2026")
        return

    if context.args:
        try:
            report_date = datetime.strptime(
                context.args[0], "%d-%m-%Y"
            ).date()
        except ValueError:
            await message.reply_text("အသုံးပြုပုံ: /cs သို့မဟုတ် /cs 13-12-2026")
            return
    else:
        report_date = datetime.now(TIMEZONE).date() - timedelta(days=1)

    sent = await send_channel_daily_report(
        context.application, report_date
    )

    if sent:
        await message.reply_text("✅ Channel Stats ပို့ပြီးပါပြီ။")
    else:
        await message.reply_text(
            "❌ Report မပို့နိုင်ပါ။ Channel access နဲ့ Log ကို စစ်ပါ။"
        )


def start_channel_daily_report(application):
    task = asyncio.create_task(
        channel_daily_report_loop(application),
        name="channel_daily_report_loop"
    )
    logger.info("CHANNEL DAILY REPORT TASK CREATED")
    return task
