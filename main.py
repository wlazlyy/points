# -*- coding: utf-8 -*-
"""Twitch Channel Points Miner runner configured for Render Web Service.

This file keeps the miner's normal library code, but adds:
- request timeouts and clearer errors for Twitch login / GraphQL requests;
- correct device-code expiration handling;
- validation of an existing saved Twitch session;
- a small HTTP health endpoint on Render's PORT.
"""

import copy
import logging
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
from colorama import Fore

from TwitchChannelPointsMiner import TwitchChannelPointsMiner
from TwitchChannelPointsMiner.classes.Twitch import Twitch
from TwitchChannelPointsMiner.classes.TwitchLogin import TwitchLogin
from TwitchChannelPointsMiner.classes.Settings import Priority
from TwitchChannelPointsMiner.classes.Chat import ChatPresence
from TwitchChannelPointsMiner.classes.entities.Bet import (
    Strategy,
    BetSettings,
    Condition,
    OutcomeKeys,
    FilterCondition,
    DelayMode,
)
from TwitchChannelPointsMiner.classes.entities.Streamer import (
    Streamer,
    StreamerSettings,
)
from TwitchChannelPointsMiner.constants import (
    CLIENT_ID,
    GQLOperations,
    URL,
    USER_AGENTS,
)
from TwitchChannelPointsMiner.logger import LoggerSettings, ColorPalette


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Render Web Service health endpoint
# ---------------------------------------------------------------------------
class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "2")
        self.end_headers()

    def log_message(self, _format, *_args):
        # Do not fill Render logs with routine health-check requests.
        return


def start_render_health_server():
    port_value = os.environ.get("PORT")
    if not port_value:
        logger.info("PORT is not set; running without the Render health endpoint.")
        return None

    port = int(port_value)
    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever,
        name="RenderHealthServer",
        daemon=True,
    )
    thread.start()
    logger.info("Render health endpoint is listening on 0.0.0.0:%s", port)
    return server


# ---------------------------------------------------------------------------
# Twitch login fixes
# The original library's OAuth polling used `now == expires_at`, which can
# never reliably detect expiry, and its HTTP requests had no timeout.
# ---------------------------------------------------------------------------
def _safe_send_oauth_request(self, url, json_data):
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "Accept-Language": "en-US",
        "Cache-Control": "no-cache",
        "Client-Id": self.client_id,
        "Host": "id.twitch.tv",
        "Origin": "https://android.tv.twitch.tv",
        "Pragma": "no-cache",
        "Referer": "https://android.tv.twitch.tv/",
        "User-Agent": USER_AGENTS["Android"]["TV"],
        "X-Device-Id": self.device_id,
    }
    return self.session.post(
        url,
        data=json_data,
        headers=headers,
        timeout=(15, 30),
    )


def _safe_set_user_id(self):
    json_data = copy.deepcopy(GQLOperations.GetIDFromLogin)
    json_data["variables"]["login"] = self.username

    try:
        response = self.session.post(
            GQLOperations.url,
            json=json_data,
            timeout=(15, 30),
        )
        if response.status_code != 200:
            logger.error(
                "Twitch account check failed (HTTP %s): %s",
                response.status_code,
                response.text[:300],
            )
            return False

        payload = response.json()
        user = (payload.get("data") or {}).get("user")
        if not user or not user.get("id"):
            logger.error("Twitch login succeeded, but Twitch did not return the account ID.")
            return False

        self.user_id = str(user["id"])
        return True
    except (requests.RequestException, ValueError, TypeError) as exc:
        logger.exception("Error while validating the Twitch login: %s", exc)
        return False


