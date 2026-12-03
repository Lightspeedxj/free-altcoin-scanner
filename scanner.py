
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
from datetime import datetime, timezone, timedelta

# ========== SETTINGS ==========
TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
FILE = "active_trades.json"

# Major CCXT futures exchanges.
# Exchanges blocked or unavailable from GitHub are skipped.
EXCHANGE_IDS = [
    "bitget",
    "kucoinfutures",
    "okx",
    "mexc"
]

TIMEFRAME = "15m"
CONFIRM_TIMEFRAME = "1h"

MIN_SCORE = 8
MIN_VOLUME_RATIO = 1.2
MIN_RISK_REWARD = 2.0       # TP2 must offer at least 2R
MAX_ENTRY_DRIFT_RISK = 0.33 # reject if live price is > 0.33R from planned entry
MAX_PAIRS_PER_EXCHANGE = 100  # scan top 100 eligible USDT perpetual markets per exchange
MAX_SIGNALS_PER_SCAN = 5
MAX_SIGNALS_PER_DAY = 20
COOLDOWN_HOURS = 4

# ========== HISTORY ==========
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


# ========== TELEGRAM ==========
def send_photo(path, caption):
    url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
    with open(path, "rb") as photo:
        response = requests.post(
            url,
            data={"chat_id": CHAT_ID, "caption": caption},
            files={"photo": photo},
            timeout=40
        )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError("Telegram photo send failed")
    return payload["result"]["message_id"]


# ========== INDICATORS ==========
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

    # Ignore the currently-forming candle.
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


# ========== SIGNAL SCORE ==========
def get_signal(df15, df1h):
    a = indicators(df15)
    b = indicators(df1h)

    if not a or not b or a["avg_volume"] <= 0:
        return None

    volume_ratio = a["volume"] / a["avg_volume"]
    if volume_ratio < MIN_VOLUME_RATIO:
        return None

    long_checks = [
        a["close"] > a["ema20"],
        a["ema20"] > a["ema50"],
        a["macd"] > a["macd_signal"],
        50 < a["rsi"] < 72,
        volume_ratio >= MIN_VOLUME_RATIO
    ]

    short_checks = [
        a["close"] < a["ema20"],
        a["ema20"] < a["ema50"],
        a["macd"] < a["macd_signal"],
        28 < a["rsi"] < 50,
        volume_ratio >= MIN_VOLUME_RATIO
    ]

    long_score = sum(long_checks) * 2
    short_score = sum(short_checks) * 2

    long_trend = b["close"] > b["ema20"] and b["ema20"] > b["ema50"]
    short_trend = b["close"] < b["ema20"] and b["ema20"] < b["ema50"]

    if long_score >= MIN_SCORE and long_score > short_score and long_trend:
        return "LONG", long_score, volume_ratio, a

    if short_score >= MIN_SCORE and short_score > long_score and short_trend:
        return "SHORT", short_score, volume_ratio, a

    return None


# ========== RISK LEVELS ==========
def get_levels(df, side):
    previous = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - previous).abs(),
        (df["low"] - previous).abs()
    ], axis=1).max(axis=1)

    atr = tr.rolling(14).mean().iloc[-2]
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


# ========== SIGNAL CHART ==========
def create_chart(df, trade, path):
    data = df.tail(45).reset_index(drop=True)

    fig, (ax, volume_ax) = plt.subplots(
        2, 1, figsize=(13, 8), sharex=True,
        gridspec_kw={"height_ratios": [4, 1]}
    )

    fig.patch.set_facecolor("#0b111a")
    ax.set_facecolor("#0b111a")
    volume_ax.set_facecolor("#0b111a")

    for i, row in data.iterrows():
        color = "#00d68f" if row["close"] >= row["open"] else "#ff5364"
        ax.vlines(i, row["low"], row["high"], color=color, linewidth=1.2)
        bottom = min(row["open"], row["close"])
        height = max(abs(row["close"] - row["open"]), 1e-10)
        ax.add_patch(patches.Rectangle(
            (i - 0.3, bottom), 0.6, height,
            facecolor=color, edgecolor=color
        ))
        volume_ax.bar(i, row["volume"], color=color, width=0.6)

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
        f"{trade['symbol']} | {trade['exchange'].upper()} | "
        f"{trade['side']} | SCORE {trade['score']}/10",
        color="white", fontsize=13
    )

    ax.grid(alpha=0.12, color="white")
    ax.tick_params(colors="#aab4c3", labelsize=8)
    volume_ax.tick_params(colors="#aab4c3", labelsize=8)

    for axis in (ax, volume_ax):
        for spine in axis.spines.values():
            spine.set_color("#283444")

    plt.subplots_adjust(
        left=0.08, right=0.76, top=0.90, bottom=0.10, hspace=0.08
    )
    fig.savefig(path, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)


