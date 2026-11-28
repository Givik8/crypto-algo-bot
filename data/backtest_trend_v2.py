"""
Бэктест v2: сравнение 4 спотовых стратегий на портфеле из 4 монет
(BTC, ETH, SOL, BNB) за 6 лет с разбивкой по годам.
Издержки: 0.15% на сделку (0.10% комиссия + 0.05% проскальзывание).
Исполнение: сигнал по закрытию вчерашней свечи -> сделка по открытию сегодняшней.
"""
import ccxt
import time
from datetime import datetime, timezone

COINS = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"]
COST_PER_SIDE = 0.0015  # 0.15% (комиссия + проскальзывание)
START_CAPITAL = 1000.0  # $1000 всего ($250 на каждую монету)


def fetch_daily_map(symbol: str, years_back: int = 6) -> dict:
    exchange = ccxt.binance({"enableRateLimit": True})
    since = int((time.time() - years_back * 365 * 24 * 60 * 60) * 1000)
    candles_by_date = {}
    print(f"⏳ Качаем {symbol}...")

    while True:
        batch = exchange.fetch_ohlcv(symbol, timeframe="1d", since=since, limit=1000)
        if not batch:
            break
        for c in batch:
            date_str = datetime.fromtimestamp(c[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            candles_by_date[date_str] = c
        last_ts = batch[-1][0]
        if last_ts + 1 <= since or len(batch) < 1000:
            break
        since = last_ts + 1
        time.sleep(0.25)

    return candles_by_date


def calc_ema(values: list, period: int) -> list:
    ema = [None] * len(values)
    k = 2 / (period + 1)
    ema[period - 1] = sum(values[:period]) / period
    for i in range(period, len(values)):
        ema[i] = values[i] * k + ema[i - 1] * (1 - k)
    return ema


def calc_atr(candles: list, period: int = 14) -> list:
    tr = [0.0] * len(candles)
    for i in range(1, len(candles)):
        high, low, prev_close = candles[i][2], candles[i][3], candles[i - 1][4]
        tr[i] = max(high - low, abs(high - prev_close), abs(low - prev_close))
    atr = [None] * len(candles)
    atr[period] = sum(tr[1 : period + 1]) / period
    for i in range(period + 1, len(candles)):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


def calc_max_dd(curve: list) -> float:
    peak = curve[0]
    max_dd = 0.0
    for val in curve:
        if val > peak:
            peak = val
        dd = (peak - val) / peak * 100
        if dd > max_dd:
            max_dd = dd
    return max_dd


def simulate_coin(candles: list, strategy: str, start_idx: int, capital: float):
    highs = [c[2] for c in candles]
    lows = [c[3] for c in candles]
    closes = [c[4] for c in candles]

    ema50 = calc_ema(closes, 50)
    ema200 = calc_ema(closes, 200)
    atr14 = calc_atr(candles, 14)

    usdt = capital
    coin = 0.0
    trades = 0
    peak_close = 0.0
    curve = []

    if strategy == "buy_hold":
        coin = (usdt * (1 - COST_PER_SIDE)) / candles[start_idx][1]
        usdt = 0.0
        trades = 1
        for i in range(start_idx, len(candles)):
            curve.append(coin * closes[i])
        return curve, trades

    for i in range(start_idx, len(candles)):
        open_p = candles[i][1]
        close_p = closes[i]
        prev_close = closes[i - 1]

        buy_signal = False
        sell_signal = False

        if strategy == "ema200_buf":
            e200 = ema200[i - 1]
            if coin == 0.0 and prev_close > e200 * 1.03:
                buy_signal = True
            elif coin > 0.0 and prev_close < e200 * 0.97:
                sell_signal = True

        elif strategy == "donchian":
            high_50 = max(highs[i - 51 : i - 1])
            low_20 = min(lows[i - 21 : i - 1])
            if coin == 0.0 and prev_close > high_50:
                buy_signal = True
            elif coin > 0.0 and prev_close < low_20:
                sell_signal = True

        elif strategy == "ema_atr":
            e50 = ema50[i - 1]
            e200 = ema200[i - 1]
            a14 = atr14[i - 1]
            if coin == 0.0 and prev_close > e50 and e50 > e200:
                buy_signal = True
            elif coin > 0.0:
                if prev_close > peak_close:
                    peak_close = prev_close
                stop_price = peak_close - 3.0 * a14
                if prev_close < stop_price or prev_close < e200:
                    sell_signal = True

        if buy_signal and usdt > 0:
            coin = (usdt * (1 - COST_PER_SIDE)) / open_p
            usdt = 0.0
            peak_close = open_p
            trades += 1
        elif sell_signal and coin > 0:
            usdt = (coin * open_p) * (1 - COST_PER_SIDE)
            coin = 0.0
            peak_close = 0.0
            trades += 1

        curve.append(usdt + coin * close_p)

    return curve, trades


def run():
    raw_maps = {sym: fetch_daily_map(sym, years_back=6) for sym in COINS}

    # Находим общие даты для всех 4 монет, чтобы сравнение было синхронным
    common_dates = sorted(set.intersection(*(set(m.keys()) for m in raw_maps.values())))
    start_idx = 201
    if len(common_dates) <= start_idx + 50:
        print("❌ Недостаточно общих данных.")
        return

    aligned = {sym: [raw_maps[sym][d] for d in common_dates] for sym in COINS}
    eval_dates = common_dates[start_idx:]
    total_days = len(eval_dates)
    per_coin_cap = START_CAPITAL / len(COINS)

    strategies = [
        ("buy_hold", "1. Buy & Hold (эталон)"),
        ("ema200_buf", "2. EMA 200 + буфер 3%"),
        ("donchian", "3. Дончиан 50/20 (пробой)"),
        ("ema_atr", "4. EMA 50/200 + стоп 3xATR"),
    ]

    portfolio_curves = {}

    print("\n" + "=" * 72)
    print(f"📊 РЕЗУЛЬТАТЫ ПО ОТДЕЛЬНЫМ МОНЕТАМ ({eval_dates[0]} — {eval_dates[-1]})")
    print(f"Капитал на монету: ${per_coin_cap:.0f} | Издержки: 0.15% за сделку")
    print("=" * 72)

    for key, title in strategies:
        print(f"\n▶ {title}")
        port_curve = [0.0] * total_days
        total_trades = 0

        for sym in COINS:
            curve, trades = simulate_coin(aligned[sym], key, start_idx, per_coin_cap)
            ret = (curve[-1] / per_coin_cap - 1) * 100
            dd = calc_max_dd(curve)
            print(f"   {sym:<10} | Итог: ${curve[-1]:>8,.2f} ({ret:>+7.1f}%) | Просадка: -{dd:>4.1f}% | Сделок: {trades}")
            total_trades += trades
            for idx in range(total_days):
                port_curve[idx] += curve[idx]

        p_ret = (port_curve[-1] / START_CAPITAL - 1) * 100
        p_cagr = ((port_curve[-1] / START_CAPITAL) ** (365.0 / total_days) - 1) * 100
        p_dd = calc_max_dd(port_curve)
        print(f"   {'ПОРТФЕЛЬ':<10} | Итог: ${port_curve[-1]:>8,.2f} ({p_ret:>+7.1f}%) | Годовых: {p_cagr:>+5.1f}% | Просадка: -{p_dd:>4.1f}% | Сделок: {total_trades}")
        portfolio_curves[key] = port_curve

    # Разбивка портфеля по годам
    years = sorted(set(d[:4] for d in eval_dates))
    print("\n" + "=" * 72)
    print("📅 РАЗБИВКА ПОРТФЕЛЯ ($1,000) ПО ГОДАМ (доходность за каждый год)")
    print("=" * 72)
    header = f"{'Год':<6} | {'Buy&Hold':>10} | {'EMA200+3%':>10} | {'Дончиан':>10} | {'EMA+ATR':>10}"
    print(header)
    print("-" * len(header))

    prev_end_idx = None
    for y in years:
        y_indices = [idx for idx, d in enumerate(eval_dates) if d.startswith(y)]
        end_idx = y_indices[-1]
        row = f"{y:<6}"
        for key, _ in strategies:
            curve = portfolio_curves[key]
            start_val = START_CAPITAL if prev_end_idx is None else curve[prev_end_idx]
            end_val = curve[end_idx]
            y_ret = (end_val / start_val - 1) * 100
            row += f" | {y_ret:>+9.1f}%"
        print(row)
        prev_end_idx = end_idx
    print("=" * 72)


if __name__ == "__main__":
    run()