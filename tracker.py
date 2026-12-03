
import os
import json
import time
import requests
import ccxt
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from datetime import datetime, timezone

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
FILE = "active_trades.json"

EXCHANGE_IDS = [
    "bitget",
    "kucoinfutures",
    "okx",
    "mexc"
]


def load_trades():
    if not os.path.exists(FILE):
        return []
    try:
        with open(FILE, "r") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_trades(trades):
    temp_file = FILE + ".tmp"
    with open(temp_file, "w") as f:
        json.dump(trades, f, indent=2)
    os.replace(temp_file, FILE)


def reply_data(trade):
    """Reply to the original signal when its Telegram message ID exists."""
    data = {"chat_id": trade.get("telegram_chat_id") or CHAT_ID}
    message_id = trade.get("telegram_message_id")
    if message_id:
        data["reply_to_message_id"] = message_id
        data["allow_sending_without_reply"] = True
    return data


def send_message(message, trade=None):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = {"chat_id": CHAT_ID, "text": message}
    if trade is not None:
        data.update(reply_data(trade))
    response = requests.post(
        url,
        data=data,
        timeout=30
    )
    response.raise_for_status()
    if not response.json().get("ok"):
        raise RuntimeError("Telegram message failed")


def send_photo(path, caption, trade=None):
    url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
    data = {"chat_id": CHAT_ID, "caption": caption}
    if trade is not None:
        data.update(reply_data(trade))
    with open(path, "rb") as photo:
        response = requests.post(
            url,
            data=data,
            files={"photo": photo},
            timeout=45
        )
    response.raise_for_status()
    if not response.json().get("ok"):
        raise RuntimeError("Telegram photo failed")


def make_exchange(exchange_id):
    exchange_class = getattr(ccxt, exchange_id, None)
    if exchange_class is None:
        raise RuntimeError(f"CCXT exchange unavailable: {exchange_id}")

    return exchange_class({
        "enableRateLimit": True,
        "timeout": 20000,
        "options": {"defaultType": "swap"}
    })


def create_final_chart(exchange, trade, path):
    candles = exchange.fetch_ohlcv(
        trade["symbol"], "15m", limit=60
    )

    if not candles:
        raise RuntimeError("No chart candles returned")

    df = pd.DataFrame(
        candles,
        columns=["time", "open", "high", "low", "close", "volume"]
    )

    fig, (ax, vol_ax) = plt.subplots(
        2, 1, figsize=(13, 8), sharex=True,
        gridspec_kw={"height_ratios": [4, 1]}
    )

    fig.patch.set_facecolor("#0b111a")
    ax.set_facecolor("#0b111a")
    vol_ax.set_facecolor("#0b111a")

    for i, row in df.iterrows():
        color = (
            "#00d68f"
            if row["close"] >= row["open"]
            else "#ff5364"
        )

        ax.vlines(i, row["low"], row["high"], color=color, linewidth=1.1)

        bottom = min(row["open"], row["close"])
        height = max(abs(row["close"] - row["open"]), 1e-10)

        ax.add_patch(patches.Rectangle(
            (i - 0.3, bottom), 0.6, height,
            facecolor=color, edgecolor=color
        ))

        vol_ax.bar(i, row["volume"], color=color, width=0.6)

    levels = [
        ("ENTRY", float(trade["entry"]), "#ffffff"),
        ("SL", float(trade["sl"]), "#ff5364"),
        ("TP1", float(trade["targets"][0]), "#00d68f"),
        ("TP2", float(trade["targets"][1]), "#00d68f"),
        ("TP3", float(trade["targets"][2]), "#00d68f"),
        ("TP4", float(trade["targets"][3]), "#ffd166")
    ]

    for label, price, color in levels:
        ax.axhline(price, color=color, linestyle="--", linewidth=1)
        ax.text(
            1.005, price, f"{label} {price:.8g}",
            transform=ax.get_yaxis_transform(),
            color=color, fontsize=8, va="center"
        )

    ax.set_title(
        f"{trade['symbol']} | {trade['exchange'].upper()} | TP4 COMPLETE",
        color="#00d68f", fontsize=14, fontweight="bold"
    )

    ax.grid(alpha=0.12, color="white")
    ax.tick_params(colors="#aab4c3", labelsize=8)
    vol_ax.tick_params(colors="#aab4c3", labelsize=8)

    for axis in (ax, vol_ax):
        for spine in axis.spines.values():
            spine.set_color("#283444")

    plt.subplots_adjust(
        left=0.08, right=0.76, top=0.90, bottom=0.10, hspace=0.08
    )

    fig.savefig(path, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)


