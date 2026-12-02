
import os
import time
import json
import requests
import ccxt
import pandas as pd
from datetime import datetime, timezone, timedelta

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

EXCHANGES = [
    "binanceusdm", "bybit", "okx",
    "bitget", "kucoinfutures"
]

FILE = "active_trades.json"
MAX_PER_SCAN = 3
MAX_PER_DAY = 10
COOLDOWN_HOURS = 6
MIN_VOLUME_RATIO = 1.5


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
    rsi = 100 - 100 / (
        1 + gain / loss.replace(0, 0.000001)
    )

    macd = c.ewm(span=12).mean() - c.ewm(span=26).mean()
    macd_signal = macd.ewm(span=9).mean()

    avg_volume = v.rolling(20).mean()

    i = len(df) - 2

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


def get_strict_signal(df15, df1h):
    a = indicators(df15)
    b = indicators(df1h)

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

    long_1h = (
        b["close"] > b["ema20"]
        and b["ema20"] > b["ema50"]
    )

    short_1h = (
        b["close"] < b["ema20"]
        and b["ema20"] < b["ema50"]
    )

    if all(long_conditions) and long_1h:
        return "LONG", 10, volume_ratio, a

    if all(short_conditions) and short_1h:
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


def trade_base(trade):
    if trade.get("base"):
        return trade["base"].upper()
    return trade.get("symbol", "").split("/")[0].upper()


def allowed(base, trades, now):
    today = now.date().isoformat()
    daily_count = 0

    for trade in trades:
        created = trade.get("created_at")

        if not created:
            continue

        try:
            stamp = datetime.fromisoformat(created)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)

            if stamp.astimezone(timezone.utc).date().isoformat() == today:
                daily_count += 1

            if trade_base(trade) == base:
                if now - stamp.astimezone(timezone.utc) < timedelta(
                    hours=COOLDOWN_HOURS
                ):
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

            print(name, "eligible USDT perpetuals:", len(futures))

            for symbol, market in futures:
                try:
                    candles15 = exchange.fetch_ohlcv(
                        symbol, "15m", limit=100
                    )
                    candles1h = exchange.fetch_ohlcv(
                        symbol, "1h", limit=100
                    )

                    if len(candles15) < 60 or len(candles1h) < 60:
                        continue

                    df15 = pd.DataFrame(candles15, columns=[
                        "time", "open", "high",
                        "low", "close", "volume"
                    ])

                    df1h = pd.DataFrame(candles1h, columns=[
                        "time", "open", "high",
                        "low", "close", "volume"
                    ])

                    result = get_strict_signal(df15, df1h)
                    if not result:
                        continue

                    side, score, volume_ratio, info = result
                    base = market.get("base", "").upper()

                    if not base:
                        continue

                    trade_id = (
                        f"{name}|{symbol}|15m|"
                        f"{info['candle_time']}|{side}"
                    )

                    if any(t.get("id") == trade_id for t in trades):
                        continue

                    levels = get_levels(df15, side)
                    if not levels:
                        continue

                    entry, sl, targets = levels

                    candidates.append({
                        "id": trade_id,
                        "exchange": name,
                        "symbol": symbol,
                        "base": base,
                        "timeframe": "15m",
                        "side": side,
                        "score": score,
                        "volume_ratio": volume_ratio,
                        "entry": entry,
                        "sl": sl,
                        "targets": targets,
                        "candle_time": info["candle_time"]
                    })

                except Exception as error:
                    print("Pair error:", symbol, str(error)[:120])

        except Exception as error:
            print("Exchange error:", name, str(error)[:200])

    # Strongest relative volume setups first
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

        trade = {
            **candidate,
            "created_at": now.isoformat(),
            "tp1_hit": False,
            "tp2_hit": False,
            "tp3_hit": False,
            "tp4_hit": False,
            "status": "OPEN"
        }

        message = (
            f"🔥 STRICT FUTURES {trade['side']}\n"
            f"Coin: {trade['symbol']}\n"
            f"Exchange: {trade['exchange'].upper()}\n"
            f"Timeframe: 15m + 1H confirmation\n"
            f"Score: {trade['score']}/10\n"
            f"Volume: {trade['volume_ratio']:.2f}x average\n\n"
            f"Entry: {trade['entry']:.8g}\n"
            f"SL: {trade['sl']:.8g}\n"
            f"TP1: {trade['targets'][0]:.8g}\n"
            f"TP2: {trade['targets'][1]:.8g}\n"
            f"TP3: {trade['targets'][2]:.8g}\n"
            f"TP4: {trade['targets'][3]:.8g}\n\n"
            "Strict filter alert. Not a verified win probability."
        )

        try:
            notify(message)
            trades.append(trade)
            save_trades(trades)
            sent_count += 1
            print("Strict signal sent:", trade["symbol"])
            time.sleep(1)
        except Exception as error:
            print("Telegram/save error:", str(error)[:200])

    print(
        "Strict scan complete. Candidates:",
        len(candidates),
        "New alerts:",
        sent_count
    )


if __name__ == "__main__":
    scan()
