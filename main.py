
# -*- coding: utf-8 -*-

import os
import logging

from colorama import Fore

from TwitchChannelPointsMiner import TwitchChannelPointsMiner
from TwitchChannelPointsMiner.logger import LoggerSettings, ColorPalette

from TwitchChannelPointsMiner.classes.Chat import ChatPresence
from TwitchChannelPointsMiner.classes.Discord import Discord
from TwitchChannelPointsMiner.classes.Telegram import Telegram

from TwitchChannelPointsMiner.classes.Settings import (
    Priority,
    Events,
    FollowersOrder
)

from TwitchChannelPointsMiner.classes.entities.Bet import (
    Strategy,
    BetSettings,
    Condition,
    OutcomeKeys,
    FilterCondition,
    DelayMode
)

from TwitchChannelPointsMiner.classes.entities.Streamer import (
    Streamer,
    StreamerSettings
)


# ============================================================
# POWIADOMIENIA
# ============================================================

telegram = None

telegram_chat_id = os.environ.get("TELEGRAM_CHAT_ID")
telegram_token = os.environ.get("TELEGRAM_TOKEN")

if telegram_chat_id and telegram_token:
    telegram = Telegram(
        chat_id=int(telegram_chat_id),
        token=telegram_token,
        events=[
            Events.STREAMER_ONLINE,
            Events.STREAMER_OFFLINE,
            Events.BET_LOSE,
            Events.CHAT_MENTION
        ],
        disable_notification=True
    )


discord = None

discord_webhook = os.environ.get("DISCORD_WEBHOOK")

if discord_webhook:
    discord = Discord(
        webhook_api=discord_webhook,
        events=[
            Events.STREAMER_ONLINE,
            Events.STREAMER_OFFLINE,
            Events.BET_LOSE,
            Events.CHAT_MENTION
        ]
    )


# ============================================================
# TWITCH CHANNEL POINTS MINER
# ============================================================

twitch_miner = TwitchChannelPointsMiner(
    username="wlazly_",

    password="",  # Puste = logowanie zgodnie z mechanizmem biblioteki

    claim_drops_startup=False,

    priority=[
        Priority.STREAK,
        Priority.DROPS,
        Priority.ORDER
    ],

    # MUSI BYĆ TRUE, ŻEBY URUCHOMIĆ ANALYTICS
    enable_analytics=True,

    disable_ssl_cert_verification=False,
    disable_at_in_nickname=False,

    logger_settings=LoggerSettings(
        save=True,
        console_level=logging.INFO,
        console_username=False,
        auto_clear=True,
        time_zone="",
        file_level=logging.DEBUG,
        emoji=True,
        less=False,
        colored=True,

        color_palette=ColorPalette(
            STREAMER_online="GREEN",
            streamer_offline="red",
            BET_wiN=Fore.MAGENTA
        ),

        telegram=telegram,
        discord=discord
    ),

    # ========================================================
    # DOMYŚLNE USTAWIENIA STREAMERÓW
    # ========================================================

    streamer_settings=StreamerSettings(
        make_predictions=True,
        follow_raid=True,
        claim_drops=True,
        claim_moments=True,
        watch_streak=True,
        community_goals=False,

        chat=ChatPresence.ONLINE,

        bet=BetSettings(
            strategy=Strategy.SMART,
            percentage=5,
            percentage_gap=20,
            max_points=50000,
            stealth_mode=True,
            delay_mode=DelayMode.FROM_END,
            delay=6,
            minimum_points=20000,

            filter_condition=FilterCondition(
                by=OutcomeKeys.TOTAL_USERS,
                where=Condition.LTE,
                value=800
            )
        )
    )
)


# ============================================================
# ANALYTICS - SERWER HTTP DLA RENDER
# ============================================================

PORT = int(os.environ.get("PORT", 10000))

twitch_miner.analytics(
    host="0.0.0.0",
    port=PORT,
    refresh=5,
    days_ago=7
)

print(f"ANALYTICS SERVER STARTED ON PORT {PORT}", flush=True)


# ============================================================
# STREAMERZY
# ============================================================

streamers = [

    Streamer(
        "MrDzinold",
        settings=StreamerSettings(
            make_predictions=True,
            follow_raid=True,
            claim_drops=True,
            watch_streak=True,
            community_goals=False,

            bet=BetSettings(
                strategy=Strategy.SMART,
                percentage=5,
                stealth_mode=True,
                percentage_gap=20,
                max_points=234,

                filter_condition=FilterCondition(
                    by=OutcomeKeys.TOTAL_USERS,
                    where=Condition.LTE,
                    value=800
                )
            )
        )
    ),

    Streamer(
        "BanduraCartel",
        settings=StreamerSettings(
            make_predictions=False,
            follow_raid=True,
            claim_drops=True,

            bet=BetSettings(
                strategy=Strategy.PERCENTAGE,
                percentage=5,
                stealth_mode=False,
                percentage_gap=20,
                max_points=1234,

                filter_condition=FilterCondition(
                    by=OutcomeKeys.TOTAL_POINTS,
                    where=Condition.GTE,
                    value=250
                )
            )
        )
    )

]


# ============================================================
# URUCHOMIENIE MINERA
# ============================================================

print("TWITCH MINER STARTING...", flush=True)

twitch_miner.mine(
    streamers,
    followers=False,
    followers_order=FollowersOrder.ASC
)
