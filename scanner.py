
import os
import time
import json
import requests
import ccxt
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from datetime import datetime, timezone, timedelta

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

EXCHANGES = ["binanceusdm", "bybit", "okx", "bitget", "kucoinfutures"]
FILE = "active_trades.json"

MAX_PER_SCAN = 3
MAX_PER_DAY = 10
COOLDOWN_HOURS = 6
MIN_VOLUME_RATIO = 1.5


def load_trades():
    if not os.path.exists(FILE):
        return []
    try:
        with open(FILE, "r") as f:
            return json.load(f)
    except Exception:
        return []


def save_trades(trades):
    with open(FILE, "w") as f:
        json.dump(trades, f, indent=2)


def indicators(df):
    c = df["close"]
    v = df["volume"]

    ema20 = c.ewm(span=20).mean()
    ema50 = c.ewm(span=50).mean()

    delta = c.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = -delta.clip(upper=0).rolling(14).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, 0.000001))

    macd = c.ewm(span=12).mean() - c.ewm(span=26).mean()
    macd_signal = macd.ewm(span=9).mean()

    i = len(df) - 2
    avg_volume = v.rolling(20).mean()

    return {
        "close": float(c.iloc[i]),
        "ema20": float(ema20.iloc[i]),
        "ema50": float(ema50.iloc[i]),
        "rsi": float(rsi.iloc[i]),
        "macd": float(macd.iloc[i]),
        "macd_signal": float(macd_signal.iloc[i]),
        "volume": float(v.iloc[i]),
        "avg_volume": float(avg_volume.iloc[i]),
        "candle_time": int(df["time"].iloc[i])
    }


def get_signal(df1h, df4h):
    a = indicators(df1h)
    b = indicators(df4h)

    if a["avg_volume"] <= 0:
        return None

    volume_ratio = a["volume"] / a["avg_volume"]

    long_conditions = [
        a["close"] > a["ema20"],
        a["ema20"] > a["ema50"],
        a["macd"] > a["macd_signal"],
        50 < a["rsi"] < 70,
        volume_ratio >= MIN_VOLUME_RATIO
    ]

    short_conditions = [
        a["close"] < a["ema20"],
        a["ema20"] < a["ema50"],
        a["macd"] < a["macd_signal"],
        30 < a["rsi"] < 50,
        volume_ratio >= MIN_VOLUME_RATIO
    ]

    long_trend = (
        b["close"] > b["ema20"]
        and b["ema20"] > b["ema50"]
    )

    short_trend = (
        b["close"] < b["ema20"]
        and b["ema20"] < b["ema50"]
    )

    if all(long_conditions) and long_trend:
        return "LONG", 10, volume_ratio, a

    if all(short_conditions) and short_trend:
        return "SHORT", 10, volume_ratio, a

    return None


def get_levels(df, side):
    i = len(df) - 2
    entry = float(df["close"].iloc[i])
    previous = df["close"].shift(1)

    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - previous).abs(),
        (df["low"] - previous).abs()
    ], axis=1).max(axis=1)

    atr = float(tr.rolling(14).mean().iloc[i])

    if pd.isna(atr) or atr <= 0:
        return None

    risk = atr * 1.5

    if side == "LONG":
        sl = entry - risk
        targets = [entry + risk * n for n in range(1, 5)]
    else:
        sl = entry + risk
        targets = [entry - risk * n for n in range(1, 5)]

    return entry, sl, targets


