
import os
import time
import requests
import ccxt
import pandas as pd

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

# Futures-only exchanges
EXCHANGES = [
    "binanceusdm",
    "bybit",
    "okx",
    "bitget",
    "kucoinfutures"
]

TIMEFRAMES = ["15m", "1h"]
MIN_SCORE = 8


def send_telegram(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    response = requests.post(
        url,
        data={"chat_id": CHAT_ID, "text": message},
        timeout=20
    )
    response.raise_for_status()


def get_signal(df):
    close = df["close"]
    volume = df["volume"]

    ema20 = close.ewm(span=20).mean()
    ema50 = close.ewm(span=50).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = -delta.clip(upper=0).rolling(14).mean()
    rs = gain / loss.replace(0, 0.000001)
    rsi = 100 - (100 / (1 + rs))

    macd = close.ewm(span=12).mean() - close.ewm(span=26).mean()
    macd_signal = macd.ewm(span=9).mean()
    avg_volume = volume.rolling(20).mean()

    i = len(df) - 2  # Last completed candle

    long_score = 0
    short_score = 0

    if close.iloc[i] > ema20.iloc[i]:
        long_score += 2
    if ema20.iloc[i] > ema50.iloc[i]:
        long_score += 2
    if macd.iloc[i] > macd_signal.iloc[i]:
        long_score += 2
    if 50 < rsi.iloc[i] < 70:
        long_score += 2
    if volume.iloc[i] > avg_volume.iloc[i]:
        long_score += 2

    if close.iloc[i] < ema20.iloc[i]:
        short_score += 2
    if ema20.iloc[i] < ema50.iloc[i]:
        short_score += 2
    if macd.iloc[i] < macd_signal.iloc[i]:
        short_score += 2
    if 30 < rsi.iloc[i] < 50:
        short_score += 2
    if volume.iloc[i] > avg_volume.iloc[i]:
        short_score += 2

    if long_score >= MIN_SCORE:
        return "LONG", long_score
    if short_score >= MIN_SCORE:
        return "SHORT", short_score

    return None, 0


def calculate_levels(df, side):
    i = len(df) - 2
    entry = float(df["close"].iloc[i])

    previous_close = df["close"].shift(1)

    true_range = pd.concat([
        df["high"] - df["low"],
        (df["high"] - previous_close).abs(),
        (df["low"] - previous_close).abs()
    ], axis=1).max(axis=1)

    atr = float(true_range.rolling(14).mean().iloc[i])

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


def scan():
    sent = set()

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
                and market.get("quote") == "USDT"
            ]

            print(name, "USDT perpetual markets:", len(futures))

            for symbol, market in futures:
                for timeframe in TIMEFRAMES:
                    try:
                        candles = exchange.fetch_ohlcv(
                            symbol, timeframe, limit=100
                        )

                        if len(candles) < 60:
                            continue

                        df = pd.DataFrame(candles, columns=[
                            "time", "open", "high",
                            "low", "close", "volume"
                        ])

                        side, score = get_signal(df)

                        if side is None:
                            continue

                        key = (name, symbol, timeframe, side)
                        if key in sent:
                            continue

                        levels = calculate_levels(df, side)
                        if levels is None:
                            continue

                        entry, sl, targets = levels

                        message = (
                            f"🚨 FUTURES {side} SIGNAL\n"
                            f"Coin: {symbol}\n"
                            f"Exchange: {name.upper()}\n"
                            f"Market: USDT Perpetual\n"
                            f"Timeframe: {timeframe}\n"
                            f"Score: {score}/10\n\n"
                            f"Entry: {entry:.8g}\n"
                            f"Stop Loss: {sl:.8g}\n"
                            f"TP1: {targets[0]:.8g}\n"
                            f"TP2: {targets[1]:.8g}\n"
                            f"TP3: {targets[2]:.8g}\n"
                            f"TP4: {targets[3]:.8g}\n\n"
                            "⚠️ Alert only. Verify liquidity, "
                            "fees and slippage before trading."
                        )

                        send_telegram(message)
                        sent.add(key)
                        print("Signal sent:", name, symbol, timeframe)
                        time.sleep(1)

                    except Exception as error:
                        print(
                            "Pair error:",
                            symbol,
                            timeframe,
                            str(error)[:200]
                        )

        except Exception as error:
            print("Exchange error:", name, str(error)[:300])

    print("Scan completed.")


if __name__ == "__main__":
    scan()
