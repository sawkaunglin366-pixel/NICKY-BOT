import asyncio
import logging
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo

from database import connect

logger = logging.getLogger(__name__)
YANGON_TZ = ZoneInfo("Asia/Yangon")


def reset_daily_group_stats():
    # Keep join/leave events for the separate channel daily report.
    with connect() as db:
        db.execute("DELETE FROM group_message_activity_daily")
        db.execute("DELETE FROM group_user_activity")

    logger.info("GSTATS: DAILY MESSAGE COUNTERS RESET")


async def daily_gstats_reset_loop(application):
    while True:
        now = datetime.now(YANGON_TZ)
        tomorrow = now.date() + timedelta(days=1)
        midnight = datetime.combine(tomorrow, time.min, tzinfo=YANGON_TZ)

        await asyncio.sleep(max(1, (midnight - now).total_seconds()))

        try:
            reset_daily_group_stats()
        except Exception:
            logger.exception("GSTATS midnight reset failed")


def start_gstats_midnight_reset(application):
    task = asyncio.create_task(
        daily_gstats_reset_loop(application),
        name="daily_gstats_reset_loop",
    )
    logger.info("GSTATS MIDNIGHT RESET SCHEDULER: READY")
    return task
