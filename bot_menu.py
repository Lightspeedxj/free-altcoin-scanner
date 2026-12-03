
import os
import json
import requests
from datetime import datetime, timezone

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = str(os.getenv("TELEGRAM_CHAT_ID", ""))
API = f"https://api.telegram.org/bot{TOKEN}"

TRADES_FILE = "active_trades.json"
OFFSET_FILE = "telegram_offset.json"

KEYBOARD = {
    "keyboard": [
        [{"text": "📡 Live Signals"}, {"text": "📊 Market Analysis"}],
        [{"text": "🚀 Top Altcoins"}, {"text": "📂 Open Trades"}],
        [{"text": "🎯 TP/SL History"}, {"text": "📈 Performance"}],
        [{"text": "🔄 Refresh Scanner"}, {"text": "⚙️ Settings"}]
    ],
    "resize_keyboard": True
}


def send_message(text, keyboard=False):
    payload = {
        "chat_id": CHAT_ID,
        "text": text
    }

    if keyboard:
        payload["reply_markup"] = KEYBOARD

    requests.post(
        f"{API}/sendMessage",
        json=payload,
        timeout=20
    ).raise_for_status()


def load_trades():
    try:
        with open(TRADES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def get_value(trade, *keys, default="N/A"):
    for key in keys:
        value = trade.get(key)
        if value is not None:
            return value
    return default


def live_signals():
    trades = load_trades()
    opened = [t for t in trades if t.get("status") == "OPEN"]

    if not opened:
        return "📡 No open signals currently."

    lines = ["📡 LIVE SIGNALS\n"]

    for t in opened[-8:]:
        lines.append(
            f"{get_value(t, 'symbol')}\n"
            f"Exchange: {get_value(t, 'exchange')}\n"
            f"Side: {get_value(t, 'side')}\n"
            f"Score: {get_value(t, 'score')}/10\n"
            f"Entry: {get_value(t, 'entry')}\n"
        )

    return "\n".join(lines)


def open_trades():
    trades = load_trades()
    opened = [t for t in trades if t.get("status") == "OPEN"]

    if not opened:
        return "📂 No open trades."

    lines = ["📂 OPEN TRADES\n"]

    for t in opened[-15:]:
        lines.append(
            f"{get_value(t, 'symbol')} | "
            f"{get_value(t, 'exchange')}\n"
            f"{get_value(t, 'side')} | "
            f"Entry: {get_value(t, 'entry')}\n"
        )

    return "\n".join(lines)


def trade_history():
    trades = load_trades()
    closed = [t for t in trades if t.get("status") != "OPEN"]

    if not closed:
        return "🎯 No completed trades yet."

    lines = ["🎯 RECENT TRADE HISTORY\n"]

    for t in closed[-10:]:
        lines.append(
            f"{get_value(t, 'symbol')} | "
            f"{get_value(t, 'exchange')}\n"
            f"Status: {get_value(t, 'status')}\n"
        )

    return "\n".join(lines)


def performance():
    trades = load_trades()
    closed = [t for t in trades if t.get("status") != "OPEN"]

    if not closed:
        return "📈 No completed trades for performance report yet."

    wins = sum(
        1 for t in closed
        if "TP" in str(t.get("status", "")).upper()
    )

    losses = sum(
        1 for t in closed
        if "STOP" in str(t.get("status", "")).upper()
    )

    total = len(closed)
    rate = wins / total * 100 if total else 0

    return (
        "📈 PERFORMANCE REPORT\n\n"
        f"Completed trades: {total}\n"
        f"TP completed: {wins}\n"
        f"Stop losses: {losses}\n"
        f"TP completion ratio: {rate:.1f}%\n\n"
        "Note: This is a basic status-based report, "
        "not a verified profitability calculation."
    )


def handle_message(message):
    chat = message.get("chat", {})
    if str(chat.get("id")) != CHAT_ID:
        return

    text = message.get("text", "").strip().lower()

    if text in ("/start", "/menu", "/help", "menu"):
        send_message(
            "💎 SIGNALLIGHTDXJ\n"
            "Crypto Futures Scanner\n\n"
            "Choose an option below:",
            keyboard=True
        )

    elif text in ("/signals", "📡 live signals"):
        send_message(live_signals(), keyboard=True)

    elif text in ("/trades", "📂 open trades"):
        send_message(open_trades(), keyboard=True)

    elif text in ("/history", "🎯 tp/sl history"):
        send_message(trade_history(), keyboard=True)

    elif text in ("/performance", "📈 performance"):
        send_message(performance(), keyboard=True)

    elif text in ("/analyze", "📊 market analysis"):
        send_message(
            "📊 Market Analysis\n\n"
            "The scanner uses 15m indicators with 1H confirmation.\n"
            "Open GitHub Actions logs for the latest scan details.",
            keyboard=True
        )

    elif text in ("/trending", "🚀 top altcoins"):
        send_message(
            "🚀 Top Altcoins\n\n"
            "The scanner currently checks its selected "
            "high-volume USDT perpetual markets.\n"
            "Latest qualifying signals: use Live Signals.",
            keyboard=True
        )

    elif text in ("/scan", "🔄 refresh scanner"):
        send_message(
            "🔄 Scanner runs through GitHub Actions.\n\n"
            "This free menu cannot start a new scan instantly. "
            "The scheduled workflow will run automatically.",
            keyboard=True
        )

    elif text in ("/settings", "⚙️ settings"):
        send_message(
            "⚙️ SETTINGS\n\n"
            "Signal threshold: 8/10\n"
            "Timeframes: 15m + 1H\n"
            "Mode: Alert only\n"
            "Orders: Disabled",
            keyboard=True
        )


def load_offset():
    try:
        with open(OFFSET_FILE, "r", encoding="utf-8") as f:
            return int(json.load(f).get("offset", 0))
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        return 0


def save_offset(offset):
    with open(OFFSET_FILE, "w", encoding="utf-8") as f:
        json.dump({"offset": offset}, f)


def main():
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram environment variables missing")

    offset = load_offset()

    # Register Telegram slash commands
    commands = [
        {"command": "start", "description": "Open main menu"},
        {"command": "signals", "description": "View live signals"},
        {"command": "trades", "description": "View open trades"},
        {"command": "history", "description": "View TP/SL history"},
        {"command": "performance", "description": "View performance"},
        {"command": "analyze", "description": "Market analysis"},
        {"command": "trending", "description": "Top altcoins"},
        {"command": "scan", "description": "Scanner information"},
        {"command": "settings", "description": "View settings"}
    ]

    requests.post(
        f"{API}/setMyCommands",
        json={"commands": commands},
        timeout=20
    ).raise_for_status()

    # Read pending messages once per GitHub Actions run
    response = requests.get(
        f"{API}/getUpdates",
        params={
            "offset": offset,
            "timeout": 1,
            "allowed_updates": json.dumps(["message"])
        },
        timeout=15
    )
    response.raise_for_status()

    updates = response.json().get("result", [])

    for update in updates:
        offset = update["update_id"] + 1
        save_offset(offset)

        message = update.get("message")
        if message:
            handle_message(message)

    print(f"Menu check complete. Updates processed: {len(updates)}")


if __name__ == "__main__":
    main()