# ========== DUPLICATE / DAILY LIMITS ==========
def allowed(base, trades, now):
    daily = 0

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
                daily += 1

            if (
                trade.get("base", "").upper() == base
                and now - stamp < timedelta(hours=COOLDOWN_HOURS)
            ):
                return False, daily
        except Exception:
            pass

    return daily < MAX_SIGNALS_PER_DAY, daily


# ========== EXCHANGE DISCOVERY ==========
def make_exchange(exchange_id):
    exchange_class = getattr(ccxt, exchange_id, None)
    if exchange_class is None:
        return None

    return exchange_class({
        "enableRateLimit": True,
        "timeout": 15000,
        "options": {"defaultType": "swap"}
    })


def get_usdt_swap_symbols(exchange):
    markets = exchange.load_markets()

    symbols = [
        symbol for symbol, market in markets.items()
        if market.get("active", True)
        and market.get("swap") is True
        and market.get("linear") is True
        and market.get("settle") == "USDT"
    ]

    return symbols


def get_top_symbols(exchange, symbols):
    try:
        tickers = exchange.fetch_tickers(symbols)
    except Exception:
        tickers = exchange.fetch_tickers()

    ranked = []
    for symbol in symbols:
        ticker = tickers.get(symbol) or {}
        volume = ticker.get("quoteVolume")
        if volume is not None:
            ranked.append((float(volume), symbol))

    ranked.sort(reverse=True)
    return [symbol for _, symbol in ranked[:MAX_PAIRS_PER_EXCHANGE]]


# ========== SCAN ONE EXCHANGE ==========
def scan_exchange(exchange_id, trades):
    exchange = make_exchange(exchange_id)
    if exchange is None:
        return []

    found = []

    try:
        print(f"Connecting: {exchange_id}")
        symbols = get_usdt_swap_symbols(exchange)

        if not symbols:
            print(f"No USDT perpetual markets: {exchange_id}")
            return []

        symbols = get_top_symbols(exchange, symbols)
        print(f"{exchange_id}: scanning {len(symbols)} markets")

        for symbol in symbols:
            try:
                raw15 = exchange.fetch_ohlcv(symbol, TIMEFRAME, limit=100)
                raw1h = exchange.fetch_ohlcv(symbol, CONFIRM_TIMEFRAME, limit=100)

                columns = [
                    "timestamp", "open", "high", "low", "close", "volume"
                ]
                df15 = pd.DataFrame(raw15, columns=columns)
                df1h = pd.DataFrame(raw1h, columns=columns)

                if len(df15) < 60 or len(df1h) < 60:
                    continue

                result = get_signal(df15, df1h)
                if not result:
                    continue

                side, score, volume_ratio, info = result
                levels = get_levels(df15, side)
                if not levels:
                    continue

                entry, sl, targets = levels

                # Reject stale entries if the live market has moved too far
                # from the closed-candle entry before the alert is sent.
                ticker = exchange.fetch_ticker(symbol)
                live_price = ticker.get("last")
                risk = abs(entry - sl)
                if live_price is None or risk <= 0:
                    continue
                live_price = float(live_price)
                if abs(live_price - entry) > risk * MAX_ENTRY_DRIFT_RISK:
                    print(
                        f"Stale entry skipped {exchange_id} {symbol}: "
                        f"entry={entry:.8g}, live={live_price:.8g}"
                    )
                    continue

                # Validate direction, stop distance and minimum TP2 reward.
                if side == "LONG":
                    valid_levels = sl < entry < targets[0] < targets[1]
                else:
                    valid_levels = sl > entry > targets[0] > targets[1]
                reward_risk = abs(targets[1] - entry) / risk
                if not valid_levels or reward_risk < MIN_RISK_REWARD:
                    print(f"Risk/reward validation failed: {exchange_id} {symbol}")
                    continue

                base = symbol.split("/")[0].upper()
                candle_time = info["candle_time"]
                trade_id = f"{exchange_id}|{symbol}|{candle_time}|{side}"

                if any(t.get("id") == trade_id for t in trades):
                    continue

                now = datetime.now(timezone.utc)
                ok, daily_count = allowed(base, trades, now)
                if not ok or daily_count >= MAX_SIGNALS_PER_DAY:
                    continue

                found.append({
                    "id": trade_id,
                    "exchange": exchange_id,
                    "symbol": symbol,
                    "base": base,
                    "timeframe": TIMEFRAME,
                    "side": side,
                    "score": score,
                    "volume_ratio": volume_ratio,
                    "entry": entry,
                    "signal_live_price": live_price,
                    "entry_drift_risk": abs(live_price - entry) / risk,
                    "risk_reward_tp2": reward_risk,
                    "sl": sl,
                    "targets": targets,
                    "candle_time": candle_time,
                    "chart_data": df15.tail(45).to_dict("records")
                })

            except Exception as error:
                print(
                    f"Pair skipped {exchange_id} {symbol}: "
                    f"{str(error)[:120]}"
                )

            time.sleep(0.15)

    except Exception as error:
        print(f"Exchange skipped {exchange_id}: {str(error)[:180]}")

    finally:
        try:
            exchange.close()
        except Exception:
            pass

    return found


