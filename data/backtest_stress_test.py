"""
Стресс-тест и вскрытие просадок Модели B (Риск-паритет на 8 монетах).
Проверяет:
1. Топ-3 крупнейших просадок с точными датами (пик -> дно -> выход).
2. Устойчивость при изменении риска (1.5% / 2% / 3%) и стопа (2.5 / 3.0 / 3.5 ATR).
3. Устойчивость при изменении периодов EMA (проверка на переобучение).
4. Результаты отдельно за 1-ю (2021–2023) и 2-ю (2024–2026) половины истории.
"""
import ccxt
import time
from datetime import datetime, timezone

COINS = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT",
    "XRP/USDT", "ADA/USDT", "AVAX/USDT", "LINK/USDT",
]
COST_PER_SIDE = 0.0015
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
        except Exception:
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


def find_top_drawdowns(curve: list, dates: list, top_n: int = 3):
    episodes = []
    peak_val = curve[0]
    peak_idx = 0
    in_dd = False
    trough_val = curve[0]
    trough_idx = 0

    for i, val in enumerate(curve):
        if val >= peak_val:
            if in_dd:
                dd_pct = (peak_val - trough_val) / peak_val * 100
                episodes.append((dd_pct, dates[peak_idx], dates[trough_idx], dates[i], i - peak_idx))
                in_dd = False
            peak_val = val
            peak_idx = i
            trough_val = val
            trough_idx = i
        else:
            in_dd = True
            if val < trough_val:
                trough_val = val
                trough_idx = i

    if in_dd:
        dd_pct = (peak_val - trough_val) / peak_val * 100
        episodes.append((dd_pct, dates[peak_idx], dates[trough_idx], "не вышел", len(curve) - 1 - peak_idx))

    episodes.sort(key=lambda x: x[0], reverse=True)
    return episodes[:top_n]


def run_model_b(
    aligned: dict,
    start_idx: int,
    total_len: int,
    risk_pct: float = 0.03,
    atr_mult: float = 3.0,
    ema_fast_p: int = 50,
    ema_slow_p: int = 200,
    max_pos_cap: float = 0.25,
):
    ind = {}
    for sym, candles in aligned.items():
        closes = [c[4] for c in candles]
        ind[sym] = {
            "candles": candles,
            "closes": closes,
            "ema_fast": calc_ema(closes, ema_fast_p),
            "ema_slow": calc_ema(closes, ema_slow_p),
            "atr14": calc_atr(candles, 14),
        }

    cash = START_CAPITAL
    positions = {}
    curve = []
    closed_pnls = []

    btc_closes = ind["BTC/USDT"]["closes"]
    btc_slow = ind["BTC/USDT"]["ema_slow"]

    for i in range(start_idx, total_len):
        to_close = []
        for sym, pos in positions.items():
            prev_close = ind[sym]["closes"][i - 1]
            e_slow = ind[sym]["ema_slow"][i - 1]
            a14 = ind[sym]["atr14"][i - 1]
            stop_price = pos["peak"] - atr_mult * a14

            if prev_close < stop_price or prev_close < e_slow:
                to_close.append(sym)

        for sym in to_close:
            open_p = ind[sym]["candles"][i][1]
            pos = positions.pop(sym)
            proceeds = (pos["qty"] * open_p) * (1 - COST_PER_SIDE)
            cash += proceeds
            closed_pnls.append(proceeds - pos["entry_cost"])

        equity_open = cash + sum(
            pos["qty"] * ind[sym]["candles"][i][1] for sym, pos in positions.items()
        )

        free_slots = MAX_POSITIONS - len(positions)
        if free_slots > 0 and cash > 15.0:
            btc_bull = btc_closes[i - 1] > btc_slow[i - 1]
            candidates = []

            for sym in COINS:
                if sym in positions:
                    continue
                if sym != "BTC/USDT" and not btc_bull:
                    continue

                prev_close = ind[sym]["closes"][i - 1]
                e_fast = ind[sym]["ema_fast"][i - 1]
                e_slow = ind[sym]["ema_slow"][i - 1]

                if prev_close > e_fast and e_fast > e_slow:
                    roc_60 = (prev_close / ind[sym]["closes"][i - 61]) - 1.0
                    candidates.append((roc_60, sym))

            candidates.sort(reverse=True)

            for _, sym in candidates[:free_slots]:
                if cash < 15.0:
                    break
                open_p = ind[sym]["candles"][i][1]
                a14 = ind[sym]["atr14"][i - 1]
                stop_dist_pct = (atr_mult * a14) / open_p
                if stop_dist_pct <= 0:
                    continue

                risk_dollars = equity_open * risk_pct
                target_alloc = min(risk_dollars / stop_dist_pct, equity_open * max_pos_cap)
                spend = min(target_alloc, cash)
                if spend < 15.0:
                    continue

                qty = (spend * (1 - COST_PER_SIDE)) / open_p
                cash -= spend
                positions[sym] = {"qty": qty, "entry_cost": spend, "peak": open_p}

        equity_close = cash
        for sym, pos in positions.items():
            close_p = ind[sym]["closes"][i]
            if close_p > pos["peak"]:
                pos["peak"] = close_p
            equity_close += pos["qty"] * close_p
        curve.append(equity_close)

    wins = [p for p in closed_pnls if p > 0]
    losses = [abs(p) for p in closed_pnls if p <= 0]
    pf = (sum(wins) / sum(losses)) if losses and sum(losses) > 0 else 0.0
    total_days = len(curve)
    cagr = ((curve[-1] / START_CAPITAL) ** (365.0 / total_days) - 1) * 100
    dd = calc_max_dd(curve)
    calmar = cagr / dd if dd > 0 else 0.0

    return {
        "curve": curve,
        "final": curve[-1],
        "cagr": cagr,
        "dd": dd,
        "calmar": calmar,
        "pf": pf,
        "trades": len(closed_pnls),
    }


