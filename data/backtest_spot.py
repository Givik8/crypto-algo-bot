"""
Честный бэктест 3 спотовых стратегий на 6-летней истории BTC/USDT (Binance):
1. Buy & Hold (эталон)
2. Трендовый бот (EMA 200)
3. Спотовая сетка с усреднением (10 уровней по -5%, тейк +5%)
"""
import ccxt
import time
from datetime import datetime

def fetch_daily_candles(symbol: str = "BTC/USDT", years_back: int = 6):
    exchange = ccxt.binance({"enableRateLimit": True})
    since = int((time.time() - years_back * 365 * 24 * 60 * 60) * 1000)
    all_candles = []
    print(f"⏳ Скачиваем дневные свечи {symbol} за {years_back} лет...")

    while True:
        batch = exchange.fetch_ohlcv(symbol, timeframe="1d", since=since, limit=1000)
        if not batch:
            break
        all_candles.extend(batch)
        since = batch[-1][0] + 1
        if len(batch) < 1000:
            break
        time.sleep(0.3)

    print(f"✅ Скачано {len(all_candles)} дневных свечей.")
    return all_candles

def calc_ema(closes, period=200):
    ema = [None] * len(closes)
    k = 2 / (period + 1)
    ema[period - 1] = sum(closes[:period]) / period
    for i in range(period, len(closes)):
        ema[i] = closes[i] * k + ema[i - 1] * (1 - k)
    return ema

def calc_max_drawdown(equity_curve):
    peak = equity_curve[0]
    max_dd = 0.0
    for val in equity_curve:
        if val > peak:
            peak = val
        dd = (peak - val) / peak * 100
        if dd > max_dd:
            max_dd = dd
    return max_dd

def run_comparison():
    candles = fetch_daily_candles("BTC/USDT", years_back=6)
    if len(candles) < 250:
        print("❌ Недостаточно данных для теста.")
        return

    closes = [c[4] for c in candles]
    ema200 = calc_ema(closes, 200)

    # Начинаем все 3 стратегии с 201-го дня, чтобы условия были абсолютно равными
    start_idx = 201
    start_capital = 1000.0
    fee = 0.001  # 0.1% комиссия спота

    start_date = datetime.fromtimestamp(candles[start_idx][0] / 1000).strftime("%Y-%m-%d")
    end_date = datetime.fromtimestamp(candles[-1][0] / 1000).strftime("%Y-%m-%d")
    total_days = len(candles) - start_idx

    # === 1. BUY & HOLD ===
    bh_btc = (start_capital * (1 - fee)) / candles[start_idx][1]
    bh_curve = [bh_btc * candles[i][4] for i in range(start_idx, len(candles))]
    bh_final = bh_curve[-1]
    bh_dd = calc_max_drawdown(bh_curve)

    # === 2. ТРЕНДОВЫЙ БОТ (EMA 200) ===
    tr_usdt = start_capital
    tr_btc = 0.0
    tr_trades = 0
    tr_curve = []

    for i in range(start_idx, len(candles)):
        open_p = candles[i][1]
        close_p = candles[i][4]
        prev_close = candles[i - 1][4]
        prev_ema = ema200[i - 1]

        # Сигнал по закрытию вчерашней свечи, вход по открытию сегодняшней (без заглядывания в будущее)
        if prev_close > prev_ema and tr_usdt > 0:
            tr_btc = (tr_usdt * (1 - fee)) / open_p
            tr_usdt = 0.0
            tr_trades += 1
        elif prev_close < prev_ema and tr_btc > 0:
            tr_usdt = (tr_btc * open_p) * (1 - fee)
            tr_btc = 0.0
            tr_trades += 1

        tr_curve.append(tr_usdt + tr_btc * close_p)

    tr_final = tr_curve[-1]
    tr_dd = calc_max_drawdown(tr_curve)

    # === 3. СПОТОВАЯ СЕТКА / УСРЕДНЕНИЕ (10 уровней по -5%, тейк +5%) ===
    gr_usdt = start_capital
    gr_btc = 0.0
    max_levels = 10
    step_drop = 0.05   # Докупаем каждые -5%
    tp_profit = 0.05   # Продаём всё при +5% от средней цены
    levels_used = 0
    last_buy_price = 0.0
    total_spent = 0.0
    gr_cycles = 0
    stuck_days = 0
    gr_curve = []

    for i in range(start_idx, len(candles)):
        open_p, high_p, low_p, close_p = candles[i][1], candles[i][2], candles[i][3], candles[i][4]

        # Первый вход, если нет позиции
        if levels_used == 0:
            order_size = gr_usdt / max_levels
            gr_btc += (order_size * (1 - fee)) / open_p
            gr_usdt -= order_size
            total_spent = order_size
            last_buy_price = open_p
            levels_used = 1

        # Проверяем, достигли ли тейк-профита внутри дня
        avg_price = total_spent / gr_btc
        if high_p >= avg_price * (1 + tp_profit):
            sell_price = avg_price * (1 + tp_profit)
            gr_usdt += (gr_btc * sell_price) * (1 - fee)
            gr_btc = 0.0
            total_spent = 0.0
            levels_used = 0
            gr_cycles += 1
        else:
            # Проверяем, нужно ли усредняться при падении
            while levels_used < max_levels and low_p <= last_buy_price * (1 - step_drop):
                buy_price = last_buy_price * (1 - step_drop)
                order_size = gr_usdt / (max_levels - levels_used)
                gr_btc += (order_size * (1 - fee)) / buy_price
                gr_usdt -= order_size
                total_spent += order_size
                last_buy_price = buy_price
                levels_used += 1

        if levels_used == max_levels:
            stuck_days += 1

        gr_curve.append(gr_usdt + gr_btc * close_p)

    gr_final = gr_curve[-1]
    gr_dd = calc_max_drawdown(gr_curve)

    print("\n" + "=" * 62)
    print(f"📊 СРАВНЕНИЕ СТРАТЕГИЙ НА BTC/USDT ({start_date} — {end_date}, {total_days} дней)")
    print(f"Стартовый капитал: ${start_capital:.0f} | Комиссия: 0.1%")
    print("=" * 62)
    print(f"1. BUY & HOLD (просто купил и держишь):")
    print(f"   Итог: ${bh_final:,.2f} ({(bh_final/start_capital - 1)*100:+.1f}%) | Макс. просадка: -{bh_dd:.1f}%")
    print("-" * 62)
    print(f"2. ТРЕНДОВЫЙ БОТ (EMA 200):")
    print(f"   Итог: ${tr_final:,.2f} ({(tr_final/start_capital - 1)*100:+.1f}%) | Макс. просадка: -{tr_dd:.1f}% | Сделок: {tr_trades}")
    print("-" * 62)
    print(f"3. СПОТОВАЯ СЕТКА (10 уровней -5% / тейк +5%):")
    print(f"   Итог: ${gr_final:,.2f} ({(gr_final/start_capital - 1)*100:+.1f}%) | Макс. просадка: -{gr_dd:.1f}%")
    print(f"   Закрытых циклов в плюс: {gr_cycles} | Дней в полной заморозке (10/10): {stuck_days}")
    print("=" * 62)

if __name__ == "__main__":
    run_comparison()