def check_one_trade(exchange, trade):
    side = trade["side"]
    entry = float(trade["entry"])
    sl = float(trade["sl"])
    targets = [float(x) for x in trade["targets"]]

    created = datetime.fromisoformat(trade["created_at"])
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)

    since = int(created.timestamp() * 1000)

    # Process candles after signal creation. Fetch up to 1000
    # one-minute candles; GitHub schedule gaps can exceed this.
    candles = exchange.fetch_ohlcv(
        trade["symbol"],
        "1m",
        since=since,
        limit=1000
    )

    last_processed = int(trade.get("last_processed_candle", 0))
    changed = False

    for candle in candles:
        candle_time, open_price, high, low, close, volume = candle

        if candle_time <= last_processed:
            continue

        # Ignore candle that was still forming at fetch time.
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        if candle_time + 60000 > now_ms:
            continue

        # Conservative rule: if SL and a target occur in
        # the same candle, treat SL as first.
        if side == "LONG":
            if low <= sl:
                trade["status"] = "STOP_LOSS"
                trade["exit_reason"] = "SL"
                trade["exit_time"] = datetime.now(timezone.utc).isoformat()
                trade["last_processed_candle"] = candle_time
                send_message(
                    f"❌ STOP LOSS HIT\n"
                    f"{trade['symbol']} | {trade['exchange'].upper()}\n"
                    f"Side: LONG\nEntry: {entry:.8g}\nSL: {sl:.8g}",
                    trade
                )
                return True

            for i, target in enumerate(targets, start=1):
                key = f"tp{i}_hit"
                if not trade.get(key, False) and high >= target:
                    trade[key] = True
                    send_message(
                        f"🎯 TP{i} HIT\n"
                        f"{trade['symbol']} | {trade['exchange'].upper()}\n"
                        f"Side: LONG\nTarget: {target:.8g}",
                        trade
                    )
                    changed = True

        else:
            if high >= sl:
                trade["status"] = "STOP_LOSS"
                trade["exit_reason"] = "SL"
                trade["exit_time"] = datetime.now(timezone.utc).isoformat()
                trade["last_processed_candle"] = candle_time
                send_message(
                    f"❌ STOP LOSS HIT\n"
                    f"{trade['symbol']} | {trade['exchange'].upper()}\n"
                    f"Side: SHORT\nEntry: {entry:.8g}\nSL: {sl:.8g}",
                    trade
                )
                return True

            for i, target in enumerate(targets, start=1):
                key = f"tp{i}_hit"
                if not trade.get(key, False) and low <= target:
                    trade[key] = True
                    send_message(
                        f"🎯 TP{i} HIT\n"
                        f"{trade['symbol']} | {trade['exchange'].upper()}\n"
                        f"Side: SHORT\nTarget: {target:.8g}",
                        trade
                    )
                    changed = True

        trade["last_processed_candle"] = candle_time
        changed = True

        if all(trade.get(f"tp{i}_hit", False) for i in range(1, 5)):
            trade["status"] = "TP4_COMPLETE"
            trade["exit_reason"] = "TP4"
            trade["exit_time"] = datetime.now(timezone.utc).isoformat()

            chart_path = (
                f"/tmp/final_{trade['exchange']}_{trade['base']}.png"
            )

            try:
                create_final_chart(exchange, trade, chart_path)

                caption = (
                    f"🏆 ALL TARGETS HIT — TP4 COMPLETE\n"
                    f"{trade['symbol']} | {trade['exchange'].upper()}\n"
                    f"Side: {side}\n"
                    f"Entry: {entry:.8g}\n"
                    f"TP1: {targets[0]:.8g} ✅\n"
                    f"TP2: {targets[1]:.8g} ✅\n"
                    f"TP3: {targets[2]:.8g} ✅\n"
                    f"TP4: {targets[3]:.8g} ✅"
                )

                send_photo(chart_path, caption, trade)

            except Exception as error:
                print("Final chart error:", str(error)[:150])
                send_message(
                    f"🏆 TP4 COMPLETE: {trade['symbol']}\n"
                    f"{trade['exchange'].upper()}\n"
                    "Final chart could not be delivered.",
                    trade
                )

            finally:
                if os.path.exists(chart_path):
                    os.remove(chart_path)

            return True

    return changed


def check_trades():
    trades = load_trades()
    changed = False

    for trade in trades:
        if trade.get("status") != "OPEN":
            continue

        exchange_id = trade.get("exchange")
        if exchange_id not in EXCHANGE_IDS:
            print("Unsupported exchange in trade:", exchange_id)
            continue

        exchange = None

        try:
            exchange = make_exchange(exchange_id)
            exchange.load_markets()

            if check_one_trade(exchange, trade):
                changed = True

        except Exception as error:
            print(
                "Tracking error:",
                exchange_id,
                trade.get("symbol"),
                str(error)[:180]
            )

        finally:
            if exchange is not None:
                try:
                    exchange.close()
                except Exception:
                    pass

        time.sleep(0.3)

    if changed:
        save_trades(trades)

    print("Trade tracking finished.")


if __name__ == "__main__":
    check_trades()