def run():
    raw_maps = {sym: fetch_daily_map(sym, years_back=6) for sym in COINS}
    common_dates = sorted(set.intersection(*(set(m.keys()) for m in raw_maps.values())))
    start_idx = 201
    aligned = {sym: [raw_maps[sym][d] for d in common_dates] for sym in COINS}
    eval_dates = common_dates[start_idx:]

    # 1. Вскрытие просадок базовой Модели B (3% риск, 3x ATR, EMA 50/200)
    base = run_model_b(aligned, start_idx, len(common_dates), risk_pct=0.03, atr_mult=3.0)
    top_dds = find_top_drawdowns(base["curve"], eval_dates, top_n=3)

    print("\n" + "=" * 78)
    print("🔍 1. ВСКРЫТИЕ ТОП-3 ПРОСАДОК БАЗОВОЙ МОДЕЛИ B (Риск 3%, Стоп 3x ATR)")
    print("=" * 78)
    for idx, (dd, p_dt, t_dt, r_dt, dur) in enumerate(top_dds, 1):
        print(f"   #{idx}: -{dd:>5.1f}% | Пик: {p_dt} -> Дно: {t_dt} -> Выход: {r_dt} ({dur} дн.)")

    # 2. Стресс-тест: Риск на сделку x Множитель ATR
    print("\n" + "=" * 78)
    print("🧪 2. СЕТКА УСТОЙЧИВОСТИ: РИСК x СТОП (EMA 50/200)")
    print("=" * 78)
    print(f"{'Риск':<6} | {'Стоп ATR':<8} | {'Итог':>9} | {'Годовых':>8} | {'Просадка':>9} | {'Кальмар':>7} | {'PF':>5}")
    print("-" * 78)
    for risk in [0.015, 0.02, 0.03]:
        for mult in [2.5, 3.0, 3.5]:
            r = run_model_b(aligned, start_idx, len(common_dates), risk_pct=risk, atr_mult=mult)
            print(
                f"{risk*100:>4.1f}%  | {mult:>5.1f}x   | ${r['final']:>8,.2f} | {r['cagr']:>+7.1f}% | "
                f"-{r['dd']:>7.1f}% | {r['calmar']:>7.2f} | {r['pf']:>5.2f}"
            )

    # 3. Стресс-тест: Периоды EMA (проверка, что 50/200 не случайное везение)
    print("\n" + "=" * 78)
    print("🧪 3. ПРОВЕРКА НА ПЕРЕОБУЧЕНИЕ: РАЗНЫЕ ПЕРИОДЫ EMA (Риск 2%, Стоп 3x ATR)")
    print("=" * 78)
    print(f"{'EMA Fast/Slow':<14} | {'Итог':>9} | {'Годовых':>8} | {'Просадка':>9} | {'Кальмар':>7} | {'PF':>5}")
    print("-" * 78)
    for fast_p, slow_p in [(30, 150), (40, 180), (50, 200), (60, 200), (70, 200)]:
        r = run_model_b(
            aligned, start_idx, len(common_dates),
            risk_pct=0.02, atr_mult=3.0, ema_fast_p=fast_p, ema_slow_p=slow_p
        )
        print(
            f"{f'{fast_p}/{slow_p}':<14} | ${r['final']:>8,.2f} | {r['cagr']:>+7.1f}% | "
            f"-{r['dd']:>7.1f}% | {r['calmar']:>7.2f} | {r['pf']:>5.2f}"
        )

    # 4. Проверка по половинам истории (2021-2023 vs 2024-2026) для Риск 2%, Стоп 3x ATR
    r2 = run_model_b(aligned, start_idx, len(common_dates), risk_pct=0.02, atr_mult=3.0)
    split_idx = next(i for i, d in enumerate(eval_dates) if d >= "2024-01-01")
    c1 = r2["curve"][:split_idx]
    c2 = r2["curve"][split_idx:]
    cagr1 = ((c1[-1] / c1[0]) ** (365.0 / len(c1)) - 1) * 100
    cagr2 = ((c2[-1] / c2[0]) ** (365.0 / len(c2)) - 1) * 100
    dd1 = calc_max_dd(c1)
    dd2 = calc_max_dd(c2)

    print("\n" + "=" * 78)
    print("⚖️ 4. ПРОВЕРКА ПО ПОЛОВИНАМ ИСТОРИИ (Модель B: Риск 2%, Стоп 3x ATR)")
    print("=" * 78)
    print(f"   1-я половина ({eval_dates[0]} — {eval_dates[split_idx-1]}): Годовых {cagr1:>+6.1f}% | Просадка -{dd1:.1f}%")
    print(f"   2-я половина ({eval_dates[split_idx]} — {eval_dates[-1]}): Годовых {cagr2:>+6.1f}% | Просадка -{dd2:.1f}%")
    print("=" * 78)


if __name__ == "__main__":
    run()