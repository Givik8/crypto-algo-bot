"""
Бэктест v3: Портфельный трендовый бот на 8 монетах (2021–2026).
- Единый капитал $1,000
- Фильтр режима рынка по BTC (альты покупаются только при BTC > EMA200)
- Отбор сильнейших монет по 60-дневному импульсу (макс. 4 в портфеле)
- Сравнение: Buy&Hold BTC vs Buy&Hold 8 монет vs Модель A (равные доли) vs Модель B (риск-паритет ATR)
- Издержки: 0.15% на сделку, строго без look-ahead bias.
"""
import ccxt
import time
from datetime import datetime, timezone

COINS = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT",
    "XRP/USDT", "ADA/USDT", "AVAX/USDT", "LINK/USDT",
]
COST_PER_SIDE = 0.0015  # 0.10% комиссия + 0.05% проскальзывание
START_CAPITAL = 1000.0
MAX_POSITIONS = 4


def fetch_daily_map(symbol: str, years_back: int = 6) -> dict:
    exchange = ccxt.binance({"enableRateLimit": True})
    since = int((time.time() - years_back * 365 * 24 * 60 * 60) * 1000)
    candles_by_date = {}
    print(f"⏳ Качаем {symbol}...")

    while True:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe="1d", since=since, limit=1000)
        except Exception as e:
            print(f"⚠️ Пауза на {symbol}: {e}")
            time.sleep(2)
            continue
        if not batch:
            break
        for c in batch:
            date_str = datetime.fromtimestamp(c[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            candles_by_date[date_str] = c
        last_ts = batch[-1][0]
        if last_ts + 1 <= since or len(batch) < 1000:
            break
        since = last_ts + 1
        time.sleep(0.2)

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


def prepare_indicators(aligned: dict) -> dict:
    ind = {}
    for sym, candles in aligned.items():
        closes = [c[4] for c in candles]
        ind[sym] = {
            "candles": candles,
            "closes": closes,
            "ema50": calc_ema(closes, 50),
            "ema200": calc_ema(closes, 200),
            "atr14": calc_atr(candles, 14),
        }
    return ind


def simulate_portfolio(ind: dict, start_idx: int, total_len: int, mode: str):
    """
    mode:
      'equal_weight' — равные доли (25% на позицию, макс 4 монеты)
      'risk_parity'  — размер позиции по волатильности ATR (риск 3% счёта на стоп, потолок 25%)
    """
    cash = START_CAPITAL
    positions = {}  # sym -> {'qty': float, 'entry_cost': float, 'peak': float}
    curve = []
    closed_pnls = []
    days_in_cash = 0

    btc_closes = ind["BTC/USDT"]["closes"]
    btc_ema200 = ind["BTC/USDT"]["ema200"]

    for i in range(start_idx, total_len):
        # 1. ПРОВЕРКА ВЫХОДОВ (по закрытию дня i-1, исполнение по открытию дня i)
        to_close = []
        for sym, pos in positions.items():
            prev_close = ind[sym]["closes"][i - 1]
            e200 = ind[sym]["ema200"][i - 1]
            a14 = ind[sym]["atr14"][i - 1]
            stop_price = pos["peak"] - 3.0 * a14

            if prev_close < stop_price or prev_close < e200:
                to_close.append(sym)

        for sym in to_close:
            open_p = ind[sym]["candles"][i][1]
            pos = positions.pop(sym)
            proceeds = (pos["qty"] * open_p) * (1 - COST_PER_SIDE)
            cash += proceeds
            closed_pnls.append(proceeds - pos["entry_cost"])

        # 2. ТЕКУЩАЯ ОЦЕНКА ПОРТФЕЛЯ НА ОТКРЫТИИ ДНЯ
        equity_open = cash + sum(
            pos["qty"] * ind[sym]["candles"][i][1] for sym, pos in positions.items()
        )

        # 3. ПОИСК НОВЫХ ВХОДОВ (если есть свободные слоты)
        free_slots = MAX_POSITIONS - len(positions)
        if free_slots > 0 and cash > 15.0:
            btc_bull = btc_closes[i - 1] > btc_ema200[i - 1]
            candidates = []

            for sym in COINS:
                if sym in positions:
                    continue
                if sym != "BTC/USDT" and not btc_bull:
                    continue

                prev_close = ind[sym]["closes"][i - 1]
                e50 = ind[sym]["ema50"][i - 1]
                e200 = ind[sym]["ema200"][i - 1]

                if prev_close > e50 and e50 > e200:
                    # Импульс за последние 60 дней для выбора сильнейших лидеров
                    roc_60 = (prev_close / ind[sym]["closes"][i - 61]) - 1.0
                    candidates.append((roc_60, sym))

            # Сортируем: сначала самые сильные монеты
            candidates.sort(reverse=True)

            for _, sym in candidates[:free_slots]:
                if cash < 15.0:
                    break
                open_p = ind[sym]["candles"][i][1]
                a14 = ind[sym]["atr14"][i - 1]

                if mode == "equal_weight":
                    target_alloc = equity_open / MAX_POSITIONS
                else:  # risk_parity
                    stop_dist_pct = (3.0 * a14) / open_p
                    if stop_dist_pct <= 0:
                        continue
                    risk_dollars = equity_open * 0.03  # 3% риска на сделку
                    target_alloc = min(risk_dollars / stop_dist_pct, equity_open * 0.25)

                spend = min(target_alloc, cash)
                if spend < 15.0:
                    continue

                qty = (spend * (1 - COST_PER_SIDE)) / open_p
                cash -= spend
                positions[sym] = {
                    "qty": qty,
                    "entry_cost": spend,
                    "peak": open_p,
                }

        # 4. ОБНОВЛЕНИЕ ПИКОВ И ОЦЕНКА ПОРТФЕЛЯ ПО ЗАКРЫТИЮ ДНЯ i
        if not positions:
            days_in_cash += 1

        equity_close = cash
        for sym, pos in positions.items():
            close_p = ind[sym]["closes"][i]
            if close_p > pos["peak"]:
                pos["peak"] = close_p
            equity_close += pos["qty"] * close_p

        curve.append(equity_close)

    # Статистика по закрытым сделкам
    wins = [p for p in closed_pnls if p > 0]
    losses = [abs(p) for p in closed_pnls if p <= 0]
    win_rate = (len(wins) / len(closed_pnls) * 100) if closed_pnls else 0.0
    profit_factor = (sum(wins) / sum(losses)) if losses and sum(losses) > 0 else 0.0
    cash_pct = days_in_cash / len(curve) * 100

    return {
        "curve": curve,
        "trades": len(closed_pnls),
        "win_rate": win_rate,
        "pf": profit_factor,
        "cash_pct": cash_pct,
    }


def run():
    raw_maps = {sym: fetch_daily_map(sym, years_back=6) for sym in COINS}
    common_dates = sorted(set.intersection(*(set(m.keys()) for m in raw_maps.values())))
    start_idx = 201

    if len(common_dates) <= start_idx + 50:
        print("❌ Недостаточно общих данных.")
        return

    aligned = {sym: [raw_maps[sym][d] for d in common_dates] for sym in COINS}
    ind = prepare_indicators(aligned)
    eval_dates = common_dates[start_idx:]
    total_days = len(eval_dates)

    # Эталон 1: Buy & Hold только BTC
    btc_qty = (START_CAPITAL * (1 - COST_PER_SIDE)) / aligned["BTC/USDT"][start_idx][1]
    bh_btc_curve = [btc_qty * aligned["BTC/USDT"][i][4] for i in range(start_idx, len(common_dates))]

    # Эталон 2: Buy & Hold равные доли всех 8 монет
    per_coin = START_CAPITAL / len(COINS)
    bh_8_qty = {sym: (per_coin * (1 - COST_PER_SIDE)) / aligned[sym][start_idx][1] for sym in COINS}
    bh_8_curve = [
        sum(bh_8_qty[sym] * aligned[sym][i][4] for sym in COINS)
        for i in range(start_idx, len(common_dates))
    ]

    # Наши две портфельные модели
    res_a = simulate_portfolio(ind, start_idx, len(common_dates), mode="equal_weight")
    res_b = simulate_portfolio(ind, start_idx, len(common_dates), mode="risk_parity")

    models = [
        ("Buy & Hold (BTC)", bh_btc_curve, None),
        ("Buy & Hold (8 монет)", bh_8_curve, None),
        ("Модель A (Равные доли)", res_a["curve"], res_a),
        ("Модель B (Риск-паритет)", res_b["curve"], res_b),
    ]

    print("\n" + "=" * 80)
    print(f"📊 ПОРТФЕЛЬНЫЙ БЭКТЕСТ v3 ({eval_dates[0]} — {eval_dates[-1]}, {total_days} дней)")
    print(f"Корзина: 8 топ-монет | Старт: $1,000 | Издержки: 0.15% | Фильтр BTC > EMA200")
    print("=" * 80)
    print(f"{'Стратегия':<24} | {'Итог':>9} | {'Годовых':>7} | {'Просадка':>8} | {'Кальмар':>7} | Детали")
    print("-" * 80)

    for name, curve, stats in models:
        final = curve[-1]
        cagr = ((final / START_CAPITAL) ** (365.0 / total_days) - 1) * 100
        dd = calc_max_dd(curve)
        calmar = cagr / dd if dd > 0 else 0.0
        if stats:
            details = f"Сд:{stats['trades']} WR:{stats['win_rate']:.0f}% PF:{stats['pf']:.2f} Кэш:{stats['cash_pct']:.0f}%"
        else:
            details = "Эталон"
        print(f"{name:<24} | ${final:>8,.2f} | {cagr:>+6.1f}% | -{dd:>6.1f}% | {calmar:>7.2f} | {details}")

    # Разбивка по годам
    years = sorted(set(d[:4] for d in eval_dates))
    print("\n" + "=" * 80)
    print("📅 РАЗБИВКА ПО ГОДАМ (доходность за каждый год)")
    print("=" * 80)
    header = f"{'Год':<6} | {'BH BTC':>10} | {'BH 8 монет':>10} | {'Модель A':>10} | {'Модель B':>10}"
    print(header)
    print("-" * len(header))

    prev_end_idx = None
    for y in years:
        y_indices = [idx for idx, d in enumerate(eval_dates) if d.startswith(y)]
        end_idx = y_indices[-1]
        row = f"{y:<6}"
        for _, curve, _ in models:
            start_val = START_CAPITAL if prev_end_idx is None else curve[prev_end_idx]
            end_val = curve[end_idx]
            y_ret = (end_val / start_val - 1) * 100
            row += f" | {y_ret:>+9.1f}%"
        print(row)
        prev_end_idx = end_idx
    print("=" * 80)


if __name__ == "__main__":
    run()