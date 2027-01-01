import asyncio
from telegram import (
    Update,
    BotCommand,
    BotCommandScopeDefault,
    BotCommandScopeChat,
    BotCommandScopeChatMember,
    BotCommandScopeAllChatAdministrators,
)
import logging
from handlers.daily_gstats_reset import start_gstats_midnight_reset

from telegram.ext import ApplicationBuilder, MessageHandler, CommandHandler, filters
from handlers.profile_watch import profile_polling_loop
from telegram.request import HTTPXRequest
from config import BOT_TOKEN, OWNER_ID
from database import init_db, init_friend_settings, ensure_media_reply_table, get_groups, remove_group

from handlers.owner import register_owner_handlers
from handlers.private import register_private_handlers
from handlers.chat import register_chat_handlers
from handlers.copy_command import register_copy_handler
from handlers.help_command import register_help_handler
from handlers.protection import register_protection_handlers
from handlers.ads import register_ads_handlers
from handlers.group_tools import register_group_tools
from handlers.group_follow import register_group_follow_handlers
from handlers.channel_stats import start_channel_daily_report, channel_stats_command

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)



async def setup_command_menu(application):
    owner_commands = [
        BotCommand("start", "Start the bot"),
        BotCommand("cs", "View channel daily stats"),
        BotCommand("addreply", "Save a reply"),
        BotCommand("delreply", "Delete saved replies"),
        BotCommand("list", "View saved keywords"),
        BotCommand("aro", "Enable Auto Reply"),
        BotCommand("arc", "Disable Auto Reply"),
        BotCommand("dt", "Delete saved replies"),
        BotCommand("adsfor", "Forward ads to users and groups"),
        BotCommand("adsbu", "Send button ads broadcast"),
        BotCommand("followme", "Block a group"),
        BotCommand("unbg", "Unblock a group"),
        BotCommand("bgs", "View blocked groups"),
    ]

    admin_group_commands = [
        BotCommand("help", "Help commands"),
        BotCommand("start", "Start the bot"),
        BotCommand("mute", "Mute a member"),
        BotCommand("unmute", "Unmute a member"),
        BotCommand("tmute", "Temporary mute"),
        BotCommand("smute", "Silent mute"),
        BotCommand("dmute", "Mute and delete messages"),
        BotCommand("sdmute", "Silent mute and delete messages"),
        BotCommand("ban", "Ban a member"),
        BotCommand("unban", "Unban a member"),
        BotCommand("tban", "Temporary ban"),
        BotCommand("sban", "Silent ban"),
        BotCommand("dban", "Ban and delete messages"),
        BotCommand("sdban", "Silent ban and delete messages"),
        BotCommand("kick", "Kick a member"),
        BotCommand("skick", "Silent kick"),
        BotCommand("pin", "Pin a replied message"),
        BotCommand("unpin", "Unpin a message"),
        BotCommand("promote", "Promote a member to admin"),
        BotCommand("demote", "Remove admin privileges"),
        BotCommand("sdkick", "Silent kick and delete messages"),
        BotCommand("warn", "Warn a member"),
        BotCommand("unwarn", "Remove one warning"),
        BotCommand("info", "View user information"),
        BotCommand("clearon", "Enable media auto delete"),
        BotCommand("clearoff", "Disable media auto delete"),
        BotCommand("del", "Delete replied message"),
        BotCommand("add", "View recent member additions"),
        BotCommand("gstats", "View group statistics")
    ]

    # Everyone can see these commands.
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Start the bot"),
            BotCommand("info", "View user information"),
            BotCommand("help", "View help menu"),
        ],
        scope=BotCommandScopeDefault(),
    )

    # Group admins see moderation commands only.
    await application.bot.set_my_commands(
        admin_group_commands,
        scope=BotCommandScopeAllChatAdministrators(),
    )

    # Owner sees both owner and moderation commands.
    admin_names = {cmd.command for cmd in admin_group_commands}
    owner_full_commands = admin_group_commands + [
        cmd for cmd in owner_commands
        if cmd.command not in admin_names
    ]

    await application.bot.set_my_commands(
        owner_full_commands,
        scope=BotCommandScopeChat(chat_id=int(OWNER_ID)),
    )

    # Only groups where this bot is still an administrator are active.
    for group in get_groups():
        group_id = group["chat_id"]

        try:
            bot_member = await application.bot.get_chat_member(
                chat_id=group_id,
                user_id=application.bot.id,
            )

            if bot_member.status not in ("administrator", "creator"):
                remove_group(group_id)
                logging.info("Inactive group removed: %s", group_id)
                continue

            member = await application.bot.get_chat_member(
                chat_id=group_id,
                user_id=int(OWNER_ID),
            )

            if member.status in ("creator", "administrator", "member") or (
                member.status == "restricted" and member.is_member
            ):
                await application.bot.set_my_commands(
                    owner_full_commands,
                    scope=BotCommandScopeChatMember(
                        chat_id=group_id,
                        user_id=int(OWNER_ID),
                    ),
                )

            logging.info("Owner menu checked for group: %s", group_id)

        except Exception as exc:
            error_text = str(exc).lower()

            # Confirmed inaccessible / bot not admin groups only.
            if any(term in error_text for term in (
                "bot is not a member",
                "bot was kicked",
                "chat not found",
                "chat_admin_required",
                "bot is not an administrator",
            )):
                remove_group(group_id)
                logging.info("Stale group removed: %s", group_id)
            else:
                logging.warning(
                    "Group check temporarily failed: %s (%s)",
                    group_id, exc
                )

    print("OWNER / ADMIN COMMAND MENU: READY")