def create_chart(df, trade, path):
    data = df.tail(45).copy().reset_index(drop=True)

    fig, (ax, volume_ax) = plt.subplots(
        2, 1,
        figsize=(13, 8),
        sharex=True,
        gridspec_kw={"height_ratios": [4, 1]}
    )

    fig.patch.set_facecolor("#0b111a")
    ax.set_facecolor("#0b111a")
    volume_ax.set_facecolor("#0b111a")

    for i, row in data.iterrows():
        bullish = row["close"] >= row["open"]
        color = "#00d68f" if bullish else "#ff5364"

        ax.vlines(
            i, row["low"], row["high"],
            color=color, linewidth=1.2
        )

        bottom = min(row["open"], row["close"])
        height = max(abs(row["close"] - row["open"]), 0.00000001)

        ax.add_patch(patches.Rectangle(
            (i - 0.3, bottom),
            0.6, height,
            facecolor=color,
            edgecolor=color
        ))

        volume_ax.bar(
            i, row["volume"],
            color=color, width=0.6
        )

    levels = [
        ("ENTRY", trade["entry"], "#ffffff"),
        ("STOP LOSS", trade["sl"], "#ff5364"),
        ("TP1", trade["targets"][0], "#00d68f"),
        ("TP2", trade["targets"][1], "#00d68f"),
        ("TP3", trade["targets"][2], "#00d68f"),
        ("TP4", trade["targets"][3], "#00d68f")
    ]

    for label, price, color in levels:
        ax.axhline(
            price, color=color,
            linestyle="--", linewidth=1.1, alpha=0.9
        )
        ax.text(
            1.005, price, f" {label} {price:.8g}",
            transform=ax.get_yaxis_transform(),
            color=color, fontsize=8,
            va="center"
        )

    direction_color = (
        "#00d68f" if trade["side"] == "LONG" else "#ff5364"
    )

    fig.suptitle(
        f"{trade['symbol']} / 4H     {trade['side']} SIGNAL",
        color=direction_color,
        fontsize=17,
        fontweight="bold"
    )

    ax.set_title(
        f"{trade['exchange'].upper()}  |  SCORE {trade['score']}/10",
        color="white",
        fontsize=10
    )

    ax.grid(alpha=0.12, color="white")
    ax.tick_params(colors="#aab4c3", labelsize=8)
    volume_ax.tick_params(colors="#aab4c3", labelsize=8)

    for axis in [ax, volume_ax]:
        for spine in axis.spines.values():
            spine.set_color("#283444")

    plt.subplots_adjust(
        left=0.08, right=0.76,
        top=0.88, bottom=0.10,
        hspace=0.08
    )

    fig.savefig(
        path,
        dpi=150,
        facecolor=fig.get_facecolor()
    )
    plt.close(fig)


def send_signal(trade, chart_path):
    caption = (
        f"💎 {trade['symbol']} | 1H + 4H\n"
        f"🔥 CONFIRMED {trade['side']}\n"
        f"Score: {trade['score']}/10\n"
        f"Exchange: {trade['exchange'].upper()}\n"
        f"Volume: {trade['volume_ratio']:.2f}x\n\n"
        f"Entry: {trade['entry']:.8g}\n"
        f"SL: {trade['sl']:.8g}\n"
        f"Risk: {abs(trade['entry']-trade['sl'])/trade['entry']*100:.2f}%\n\n"
        f"TP1: {trade['targets'][0]:.8g} (30%)\n"
        f"TP2: {trade['targets'][1]:.8g} (30%)\n"
        f"TP3: {trade['targets'][2]:.8g} (20%)\n"
        f"TP4: {trade['targets'][3]:.8g} (20%)\n\n"
        "⚠️ Alert only. No orders are placed."
    )

    url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"

    with open(chart_path, "rb") as photo:
        response = requests.post(
            url,
            data={"chat_id": CHAT_ID, "caption": caption},
            files={"photo": photo},
            timeout=40
        )

    response.raise_for_status()

    if not response.json().get("ok"):
        raise RuntimeError("Telegram did not accept chart image")


def allowed(base, trades, now):
    today = now.date()
    daily_count = 0

    for trade in trades:
        created = trade.get("created_at")
        if not created:
            continue

        try:
            stamp = datetime.fromisoformat(created)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)

            stamp = stamp.astimezone(timezone.utc)

            if stamp.date() == today:
                daily_count += 1

            if trade.get("base", "").upper() == base:
                if now - stamp < timedelta(hours=COOLDOWN_HOURS):
                    return False, daily_count

        except Exception:
            continue

    return daily_count < MAX_PER_DAY, daily_count