def _safe_login_flow(self):
    logger.info("Starting Twitch device authorization...")
    request_data = {
        "client_id": self.client_id,
        "scopes": (
            "channel_read chat:read user_blocks_edit "
            "user_blocks_read user_follows_edit user_read"
        ),
    }

    try:
        response = self.send_oauth_request(
            "https://id.twitch.tv/oauth2/device",
            request_data,
        )
    except requests.RequestException as exc:
        logger.exception("Could not request a Twitch login code: %s", exc)
        return False

    if response.status_code != 200:
        logger.error(
            "Twitch did not issue a device code (HTTP %s): %s",
            response.status_code,
            response.text[:300],
        )
        return False

    try:
        payload = response.json()
        device_code = payload["device_code"]
        user_code = payload["user_code"]
        expires_in = int(payload.get("expires_in", 1800))
        interval = max(1, int(payload.get("interval", 5)))
    except (ValueError, KeyError, TypeError) as exc:
        logger.error("Twitch returned an invalid device-code response: %s", exc)
        return False

    logger.info("Open https://www.twitch.tv/activate")
    logger.info("Enter this Twitch code: %s", user_code)
    logger.info("The code expires in %s minutes.", max(1, expires_in // 60))

    poll_data = {
        "client_id": self.client_id,
        "device_code": device_code,
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
    }
    deadline = time.monotonic() + expires_in

    while time.monotonic() < deadline:
        time.sleep(interval)

        try:
            poll_response = self.send_oauth_request(
                "https://id.twitch.tv/oauth2/token",
                poll_data,
            )
        except requests.RequestException as exc:
            logger.warning("Temporary error while checking Twitch authorization: %s", exc)
            continue

        try:
            poll_payload = poll_response.json()
        except ValueError:
            poll_payload = {}

        if poll_response.status_code == 200 and poll_payload.get("access_token"):
            self.set_token(poll_payload["access_token"])
            logger.info("Twitch accepted the device code; validating the account...")
            if self.check_login():
                logger.info("Twitch account authentication completed successfully.")
                return True
            logger.error(
                "Twitch issued a token, but the account check failed. "
                "The miner will stop rather than continue without a valid login."
            )
            return False

        error = poll_payload.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        if error == "access_denied":
            logger.error("Twitch authorization was denied in the browser.")
            return False
        if error in ("expired_token", "invalid_grant"):
            logger.error("The Twitch device code has expired. Restart the service for a new code.")
            return False

        if poll_response.status_code == 400 and not error:
            # Twitch may return an empty/non-JSON pending response; keep polling
            # until the documented expiry rather than treating it as success.
            continue

        logger.error(
            "Unexpected Twitch authorization response (HTTP %s): %s",
            poll_response.status_code,
            poll_response.text[:300],
        )
        return False

    logger.error("The Twitch device code expired before authorization completed.")
    return False


# Apply the login fixes before creating the miner.
TwitchLogin.send_oauth_request = _safe_send_oauth_request
TwitchLogin.login_flow = _safe_login_flow
TwitchLogin._TwitchLogin__set_user_id = _safe_set_user_id


# ---------------------------------------------------------------------------
# Twitch API request timeouts
# The package's GraphQL helper and version lookup also lacked timeouts.
# ---------------------------------------------------------------------------
def _safe_update_client_version(self):
    try:
        response = requests.get(URL, timeout=(10, 20))
        if response.status_code != 200:
            logger.warning("Twitch version lookup returned HTTP %s.", response.status_code)
            return self.client_version

        match = re.search(self.twilight_build_id_pattern, response.text)
        if match:
            self.client_version = match.group(1)
        return self.client_version
    except requests.RequestException as exc:
        logger.warning("Twitch version lookup failed; keeping the stored version: %s", exc)
        return self.client_version


def _safe_post_gql_request(self, json_data):
    operation_name = json_data.get("operationName", "unknown operation")
    try:
        response = requests.post(
            GQLOperations.url,
            json=json_data,
            headers={
                "Authorization": f"OAuth {self.twitch_login.get_auth_token()}",
                "Client-Id": CLIENT_ID,
                "Client-Session-Id": self.client_session,
                "Client-Version": self.update_client_version(),
                "User-Agent": self.user_agent,
                "X-Device-Id": self.device_id,
            },
            timeout=(15, 30),
        )
        if response.status_code != 200:
            logger.error(
                "Twitch GraphQL request '%s' returned HTTP %s: %s",
                operation_name,
                response.status_code,
                response.text[:300],
            )
            return {}
        result = response.json()
        return result if isinstance(result, dict) else {}
    except (requests.RequestException, ValueError) as exc:
        logger.error("Twitch GraphQL request '%s' failed: %s", operation_name, exc)
        return {}


def _safe_get_spade_url(self, streamer):
    headers = {"User-Agent": USER_AGENTS["Linux"]["FIREFOX"]}
    settings_pattern = (
        r"(https://static\.twitchcdn\.net/config/settings.*?js|"
        r"https://assets\.twitch\.tv/config/settings.*?\.js)"
    )
    try:
        page_response = requests.get(
            streamer.streamer_url,
            headers=headers,
            timeout=(10, 25),
        )
        page_response.raise_for_status()
        settings_match = re.search(settings_pattern, page_response.text)
        if not settings_match:
            logger.error("Could not find Twitch settings script for %s.", streamer.username)
            return

        settings_response = requests.get(
            settings_match.group(1),
            headers=headers,
            timeout=(10, 25),
        )
        settings_response.raise_for_status()
        spade_match = re.search(r'"spade_url":"(.*?)"', settings_response.text)
        if not spade_match:
            logger.error("Could not find spade_url for %s.", streamer.username)
            return

        streamer.stream.spade_url = spade_match.group(1)
    except requests.RequestException as exc:
        logger.error("Could not retrieve spade_url for %s: %s", streamer.username, exc)


Twitch.update_client_version = _safe_update_client_version
Twitch.post_gql_request = _safe_post_gql_request
Twitch.get_spade_url = _safe_get_spade_url


# Validate saved cookies at startup. If they are stale/corrupt, request a new
# device code instead of silently continuing without a working Twitch session.
def _safe_twitch_login(self):
    cookies_file = self.cookies_file

    if os.path.isfile(cookies_file):
        try:
            self.twitch_login.load_cookies(cookies_file)
            saved_token = self.twitch_login.get_auth_token()
            if saved_token:
                self.twitch_login.set_token(saved_token)
                if self.twitch_login.check_login():
                    logger.info("Loaded and validated the saved Twitch session.")
                    return
            logger.warning("The saved Twitch session is invalid; requesting a new login code.")
        except Exception as exc:
            logger.warning("Could not load the saved Twitch session: %s", exc)

        try:
            os.remove(cookies_file)
        except OSError:
            logger.exception("Could not remove the invalid Twitch session file.")

    if not self.twitch_login.login_flow():
        raise RuntimeError("Twitch login did not complete successfully; mining was not started.")

    self.twitch_login.save_cookies(cookies_file)
    logger.info("Twitch session saved successfully.")


Twitch.login = _safe_twitch_login


# Start the HTTP listener before the miner constructor performs its startup checks.
_RENDER_HEALTH_SERVER = start_render_health_server()


# ---------------------------------------------------------------------------
# Miner configuration
# ---------------------------------------------------------------------------

twitch_miner = TwitchChannelPointsMiner(
    username="wlazly_",
    password=None,
    claim_drops_startup=False,
    priority=[Priority.STREAK, Priority.DROPS, Priority.ORDER],
    enable_analytics=False,
    disable_ssl_cert_verification=False,
    disable_at_in_nickname=False,
    logger_settings=LoggerSettings(
        save=True,
        # DEBUG temporarily exposes the playback/HLS/Spade request results in Render logs.
        console_level=logging.DEBUG,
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
            BET_wiN=Fore.MAGENTA,
        ),
    ),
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
                value=800,
            ),
        ),
    ),
)