from contextvars import ContextVar
from telegram import ReplyParameters

_private_command_context = ContextVar(
    "nicky_private_command",
    default=None,
)


def install_private_command_reply(application):
    bot_class = type(application.bot)

    if getattr(bot_class, "_nicky_private_reply_patched", False):
        return

    methods = (
        "send_message",
        "send_photo",
        "send_audio",
        "send_document",
        "send_video",
        "send_animation",
        "send_voice",
        "send_video_note",
        "send_sticker",
        "send_location",
        "send_venue",
        "send_contact",
        "send_poll",
        "send_dice",
        "send_media_group",
        "copy_message",
        "forward_message",
        "forward_messages",
        "copy_messages",
    )

    for method_name in methods:
        original = getattr(bot_class, method_name, None)
        if original is None:
            continue

        def make_wrapper(original_method):
            async def wrapped(self, *args, **kwargs):
                command = _private_command_context.get()

                chat_id = kwargs.get("chat_id")
                if chat_id is None and args:
                    chat_id = args[0]

                if (
                    command
                    and str(chat_id) == str(command[0])
                    and kwargs.get("reply_parameters") is None
                    and kwargs.get("reply_to_message_id") is None
                ):
                    kwargs["reply_parameters"] = ReplyParameters(
                        message_id=command[1]
                    )

                return await original_method(self, *args, **kwargs)

            return wrapped

        setattr(
            bot_class,
            method_name,
            make_wrapper(original),
        )

    bot_class._nicky_private_reply_patched = True

    original_process_update = application.process_update

    async def process_update_with_reply(self, update):
        message = update.effective_message
        chat = update.effective_chat
        token = None

        if (
            message
            and chat
            and chat.type == "private"
            and message.text
            and message.text.startswith("/")
        ):
            token = _private_command_context.set(
                (chat.id, message.message_id)
            )

        try:
            await original_process_update(update)
        finally:
            if token is not None:
                _private_command_context.reset(token)

    type(application).process_update = process_update_with_reply


async def startup_profile_watch(application):
    await setup_command_menu(application)

    tasks = [
        start_gstats_midnight_reset(application),
        start_channel_daily_report(application),
    ]
    application.bot_data["background_tasks"] = tasks

    logging.info("PROFILE WATCH: MESSAGE-TRIGGERED MODE")


async def shutdown_background_tasks(application):
    tasks = application.bot_data.pop("background_tasks", [])

    for task in tasks:
        if not task.done():
            task.cancel()

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    logging.info("BACKGROUND TASKS: STOPPED")


def main():
    init_db()
    ensure_media_reply_table()
    init_friend_settings()

    request = HTTPXRequest(
        connection_pool_size=40,
        connect_timeout=30,
        read_timeout=30,
        write_timeout=30,
        pool_timeout=30,
    )

    updates_request = HTTPXRequest(
        connection_pool_size=8,
        connect_timeout=30,
        read_timeout=40,
        write_timeout=30,
        pool_timeout=30,
    )

    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .request(request)
        .get_updates_request(updates_request)
        .concurrent_updates(32)
        .post_init(startup_profile_watch)
        .post_stop(shutdown_background_tasks)
        .build()
    )

    install_private_command_reply(app)

    register_owner_handlers(app)
    register_private_handlers(app)
    register_chat_handlers(app)
    register_copy_handler(app)
    register_help_handler(app)
    register_protection_handlers(app)
    register_ads_handlers(app)
    register_group_tools(app)
    register_group_follow_handlers(app)
    app.add_handler(CommandHandler("cs", channel_stats_command), group=-999)
    print("FUNK FRIEND BOT STARTING...")
    print("MEMORY SYSTEM: READY")
    print("OWNER SYSTEM: READY")
    print("GROUP CHAT: READY")
    print("PRIVATE CHAT: READY")

    app.run_polling(
        drop_pending_updates=False,
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()