def scan():
    trades = load_trades()
    now = datetime.now(timezone.utc)
    candidates = []

    for name in EXCHANGES:
        try:
            exchange_class = getattr(ccxt, name)
            exchange = exchange_class({
                "enableRateLimit": True,
                "timeout": 20000,
                "options": {"defaultType": "swap"}
            })

            markets = exchange.load_markets()

            futures = [
                (symbol, market)
                for symbol, market in markets.items()
                if market.get("active", True)
                and market.get("swap") is True
                and market.get("linear") is True
                and market.get("settle") == "USDT"
            ]

            print(name, "eligible futures:", len(futures))

            for symbol, market in futures:
                try:
                    candles1h = exchange.fetch_ohlcv(
                        symbol, "1h", limit=100
                    )
                    candles4h = exchange.fetch_ohlcv(
                        symbol, "4h", limit=100
                    )

                    if len(candles1h) < 60 or len(candles4h) < 60:
                        continue

                    df1h = pd.DataFrame(candles1h, columns=[
                        "time", "open", "high",
                        "low", "close", "volume"
                    ])

                    df4h = pd.DataFrame(candles4h, columns=[
                        "time", "open", "high",
                        "low", "close", "volume"
                    ])

                    result = get_signal(df1h, df4h)
                    if not result:
                        continue

                    side, score, volume_ratio, info = result
                    base = market.get("base", "").upper()

                    if not base:
                        continue

                    trade_id = (
                        f"{name}|{symbol}|1h|"
                        f"{info['candle_time']}|{side}"
                    )

                    if any(t.get("id") == trade_id for t in trades):
                        continue

                    levels = get_levels(df1h, side)
                    if not levels:
                        continue

                    entry, sl, targets = levels

                    candidates.append({
                        "id": trade_id,
                        "exchange": name,
                        "symbol": symbol,
                        "base": base,
                        "timeframe": "1h",
                        "side": side,
                        "score": score,
                        "volume_ratio": volume_ratio,
                        "entry": entry,
                        "sl": sl,
                        "targets": targets,
                        "candle_time": info["candle_time"],
                        "chart_data": df4h.tail(45).to_dict("records")
                    })

                except Exception as error:
                    print("Pair error:", symbol, str(error)[:120])

        except Exception as error:
            print("Exchange error:", name, str(error)[:200])

    candidates.sort(
        key=lambda x: x["volume_ratio"],
        reverse=True
    )

    sent_count = 0

    for candidate in candidates:
        if sent_count >= MAX_PER_SCAN:
            break

        now = datetime.now(timezone.utc)
        ok, daily_count = allowed(
            candidate["base"], trades, now
        )

        if not ok or daily_count >= MAX_PER_DAY:
            continue

        chart_df = pd.DataFrame(candidate.pop("chart_data"))

        trade = {
            **candidate,
            "created_at": now.isoformat(),
            "tp1_hit": False,
            "tp2_hit": False,
            "tp3_hit": False,
            "tp4_hit": False,
            "status": "OPEN"
        }

        chart_path = f"/tmp/{trade['base']}_{trade['timeframe']}.png"

        try:
            create_chart(chart_df, trade, chart_path)
            send_signal(trade, chart_path)

            trades.append(trade)
            save_trades(trades)

            sent_count += 1
            print("Chart signal sent:", trade["symbol"])

            time.sleep(1)

        except Exception as error:
            print("Signal delivery error:", str(error)[:200])

        finally:
            if os.path.exists(chart_path):
                os.remove(chart_path)

    print(
        "Chart scanner complete. Candidates:",
        len(candidates),
        "New alerts:",
        sent_count
    )


if __name__ == "__main__":
    scan()
