"""Epic Gift Mini App: supported ways to open it and what data is (not) reachable.

These are findings, not features: nothing here talks to Epic Gift.
"""

from __future__ import annotations

TARGET_BOT = "epic_gift_bot"
MINI_APP_NAME = "app"
MINI_APP_URL = f"https://t.me/{TARGET_BOT}/{MINI_APP_NAME}"
MINI_APP_TG_LINK = f"tg://resolve?domain={TARGET_BOT}&appname={MINI_APP_NAME}"
BOT_URL = f"https://t.me/{TARGET_BOT}"

OPEN_METHODS = [
    {"method": "Direct Mini App link", "link": MINI_APP_URL,
     "note": "Telegram's documented direct-link format (t.me/<bot>/<app>). It opens the Mini App inside a "
             "Telegram client. A normal web browser only shows an 'open in Telegram' page."},
    {"method": "Telegram app deep link", "link": MINI_APP_TG_LINK,
     "note": "The same link in tg:// form. It opens the installed Telegram app directly."},
    {"method": "Bot chat", "link": BOT_URL,
     "note": "Open the bot and use its menu button / launch button."},
]

ACCESS_FINDINGS = [
    "The Mini App is Epic Gift's own web page running inside Telegram. Telegram passes it signed launch data "
    "(initData) that identifies YOU to Epic Gift. That data goes only to Epic Gift's page; other websites, "
    "including EPIC ROCKET AI, never receive it.",
    "Logging in here with Telegram (Log In with Telegram / OpenID Connect, or the legacy widget) proves your "
    "identity to EPIC ROCKET AI only. The ID token contains your public profile and nothing else: it grants no "
    "access to your chats, to @epic_gift_bot conversations, to Mini App data or to Rocket game history. A logged-in "
    "account is therefore never shown as a connected game-data source, and results are never marked verified "
    "because of it.",
    "Epic Gift has published no API, export or feed for Rocket round history (searched December 2026: official "
    "bot, channel @epic_gift_official, support @epic_gift_support, Mini App directories).",
    "The Mini App's private backend calls are not a documented interface. Calling them from outside the app would "
    "bypass the Mini App's security model and is not done here.",
    "Therefore no verified Rocket results can be retrieved automatically today. Results can be synced only from a "
    "feed the operator authorises (EPIC_FEED_URL); otherwise use manual entry or CSV import.",
]

SEPARATE_CLIENT = {
    "summary": "Reading your private bot conversations would need a separate Telegram user client (MTProto). "
               "That is NOT implemented, and it would still not give access to Rocket results.",
    "requirements": [
        "An api_id and api_hash registered by you at my.telegram.org.",
        "Logging in to that client with your phone number and the login code Telegram sends. You would type the "
        "code into the client running on your own machine, never into this website.",
        "The resulting session file grants FULL access to your Telegram account (all chats and contacts). It must "
        "stay local on your own device, be encrypted at rest, never be uploaded to this or any server, and be "
        "revoked from Telegram Settings > Devices when you are finished.",
        "Your explicit, informed consent, and Epic Gift's terms permitting automated access.",
    ],
    "why_not": "Even with such a client, Rocket results are shown inside the Mini App web page, not as bot "
               "messages. Getting them would mean automating the Mini App or calling its private backend. That is "
               "an undocumented interface and bypasses the Mini App's security, so this project will not do it.",
}


def describe() -> dict:
    return {
        "target_bot": f"@{TARGET_BOT}",
        "mini_app_url": MINI_APP_URL,
        "open_methods": OPEN_METHODS,
        "results_accessible": False,
        "access_findings": ACCESS_FINDINGS,
        "separate_client": SEPARATE_CLIENT,
    }
