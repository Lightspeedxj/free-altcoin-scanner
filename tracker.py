
import ccxt
import requests
import json
import os
from datetime import datetime, timezone

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
FILE = "active_trades.json"

EXCHANGES = [
    "binanceusdm",
    "bybit",
    "okx",
    "bitget",
    "kucoinfutures"
]


def notify(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    r = requests.post(
        url,
        data={"chat_id": CHAT_ID, "text": message},
        timeout=20
    )
    r.raise_for_status()


def load_trades():
    if not os.path.exists(FILE):
        return []

    with open(FILE, "r") as f:
        return json.load(f)


def save_trades(trades):
    with open(FILE, "w") as f:
        json.dump(trades, f, indent=2)


def check_trades():
    trades = load_trades()
    changed = False

    for trade in trades:
        if trade.get("status") != "OPEN":
            continue

        exchange_name = trade["exchange"]
        exchange_class = getattr(ccxt, exchange_name)

        exchange = exchange_class({
            "enableRateLimit": True,
            "timeout": 20000,
            "options": {"defaultType": "swap"}
        })

        try:
            ticker = exchange.fetch_ticker(trade["symbol"])
            price = ticker.get("last")

            if price is None:
                continue

            price = float(price)
            side = trade["side"]

            if side == "LONG":
                sl_hit = price <= trade["sl"]
                target_hits = [
                    price >= target for target in trade["targets"]
                ]
            else:
                sl_hit = price >= trade["sl"]
                target_hits = [
                    price <= target for target in trade["targets"]
                ]

            if sl_hit:
                trade["status"] = "STOP_LOSS"
                notify(
                    f"❌ STOP LOSS HIT\n"
                    f"{trade['symbol']} {side}\n"
                    f"Exchange: {exchange_name}\n"
                    f"Price: {price}"
                )
                changed = True
                continue

            for i, hit in enumerate(target_hits):
                key = f"tp{i+1}_hit"

                if hit and not trade.get(key, False):
                    trade[key] = True
                    notify(
                        f"🎯 TP{i+1} HIT!\n"
                        f"{trade['symbol']} {side}\n"
                        f"Price: {price}"
                    )
                    changed = True

            if all(trade.get(f"tp{i}_hit", False) for i in range(1, 5)):
                trade["status"] = "TP4_COMPLETE"
                notify(f"🏆 TP4 COMPLETE\n{trade['symbol']} {side}")
                changed = True

            trade["last_checked"] = datetime.now(
                timezone.utc
            ).isoformat()

        except Exception as error:
            print("Tracker error:", exchange_name, trade["symbol"], str(error))

    if changed:
        save_trades(trades)


if __name__ == "__main__":
    check_trades()
