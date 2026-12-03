
import os
import json
import time
from datetime import datetime, timezone, timedelta

import ccxt
import pandas as pd
import requests
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches


# ---------- SETTINGS ----------
TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

EXCHANGE_ID = "binanceusdm"
TRADE_FILE = "active_trades.json"

MIN_SCORE = 8                 # Only scores above 7/10
MIN_VOLUME_RATIO = 1.2
MAX_PER_SCAN = 5
MAX_PER_DAY = 20
MAX_PAIRS = 25
COOLDOWN_HOURS = 4

TIMEFRAME = "15m"
CONFIRM_TIMEFRAME = "1h"


# ---------- TRADE HISTORY ----------
def load_trades():
    if not os.path.exists(TRADE_FILE):
        return []

    try:
        with open(TRADE_FILE, "r") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_trades(trades):
    with open(TRADE_FILE, "w") as f:
        json.dump(trades, f, indent=2)


# ---------- INDICATORS ----------
def indicators(df):
    close = df["close"]
    volume = df["volume"]

    ema20 = close.ewm(span=20, adjust=False).mean()
    ema50 = close.ewm(span=50, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = -delta.clip(upper=0).rolling(14).mean()
    rs = gain / loss.replace(0, 0.000001)
    rsi = 100 - (100 / (1 + rs))

    macd = (
        close.ewm(span=12, adjust=False).mean()
        - close.ewm(span=26, adjust=False).mean()
    )
    macd_signal = macd.ewm(span=9, adjust=False).mean()
    avg_volume = volume.rolling(20).mean()

    # Last CLOSED candle; ignore currently forming candle.
    i = len(df) - 2

    values = [
        close.iloc[i], ema20.iloc[i], ema50.iloc[i],
        rsi.iloc[i], macd.iloc[i], macd_signal.iloc[i],
        volume.iloc[i], avg_volume.iloc[i]
    ]

    if any(pd.isna(x) for x in values):
        return None

    return {
        "close": float(close.iloc[i]),
        "ema20": float(ema20.iloc[i]),
        "ema50": float(ema50.iloc[i]),
        "rsi": float(rsi.iloc[i]),
        "macd": float(macd.iloc[i]),
        "macd_signal": float(macd_signal.iloc[i]),
        "volume": float(volume.iloc[i]),
        "avg_volume": float(avg_volume.iloc[i]),
        "candle_time": int(df["timestamp"].iloc[i])
    }


# ---------- SIGNAL SCORING ----------
def get_signal(df15m, df1h):
    a = indicators(df15m)
    b = indicators(df1h)

    if a is None or b is None:
        return None

    if a["avg_volume"] <= 0:
        return None

    volume_ratio = a["volume"] / a["avg_volume"]

    # Hard volume filter
    if volume_ratio < MIN_VOLUME_RATIO:
        return None

    long_conditions = [
        a["close"] > a["ema20"],
        a["ema20"] > a["ema50"],
        a["macd"] > a["macd_signal"],
        50 < a["rsi"] < 72,
        volume_ratio >= MIN_VOLUME_RATIO
    ]

    short_conditions = [
        a["close"] < a["ema20"],
        a["ema20"] < a["ema50"],
        a["macd"] < a["macd_signal"],
        28 < a["rsi"] < 50,
        volume_ratio >= MIN_VOLUME_RATIO
    ]

    long_score = sum(long_conditions) * 2
    short_score = sum(short_conditions) * 2

    long_trend = (
        b["close"] > b["ema20"]
        and b["ema20"] > b["ema50"]
    )

    short_trend = (
        b["close"] < b["ema20"]
        and b["ema20"] < b["ema50"]
    )

    if long_score >= MIN_SCORE and long_score > short_score:
        return {
            "side": "LONG",
            "score": long_score,
            "volume_ratio": volume_ratio,
            "info": a,
            "trend_confirmed": long_trend
        }

    if short_score >= MIN_SCORE and short_score > long_score:
        return {
            "side": "SHORT",
            "score": short_score,
            "volume_ratio": volume_ratio,
            "info": a,
            "trend_confirmed": short_trend
        }

    return None


# ---------- ENTRY / SL / TARGETS ----------
def get_levels(df, side):
    previous_close = df["close"].shift(1)

    true_range = pd.concat([
        df["high"] - df["low"],
        (df["high"] - previous_close).abs(),
        (df["low"] - previous_close).abs()
    ], axis=1).max(axis=1)

    atr = true_range.rolling(14).mean().iloc[-2]
    entry = float(df["close"].iloc[-2])

    if pd.isna(atr) or atr <= 0:
        return None

    risk = float(atr) * 1.5

    if side == "LONG":
        sl = entry - risk
        targets = [entry + risk * n for n in (1, 2, 3, 4)]
    else:
        sl = entry + risk
        targets = [entry - risk * n for n in (1, 2, 3, 4)]

    return entry, sl, targets


# ---------- CHART ----------
def create_chart(df, trade, path):
    data = df.tail(45).reset_index(drop=True)

    fig, (ax, vol_ax) = plt.subplots(
        2, 1, figsize=(13, 8), sharex=True,
        gridspec_kw={"height_ratios": [4, 1]}
    )

    fig.patch.set_facecolor("#0b111a")
    ax.set_facecolor("#0b111a")
    vol_ax.set_facecolor("#0b111a")

    for i, row in data.iterrows():
        up = row["close"] >= row["open"]
        color = "#00d68f" if up else "#ff5364"

        ax.vlines(i, row["low"], row["high"], color=color, linewidth=1.2)

        bottom = min(row["open"], row["close"])
        height = max(abs(row["close"] - row["open"]), 1e-10)

        ax.add_patch(patches.Rectangle(
            (i - 0.3, bottom), 0.6, height,
            facecolor=color, edgecolor=color
        ))

        vol_ax.bar(i, row["volume"], color=color, width=0.6)

    levels = [
        ("ENTRY", trade["entry"], "#ffffff"),
        ("STOP LOSS", trade["sl"], "#ff5364"),
        ("TP1", trade["targets"][0], "#00d68f"),
        ("TP2", trade["targets"][1], "#00d68f"),
        ("TP3", trade["targets"][2], "#00d68f"),
        ("TP4", trade["targets"][3], "#00d68f")
    ]

    for label, price, color in levels:
        ax.axhline(price, color=color, linestyle="--", linewidth=1)
        ax.text(
            1.005, price, f"{label} {price:.8g}",
            transform=ax.get_yaxis_transform(),
            color=color, fontsize=8, va="center"
        )

    side_color = "#00d68f" if trade["side"] == "LONG" else "#ff5364"

    fig.suptitle(
        f"{trade['symbol']}  |  BINANCE FUTURES  |  {trade['side']}",
        color=side_color, fontsize=15, fontweight="bold"
    )

    ax.set_title(
        f"15M ENTRY + 1H CONFIRMATION | SCORE {trade['score']}/10",
        color="white", fontsize=10
    )

    ax.grid(alpha=0.12, color="white")
    ax.tick_params(colors="#aab4c3", labelsize=8)
    vol_ax.tick_params(colors="#aab4c3", labelsize=8)

    for axis in (ax, vol_ax):
        for spine in axis.spines.values():
            spine.set_color("#283444")

    plt.subplots_adjust(
        left=0.08, right=0.76, top=0.88, bottom=0.10, hspace=0.08
    )

    fig.savefig(path, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)


# ---------- TELEGRAM ----------
def send_signal(trade, chart_path):
    trend = "Aligned" if trade["trend_confirmed"] else "Not aligned"

    caption = (
        f"💎 BINANCE FUTURES SIGNAL\n"
        f"{trade['symbol']} | 15M + 1H\n"
        f"🔥 {trade['side']} | Score {trade['score']}/10\n"
        f"1H trend: {trend}\n"
        f"Volume: {trade['volume_ratio']:.2f}x\n\n"
        f"Entry: {trade['entry']:.8g}\n"
        f"SL: {trade['sl']:.8g}\n\n"
        f"TP1: {trade['targets'][0]:.8g} (30%)\n"
        f"TP2: {trade['targets'][1]:.8g} (30%)\n"
        f"TP3: {trade['targets'][2]:.8g} (20%)\n"
        f"TP4: {trade['targets'][3]:.8g} (20%)\n\n"
        f"⚠️ Signal only. No orders are placed."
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
        raise RuntimeError("Telegram rejected photo")


# ---------- LIMITS / DUPLICATES ----------
def allowed(base, trades, now):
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

            if stamp.date() == now.date():
                daily_count += 1

            if trade.get("base", "").upper() == base:
                if now - stamp < timedelta(hours=COOLDOWN_HOURS):
                    return False, daily_count

        except Exception:
            continue

    return daily_count < MAX_PER_DAY, daily_count


# ---------- BINANCE FUTURES MARKETS ----------
def get_top_symbols(exchange):
    markets = exchange.load_markets()

    eligible = [
        symbol for symbol, market in markets.items()
        if market.get("active", True)
        and market.get("swap") is True
        and market.get("linear") is True
        and market.get("settle") == "USDT"
    ]

    tickers = exchange.fetch_tickers()

    eligible.sort(
        key=lambda symbol: (
            (tickers.get(symbol) or {}).get("quoteVolume") or 0
        ),
        reverse=True
    )

    return eligible[:MAX_PAIRS]


# ---------- MAIN SCANNER ----------
def scan():
    trades = load_trades()
    candidates = []

    exchange = ccxt.binanceusdm({
        "enableRateLimit": True,
        "timeout": 25000
    })

    try:
        symbols = get_top_symbols(exchange)
        print("Binance USDT-M futures selected:", len(symbols))

        for symbol in symbols:
            try:
                raw15 = exchange.fetch_ohlcv(symbol, "15m", limit=100)
                raw1h = exchange.fetch_ohlcv(symbol, "1h", limit=100)

                if len(raw15) < 60 or len(raw1h) < 60:
                    continue

                columns = [
                    "timestamp", "open", "high", "low", "close", "volume"
                ]

                df15 = pd.DataFrame(raw15, columns=columns)
                df1h = pd.DataFrame(raw1h, columns=columns)

                result = get_signal(df15, df1h)
                if not result:
                    continue

                side = result["side"]
                score = result["score"]
                info = result["info"]

                base = symbol.split("/")[0].upper()
                candle_time = info["candle_time"]

                trade_id = f"binanceusdm|{symbol}|15m|{candle_time}|{side}"

                if any(t.get("id") == trade_id for t in trades):
                    continue

                levels = get_levels(df15, side)
                if not levels:
                    continue

                entry, sl, targets = levels

                candidates.append({
                    "id": trade_id,
                    "exchange": EXCHANGE_ID,
                    "symbol": symbol,
                    "base": base,
                    "timeframe": "15m",
                    "side": side,
                    "score": score,
                    "volume_ratio": result["volume_ratio"],
                    "trend_confirmed": result["trend_confirmed"],
                    "entry": entry,
                    "sl": sl,
                    "targets": targets,
                    "candle_time": candle_time,
                    "chart_data": df15.tail(45).to_dict("records")
                })

            except Exception as error:
                print("Pair error:", symbol, str(error)[:150])

            time.sleep(0.15)

    finally:
        exchange.close()

    candidates.sort(
        key=lambda x: (
            x["trend_confirmed"],
            x["score"],
            x["volume_ratio"]
        ),
        reverse=True
    )

    sent = 0

    for candidate in candidates:
        if sent >= MAX_PER_SCAN:
            break

        now = datetime.now(timezone.utc)
        ok, daily_count = allowed(candidate["base"], trades, now)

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

        chart_path = f"/tmp/{trade['base']}_15m.png"

        try:
            create_chart(chart_df, trade, chart_path)
            send_signal(trade, chart_path)

            trades.append(trade)
            save_trades(trades)

            sent += 1
            print("Signal sent:", trade["symbol"], trade["side"], trade["score"])

        except Exception as error:
            print("Signal send error:", str(error)[:200])

        finally:
            if os.path.exists(chart_path):
                os.remove(chart_path)

    print(
        "Binance scanner complete | Candidates:",
        len(candidates),
        "| Alerts sent:",
        sent
    )


if __name__ == "__main__":
    scan()
