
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
    with open(FILE, "w") as f:
        json.dump(trades, f, indent=2)


def send_message(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    r = requests.post(
        url,
        data={"chat_id": CHAT_ID, "text": message},
        timeout=30
    )
    r.raise_for_status()
    if not r.json().get("ok"):
        raise RuntimeError("Telegram message failed")


def send_photo(path, caption):
    url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
    with open(path, "rb") as photo:
        r = requests.post(
            url,
            data={"chat_id": CHAT_ID, "caption": caption},
            files={"photo": photo},
            timeout=45
        )
    r.raise_for_status()
    if not r.json().get("ok"):
        raise RuntimeError("Telegram photo failed")


def make_final_chart(exchange, trade, path):
    candles = exchange.fetch_ohlcv(
        trade["symbol"], "15m", limit=60
    )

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

        ax.vlines(i, row["low"], row["high"], color=color, linewidth=1)

        bottom = min(row["open"], row["close"])
        height = max(abs(row["close"] - row["open"]), 1e-10)

        ax.add_patch(patches.Rectangle(
            (i - 0.3, bottom), 0.6, height,
            facecolor=color, edgecolor=color
        ))

        vol_ax.bar(i, row["volume"], color=color, width=0.6)

    levels = [
        ("ENTRY", trade["entry"], "#ffffff"),
        ("SL", trade["sl"], "#ff5364"),
        ("TP1", trade["targets"][0], "#00d68f"),
        ("TP2", trade["targets"][1], "#00d68f"),
        ("TP3", trade["targets"][2], "#00d68f"),
        ("TP4", trade["targets"][3], "#ffd166")
    ]

    for label, price, color in levels:
        ax.axhline(price, color=color, linestyle="--", linewidth=1)
        ax.text(
            1.005, price, f"{label} {price:.8g}",
            transform=ax.get_yaxis_transform(),
            color=color, fontsize=8, va="center"
        )

    ax.set_title(
        f"{trade['symbol']} | BINANCE FUTURES | TP4 COMPLETE",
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


def check_trades():
    trades = load_trades()
    changed = False

    exchange = ccxt.binanceusdm({
        "enableRateLimit": True,
        "timeout": 25000
    })

    try:
        for trade in trades:
            if trade.get("status") != "OPEN":
                continue

            if trade.get("exchange") != "binanceusdm":
                continue

            try:
                now = datetime.now(timezone.utc)

                last_checked = trade.get("last_checked")
                if last_checked:
                    since = int(last_checked * 1000)
                else:
                    created = datetime.fromisoformat(
                        trade["created_at"]
                    )
                    if created.tzinfo is None:
                        created = created.replace(tzinfo=timezone.utc)
                    since = int(created.timestamp() * 1000)

                candles = exchange.fetch_ohlcv(
                    trade["symbol"],
                    "1m",
                    since=since,
                    limit=1000
                )

                if not candles:
                    trade["last_checked"] = now.timestamp()
                    changed = True
                    continue

                side = trade["side"]
                entry = float(trade["entry"])
                sl = float(trade["sl"])
                targets = [float(x) for x in trade["targets"]]

                stop_hit = False
                newly_hit = []

                # Process candles chronologically.
                # If SL and a target are both crossed in the
                # same candle, conservatively assume SL first.
                for candle in candles:
                    candle_time, open_price, high, low, close, volume = candle

                    if side == "LONG":
                        if low <= sl:
                            stop_hit = True
                            break

                        for i, target in enumerate(targets):
                            key = f"tp{i+1}_hit"
                            if high >= target and not trade.get(key, False):
                                trade[key] = True
                                newly_hit.append(i + 1)

                    else:
                        if high >= sl:
                            stop_hit = True
                            break

                        for i, target in enumerate(targets):
                            key = f"tp{i+1}_hit"
                            if low <= target and not trade.get(key, False):
                                trade[key] = True
                                newly_hit.append(i + 1)

                if stop_hit:
                    trade["status"] = "STOP_LOSS"
                    trade["last_checked"] = now.timestamp()

                    send_message(
                        f"❌ STOP LOSS HIT\n"
                        f"{trade['symbol']} | {side}\n"
                        f"Entry: {entry:.8g}\n"
                        f"SL: {sl:.8g}\n"
                        f"Binance Futures"
                    )

                    changed = True
                    continue

                for target_number in sorted(set(newly_hit)):
                    target = targets[target_number - 1]

                    send_message(
                        f"🎯 TP{target_number} HIT\n"
                        f"{trade['symbol']} | {side}\n"
                        f"Target: {target:.8g}\n"
                        f"Binance Futures"
                    )

                if all(trade.get(f"tp{i}_hit", False) for i in range(1, 5)):
                    trade["status"] = "TP4_COMPLETE"
                    trade["last_checked"] = now.timestamp()

                    chart_path = f"/tmp/final_{trade['base']}.png"

                    try:
                        make_final_chart(exchange, trade, chart_path)

                        caption = (
                            f"🏆 ALL TARGETS HIT — TP4 COMPLETE\n"
                            f"{trade['symbol']} | {side}\n"
                            f"Entry: {entry:.8g}\n"
                            f"TP1: {targets[0]:.8g} ✅\n"
                            f"TP2: {targets[1]:.8g} ✅\n"
                            f"TP3: {targets[2]:.8g} ✅\n"
                            f"TP4: {targets[3]:.8g} ✅\n\n"
                            f"Binance Futures | Final chart"
                        )

                        send_photo(chart_path, caption)

                    except Exception as error:
                        print("Final chart error:", str(error)[:150])
                        send_message(
                            f"🏆 TP4 COMPLETE: {trade['symbol']}\n"
                            "Final chart could not be delivered."
                        )

                    finally:
                        if os.path.exists(chart_path):
                            os.remove(chart_path)

                trade["last_checked"] = now.timestamp()
                changed = True

                time.sleep(0.2)

            except Exception as error:
                print(
                    "Trade tracking error:",
                    trade.get("symbol"),
                    str(error)[:150]
                )

        if changed:
            save_trades(trades)

    finally:
        exchange.close()


if __name__ == "__main__":
    check_trades()
