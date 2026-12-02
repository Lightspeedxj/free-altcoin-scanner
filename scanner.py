
import os
import time
import json
import requests
import ccxt
import pandas as pd

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

EXCHANGES = ["binanceusdm", "bybit", "okx", "bitget", "kucoinfutures"]
TIMEFRAMES = ["15m", "1h"]
MIN_SCORE = 8
FILE = "active_trades.json"


def notify(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    r = requests.post(
        url, data={"chat_id": CHAT_ID, "text": message}, timeout=20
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


def get_signal(df):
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
    avg_volume = v.rolling(20).mean()

    i = len(df) - 2
    long_score = 0
    short_score = 0

    if c.iloc[i] > ema20.iloc[i]:
        long_score += 2
    if ema20.iloc[i] > ema50.iloc[i]:
        long_score += 2
    if macd.iloc[i] > macd_signal.iloc[i]:
        long_score += 2
    if 50 < rsi.iloc[i] < 70:
        long_score += 2
    if v.iloc[i] > avg_volume.iloc[i]:
        long_score += 2

    if c.iloc[i] < ema20.iloc[i]:
        short_score += 2
    if ema20.iloc[i] < ema50.iloc[i]:
        short_score += 2
    if macd.iloc[i] < macd_signal.iloc[i]:
        short_score += 2
    if 30 < rsi.iloc[i] < 50:
        short_score += 2
    if v.iloc[i] > avg_volume.iloc[i]:
        short_score += 2

    if long_score >= MIN_SCORE:
        return "LONG", long_score
    if short_score >= MIN_SCORE:
        return "SHORT", short_score
    return None, 0


def get_levels(df, side):
    i = len(df) - 2
    entry = float(df["close"].iloc[i])
    prev = df["close"].shift(1)

    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev).abs(),
        (df["low"] - prev).abs()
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


def scan():
    trades = load_trades()
    known_ids = {t["id"] for t in trades}

    for name in EXCHANGES:
        try:
            exchange_class = getattr(ccxt, name)
            exchange = exchange_class({
                "enableRateLimit": True,
                "timeout": 20000,
                "options": {"defaultType": "swap"}
            })

            markets = exchange.load_markets()

            for symbol, market in markets.items():
                if not market.get("active", True):
                    continue
                if market.get("swap") is not True:
                    continue
                if market.get("linear") is not True:
                    continue
                if market.get("settle") != "USDT":
                    continue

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

                        candle_time = int(df["time"].iloc[-2])
                        trade_id = (
                            f"{name}|{symbol}|{timeframe}|"
                            f"{candle_time}|{side}"
                        )

                        if trade_id in known_ids:
                            continue

                        levels = get_levels(df, side)
                        if levels is None:
                            continue

                        entry, sl, targets = levels

                        trade = {
                            "id": trade_id,
                            "exchange": name,
                            "symbol": symbol,
                            "timeframe": timeframe,
                            "side": side,
                            "score": score,
                            "entry": entry,
                            "sl": sl,
                            "targets": targets,
                            "tp1_hit": False,
                            "tp2_hit": False,
                            "tp3_hit": False,
                            "tp4_hit": False,
                            "status": "OPEN",
                            "candle_time": candle_time
                        }

                        trades.append(trade)
                        known_ids.add(trade_id)
                        save_trades(trades)

                        notify(
                            f"🚨 FUTURES {side}\n"
                            f"{symbol}\n"
                            f"Exchange: {name.upper()}\n"
                            f"Timeframe: {timeframe}\n"
                            f"Score: {score}/10\n\n"
                            f"Entry: {entry:.8g}\n"
                            f"SL: {sl:.8g}\n"
                            f"TP1: {targets[0]:.8g}\n"
                            f"TP2: {targets[1]:.8g}\n"
                            f"TP3: {targets[2]:.8g}\n"
                            f"TP4: {targets[3]:.8g}\n\n"
                            "Alert only. No orders are placed."
                        )

                        time.sleep(1)

                    except Exception as e:
                        print("Pair error:", symbol, timeframe, str(e)[:150])

        except Exception as e:
            print("Exchange error:", name, str(e)[:200])

    print("Signal scan complete. Tracked trades:", len(trades))


if __name__ == "__main__":
    scan()