# Keep the two non-placeholder channels and their per-channel settings from
# the current main.py. The nine streamer-usernameXX entries in the repository
# are template placeholders, not actual channels.
STREAMERS = [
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
                    value=800,
                ),
            ),
        ),
    ),
    Streamer(
        "BanduraCartel",
        settings=StreamerSettings(
            make_predictions=False,
            follow_raid=True,
            # IMPORTANT: False disables the viewing-progress counter in this miner.
            claim_drops=True,
            watch_streak=True,
            bet=BetSettings(
                strategy=Strategy.PERCENTAGE,
                percentage=5,
                stealth_mode=False,
                percentage_gap=20,
                max_points=1234,
                filter_condition=FilterCondition(
                    by=OutcomeKeys.TOTAL_POINTS,
                    where=Condition.GTE,
                    value=250,
                ),
            ),
        ),
    ),
]


def main():
    logger.info("Starting Twitch Channel Points Miner...")
    logger.info("Configured streamer count: %s", len(STREAMERS))
    for streamer in STREAMERS:
        logger.info(
            "Streamer config: %s | claim_drops=%s | watch_streak=%s | chat=%s",
            streamer.username,
            streamer.settings.claim_drops,
            streamer.settings.watch_streak,
            streamer.settings.chat,
        )
    twitch_miner.mine(
        STREAMERS,
        followers=False,
    )


if __name__ == "__main__":
    main()