# ========== MAIN ==========
def scan():
    trades = load_trades()
    candidates = []

    for exchange_id in EXCHANGE_IDS:
        try:
            candidates.extend(scan_exchange(exchange_id, trades))
        except Exception as error:
            print(f"Exchange failed {exchange_id}: {str(error)[:150]}")

    candidates.sort(
        key=lambda x: (x["score"], x["volume_ratio"]),
        reverse=True
    )

    sent = 0

    for candidate in candidates:
        if sent >= MAX_SIGNALS_PER_SCAN:
            break

        now = datetime.now(timezone.utc)
        ok, daily_count = allowed(candidate["base"], trades, now)
        if not ok or daily_count >= MAX_SIGNALS_PER_DAY:
            continue

        chart_data = candidate.pop("chart_data")
        trade = {
            **candidate,
            "created_at": now.isoformat(),
            "status": "OPEN",
            "tp1_hit": False,
            "tp2_hit": False,
            "tp3_hit": False,
            "tp4_hit": False
        }

        chart_path = f"/tmp/{trade['exchange']}_{trade['base']}.png"

        try:
            create_chart(pd.DataFrame(chart_data), trade, chart_path)

            caption = (
                f"💎 MULTI-EXCHANGE FUTURES SIGNAL\n"
                f"{trade['symbol']}\n"
                f"Exchange: {trade['exchange'].upper()}\n"
                f"🔥 {trade['side']} | Score {trade['score']}/10\n"
                f"Timeframe: 15m + 1H confirmation\n"
                f"Volume: {trade['volume_ratio']:.2f}x\n\n"
                f"Entry: {trade['entry']:.8g}\n"
                f"Live price at alert: {trade['signal_live_price']:.8g}\n"
                f"TP2 R:R: 1:{trade['risk_reward_tp2']:.2f}\n"
                f"SL: {trade['sl']:.8g}\n"
                f"TP1: {trade['targets'][0]:.8g} (30%)\n"
                f"TP2: {trade['targets'][1]:.8g} (30%)\n"
                f"TP3: {trade['targets'][2]:.8g} (20%)\n"
                f"TP4: {trade['targets'][3]:.8g} (20%)\n\n"
                f"⚠️ Alert only. No orders are placed."
            )

            # Save Telegram's original signal message ID so every later
            # TP/SL update can reply directly to this signal.
            trade["telegram_message_id"] = send_photo(chart_path, caption)
            trade["telegram_chat_id"] = CHAT_ID
            trades.append(trade)
            save_trades(trades)
            sent += 1

            print(
                "Signal sent:",
                trade["exchange"], trade["symbol"],
                trade["side"], trade["score"]
            )

        except Exception as error:
            print("Signal delivery error:", str(error)[:180])

        finally:
            if os.path.exists(chart_path):
                os.remove(chart_path)

    print(
        "Scan complete | Exchanges:",
        len(EXCHANGE_IDS),
        "| Candidates:",
        len(candidates),
        "| Alerts sent:",
        sent
    )


if __name__ == "__main__":
    scan()
