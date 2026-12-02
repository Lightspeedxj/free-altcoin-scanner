
import os
import time
import requests
import ccxt
import pandas as pd

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

EXCHANGES = ["binance", "bybit", "okx", "bitget", "kucoin"]
TIMEFRAMES = ["15m", "1h"]
MIN_SCORE = 8

def telegram(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    requests.post(url, data={
        "chat_id": CHAT_ID,
        "text": message
    }, timeout=20)

def get_market_caps():
    caps = {}
    try:
        for start in [0, 1000, 2000]:
            url = "https://api.coinpaprika.com/v1/tickers"
            r = requests.get(url, params={
                "quotes": "USD",
                "limit": 1000,
                "start": start
            }, timeout=30)
            r.raise_for_status()
            for coin in r.json():
                symbol = coin.get("symbol", "").upper()
                market_cap = coin.get("quotes", {}).get("USD", {}).get("market_cap")
                if symbol and market_cap:
                    caps.setdefault(symbol, []).append(market_cap)
    except Exception as e:
        print("Market cap error:", e)

    # Ambiguous symbols are excluded.
    return {
        symbol: values[0]
        for symbol, values in caps.items()
        if len(values) == 1
    }

def score_signal(df):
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
    signal_line = macd.ewm(span=9).mean()

    last = len(df) - 1
    score_long = 0
    score_short = 0

    if close.iloc[last] > ema20.iloc[last]:
        score_long += 2
    if ema20.iloc[last] > ema50.iloc[last]:
        score_long += 2
    if macd.iloc[last] > signal_line.iloc[last]:
        score_long += 2
    if 50 < rsi.iloc[last] < 70:
        score_long += 2
    if volume.iloc[last] > volume.rolling(20).mean().iloc[last]:
        score_long += 2

    if close.iloc[last] < ema20.iloc[last]:
        score_short += 2
    if ema20.iloc[last] < ema50.iloc[last]:
        score_short += 2
    if macd.iloc[last] < signal_line.iloc[last]:
        score_short += 2
    if 30 < rsi.iloc[last] < 50:
        score_short += 2
    if volume.iloc[last] > volume.rolling(20).mean().iloc[last]:
        score_short += 2

    if score_long >= MIN_SCORE:
        return "LONG", score_long
    if score_short >= MIN_SCORE:
        return "SHORT", score_short
    return None, 0

def scan():
    caps = get_market_caps()
    seen = set()

    for exchange_name in EXCHANGES:
        try:
            exchange_class = getattr(ccxt, exchange_name)
            exchange = exchange_class({"enableRateLimit": True})
            markets = exchange.load_markets()

            for symbol, market in markets.items():
                if not market.get("active", True):
                    continue
                if not market.get("spot") and not market.get("swap"):
                    continue
                if not symbol.endswith("/USDT"):
                    continue

                base = symbol.split("/")[0].upper()
                if base not in caps or caps[base] >= 100_000_000:
                    continue

                for timeframe in TIMEFRAMES:
                    try:
                        key = (exchange_name, symbol, timeframe)
                        if key in seen:
                            continue

                        candles = exchange.fetch_ohlcv(
                            symbol, timeframe, limit=100
                        )
                        if len(candles) < 60:
                            continue

                        df = pd.DataFrame(candles, columns=[
                            "time", "open", "high",
                            "low", "close", "volume"
                        ])

                        side, score = score_signal(df)
                        if not side:
                            continue

                        price = float(df["close"].iloc[-1])
                        atr = (
                            (df["high"] - df["low"])
                            .rolling(14).mean().iloc[-1]
                        )
                        if not atr or pd.isna(atr):
                            continue

                        risk = float(atr) * 1.5
                        if side == "LONG":
                            sl = price - risk
                            targets = [
                                price + risk,
                                price + 2 * risk,
                                price + 3 * risk,
                                price + 4 * risk
                            ]
                        else:
                            sl = price + risk
                            targets = [
                                price - risk,
                                price - 2 * risk,
                                price - 3 * risk,
                                price - 4 * risk
                            ]

                        message = (
                            f"🚨 {side} SIGNAL\n"
                            f"Coin: {symbol}\n"
                            f"Exchange: {exchange_name.upper()}\n"
                            f"Timeframe: {timeframe}\n"
                            f"Market Cap: ${caps[base]:,.0f}\n"
                            f"Score: {score}/10\n\n"
                            f"Entry: {price:.8g}\n"
                            f"Stop Loss: {sl:.8g}\n"
                            f"TP1: {targets[0]:.8g}\n"
                            f"TP2: {targets[1]:.8g}\n"
                            f"TP3: {targets[2]:.8g}\n"
                            f"TP4: {targets[3]:.8g}\n\n"
                            f"⚠️ Educational alert, not financial advice."
                        )

                        telegram(message)
                        seen.add(key)
                        time.sleep(1)

                    except Exception as e:
                        print("Pair error:", symbol, timeframe, e)

        except Exception as e:
            print("Exchange error:", exchange_name, e)

if __name__ == "__main__":
    scan()
