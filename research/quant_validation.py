"""
Квантовая валидация спотового бота (2018–2026, база 20 монет с объёмами):
1. Авто-ликвидность (Динамический Топ-5 / Топ-8 / Топ-10 / Топ-15 по 30-дневному объёму в $)
   — честный тест без «ошибки выжившего» (в базе и лидеры, и сдувшиеся альты).
2. Walk-Forward тест (слепой экзамен в будущее): каждый год бот сам подбирает параметры
   только на прошлых 3 годах и торгует следующий незнакомый год вслепую.
3. Тест случайных дат старта (~80 стартов с чистого кэша в разные месяцы 2018–2025):
   вероятность быть в плюсе через 1 год и через 2 года + самый худший сценарий входа.
"""
import json
import time
from datetime import datetime, timezone
from itertools import product
from pathlib import Path
import ccxt

# Широкая база из 20 монет: и победители, и старые отстающие альты
UNIVERSE_20 = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT",
    "ADA/USDT", "AVAX/USDT", "LINK/USDT", "DOGE/USDT", "TRX/USDT",
    "BCH/USDT", "UNI/USDT", "LTC/USDT", "ETC/USDT", "XLM/USDT",
    "VET/USDT", "ATOM/USDT", "ALGO/USDT", "DOT/USDT", "FIL/USDT",
]

START_CAPITAL = 1000.0
COST_PER_SIDE = 0.0015
CACHE_FILE = Path("data/candles_20coins_vol_cache.json")


def fetch_universe_with_volume() -> dict:
    if CACHE_FILE.exists():
        print("⚡ Загружаем 20 монет с объёмами из кэша...")
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if all(s in cached for s in UNIVERSE_20):
            return cached

    exchange = ccxt.binance({"enableRateLimit": True})
    since_start = int((time.time() - 10 * 365 * 24 * 60 * 60) * 1000)
    data = {}
    if CACHE_FILE.exists():
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

    for sym in UNIVERSE_20:
        if sym in data:
            continue
        print(f"⏳ Качаем {sym} (цены + объёмы)...")
        since = since_start
        candles_by_date = {}
        while True:
            try:
                batch = exchange.fetch_ohlcv(sym, timeframe="1d", since=since, limit=1000)
            except Exception as e:
                print(f"⚠️ Пауза на {sym}: {e}")
                time.sleep(2)
                break
            if not batch:
                break
            for c in batch:
                d_str = datetime.fromtimestamp(c[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
                # Храним: open, high, low, close, dollar_volume (close * base_vol)
                vol_usd = round(c[4] * c[5], 2)
                candles_by_date[d_str] = [c[1], c[2], c[3], c[4], vol_usd]
            last_ts = batch[-1][0]
            if last_ts + 1 <= since or len(batch) < 1000:
                break
            since = last_ts + 1
            time.sleep(0.18)
        if candles_by_date:
            dates_sorted = sorted(candles_by_date.keys())
            data[sym] = {
                "dates": dates_sorted,
                "candles": [candles_by_date[d] for d in dates_sorted],
            }

    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    print("💾 Кэш 20 монет с объёмами сохранён.")
    return data


def calc_ema(values: list, period: int) -> list:
    ema = [0.0] * len(values)
    k = 2.0 / (period + 1)
    ema[period - 1] = sum(values[:period]) / period
    for i in range(period, len(values)):
        ema[i] = values[i] * k + ema[i - 1] * (1.0 - k)
    return ema


def calc_atr(candles: list, period: int = 14) -> list:
    n = len(candles)
    tr = [0.0] * n
    for i in range(1, n):
        h, l, pc = candles[i][1], candles[i][2], candles[i - 1][3]
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
    atr = [0.0] * n
    atr[period] = sum(tr[1 : period + 1]) / period
    for i in range(period + 1, n):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


def calc_rolling_mean(values: list, window: int = 30) -> list:
    n = len(values)
    out = [0.0] * n
    running = 0.0
    for i in range(n):
        running += values[i]
        if i >= window:
            running -= values[i - window]
        if i >= window - 1:
            out[i] = running / window
    return out


def calc_max_dd(curve: list) -> float:
    if not curve:
        return 0.0
    peak = curve[0]
    max_dd = 0.0
    for val in curve:
        if val > peak:
            peak = val
        dd = (peak - val) / peak * 100.0
        if dd > max_dd:
            max_dd = dd
    return max_dd


def prepare_store(raw_data: dict) -> dict:
    store = {}
    for sym, obj in raw_data.items():
        candles = obj["candles"]
        if len(candles) < 210:
            continue
        dates = obj["dates"]
        closes = [c[3] for c in candles]
        vols = [c[4] for c in candles]
        store[sym] = {
            "dates": dates,
            "date_to_idx": {d: i for i, d in enumerate(dates)},
            "opens": [c[0] for c in candles],
            "closes": closes,
            "ema50": calc_ema(closes, 50),
            "ema200": calc_ema(closes, 200),
            "atr14": calc_atr(candles, 14),
            "vol30": calc_rolling_mean(vols, 30),
        }
    return store


def precompute_daily_rankings(store: dict, master_dates: list) -> list:
    """На каждый день заранее вычисляем рейтинг монет по 30-дневному долларовому объёму."""
    rankings = []
    symbols = list(store.keys())
    for d in master_dates:
        scored = []
        for sym in symbols:
            s = store[sym]
            li = s["date_to_idx"].get(d)
            if li is not None and li >= 200:
                v = s["vol30"][li]
                if v > 0:
                    scored.append((v, sym))
        scored.sort(reverse=True)
        rankings.append([sym for _, sym in scored])
    return rankings


def simulate_range(
    store: dict,
    rankings: list,
    master_dates: list,
    start_idx: int,
    end_idx: int,
    atr_mult: float,
    risk_pct: float,
    max_pos: int,
    top_n: int = 10,
    roc_days: int = 30,
):
    """
    Симуляция с автоматическим отбором Топ-N монет по 30-дневной ликвидности.
    Если открытая монета выпадает из Топ-N, бот не паникует — додерживает до стопа/EMA200,
    но новые входы делает строго в пределах актуального Топ-N.
    """
    btc = store["BTC/USDT"]
    max_pos_cap = 1.0 / max_pos
    cash = START_CAPITAL
    positions = {}  # sym -> [qty, entry_cost, peak, last_price]
    curve = []
    wins_sum, losses_sum, trades = 0.0, 0.0, 0

    for m_i in range(start_idx, end_idx):
        d = master_dates[m_i]
        prev_d = master_dates[m_i - 1]

        # 1. Выходы
        to_close = []
        for sym, pos in positions.items():
            s = store[sym]
            li = s["date_to_idx"].get(d)
            prev_li = s["date_to_idx"].get(prev_d)
            if li is None or prev_li is None:
                continue
            pc = s["closes"][prev_li]
            stop_p = pos[2] - atr_mult * s["atr14"][prev_li]
            if pc < stop_p or pc < s["ema200"][prev_li]:
                to_close.append((sym, s["opens"][li]))

        for sym, open_p in to_close:
            pos = positions.pop(sym)
            proceeds = (pos[0] * open_p) * (1.0 - COST_PER_SIDE)
            cash += proceeds
            pnl = proceeds - pos[1]
            trades += 1
            if pnl > 0:
                wins_sum += pnl
            else:
                losses_sum += -pnl

        # 2. Входы (только из актуального Топ-N по 30-дневному объёму на вчерашний день)
        free_slots = max_pos - len(positions)
        if free_slots > 0 and cash > 15.0:
            equity_open = cash
            for sym, pos in positions.items():
                s = store[sym]
                li = s["date_to_idx"].get(d)
                p_now = s["opens"][li] if li is not None else pos[3]
                equity_open += pos[0] * p_now

            btc_prev_li = btc["date_to_idx"].get(prev_d)
            btc_bull = (
                btc_prev_li is not None
                and btc_prev_li >= 200
                and btc["closes"][btc_prev_li] > btc["ema200"][btc_prev_li]
            )

            active_top = rankings[m_i - 1][:top_n]
            candidates = []
            for sym in active_top:
                if sym in positions:
                    continue
                if sym != "BTC/USDT" and not btc_bull:
                    continue
                s = store[sym]
                li = s["date_to_idx"].get(d)
                prev_li = s["date_to_idx"].get(prev_d)
                if li is None or prev_li is None or prev_li < 200:
                    continue
                pc = s["closes"][prev_li]
                e50 = s["ema50"][prev_li]
                e200 = s["ema200"][prev_li]
                if pc > e50 and e50 > e200:
                    roc = (pc / s["closes"][prev_li - roc_days]) - 1.0
                    candidates.append((roc, sym, li, prev_li))

            candidates.sort(reverse=True)
            for _, sym, li, prev_li in candidates[:free_slots]:
                if cash < 15.0:
                    break
                s = store[sym]
                op = s["opens"][li]
                stop_dist_pct = (atr_mult * s["atr14"][prev_li]) / op
                if stop_dist_pct <= 0:
                    continue
                target_alloc = min((equity_open * risk_pct) / stop_dist_pct, equity_open * max_pos_cap)
                spend = min(target_alloc, cash)
                if spend < 15.0:
                    continue
                qty = (spend * (1.0 - COST_PER_SIDE)) / op
                cash -= spend
                positions[sym] = [qty, spend, op, op]

        # 3. Оценка дня
        eq = cash
        for sym, pos in positions.items():
            s = store[sym]
            li = s["date_to_idx"].get(d)
            cl = s["closes"][li] if li is not None else pos[3]
            pos[3] = cl
            if cl > pos[2]:
                pos[2] = cl
            eq += pos[0] * cl
        curve.append(eq)

    days = len(curve)
    final = curve[-1]
    cagr = ((final / START_CAPITAL) ** (365.0 / days) - 1.0) * 100.0 if days > 0 else 0.0
    dd = calc_max_dd(curve)
    calmar = cagr / dd if dd > 0 else 0.0
    pf = wins_sum / losses_sum if losses_sum > 0 else 0.0
    return {"curve": curve, "final": final, "cagr": cagr, "dd": dd, "calmar": calmar, "pf": pf, "trades": trades}


def run_walk_forward(store: dict, rankings: list, master_dates: list, top_n: int = 10):
    """
    Непрерывный слепой Walk-Forward тест (2021–2026):
    В начале каждого года оптимизатор смотрит ТОЛЬКО на 3 предыдущих года,
    выбирает лучшую настройку по Кальмару и передаёт её в текущий незнакомый год.
    """
    btc = store["BTC/USDT"]
    param_grid = list(product([4.0, 4.5, 5.0, 5.5], [0.02, 0.025, 0.03], [4, 5]))
    test_years = ["2021", "2022", "2023", "2024", "2025", "2026"]

    # Сначала для каждого года вслепую подбираем параметры только по прошлым 3 годам
    yearly_params = {}
    for y in test_years:
        y_start = next(i for i, d in enumerate(master_dates) if d >= f"{y}-01-01")
        train_start = max(201, y_start - 3 * 365)
        best_score = -999.0
        best_p = (4.5, 0.03, 4)
        for atr_m, risk_p, slots in param_grid:
            res = simulate_range(store, rankings, master_dates, train_start, y_start, atr_m, risk_p, slots, top_n=top_n)
            score = res["calmar"] if res["trades"] >= 15 else -99.0
            if score > best_score:
                best_score = score
                best_p = (atr_m, risk_p, slots)
        yearly_params[y] = best_p

    # Теперь прогоняем единый портфель 2021–2026 с ежегодным переключением на слепые параметры
    wf_start = next(i for i, d in enumerate(master_dates) if d >= "2021-01-01")
    cash = START_CAPITAL
    positions = {}
    curve = []
    wf_dates = master_dates[wf_start:]
    yearly_returns = {}
    year_start_eq = START_CAPITAL
    cur_year = "2021"

    for m_i in range(wf_start, len(master_dates)):
        d = master_dates[m_i]
        prev_d = master_dates[m_i - 1]
        y = d[:4]

        if y != cur_year:
            yearly_returns[cur_year] = (curve[-1] / year_start_eq - 1.0) * 100.0
            year_start_eq = curve[-1]
            cur_year = y

        atr_mult, risk_pct, max_pos = yearly_params[y]
        max_pos_cap = 1.0 / max_pos

        # Выходы
        to_close = []
        for sym, pos in positions.items():
            s = store[sym]
            li = s["date_to_idx"].get(d)
            prev_li = s["date_to_idx"].get(prev_d)
            if li is None or prev_li is None:
                continue
            pc = s["closes"][prev_li]
            stop_p = pos[2] - atr_mult * s["atr14"][prev_li]
            if pc < stop_p or pc < s["ema200"][prev_li]:
                to_close.append((sym, s["opens"][li]))
        for sym, open_p in to_close:
            pos = positions.pop(sym)
            cash += (pos[0] * open_p) * (1.0 - COST_PER_SIDE)

        # Входы
        free_slots = max_pos - len(positions)
        if free_slots > 0 and cash > 15.0:
            equity_open = cash + sum(
                pos[0] * (store[sym]["opens"][store[sym]["date_to_idx"][d]] if d in store[sym]["date_to_idx"] else pos[3])
                for sym, pos in positions.items()
            )
            btc_prev_li = btc["date_to_idx"].get(prev_d)
            btc_bull = btc_prev_li is not None and btc_prev_li >= 200 and btc["closes"][btc_prev_li] > btc["ema200"][btc_prev_li]
            active_top = rankings[m_i - 1][:top_n]
            candidates = []
            for sym in active_top:
                if sym in positions or (sym != "BTC/USDT" and not btc_bull):
                    continue
                s = store[sym]
                li = s["date_to_idx"].get(d)
                prev_li = s["date_to_idx"].get(prev_d)
                if li is None or prev_li is None or prev_li < 200:
                    continue
                pc = s["closes"][prev_li]
                if pc > s["ema50"][prev_li] and s["ema50"][prev_li] > s["ema200"][prev_li]:
                    roc = (pc / s["closes"][prev_li - 30]) - 1.0
                    candidates.append((roc, sym, li, prev_li))
            candidates.sort(reverse=True)
            for _, sym, li, prev_li in candidates[:free_slots]:
                if cash < 15.0:
                    break
                s = store[sym]
                op = s["opens"][li]
                stop_dist = (atr_mult * s["atr14"][prev_li]) / op
                if stop_dist <= 0:
                    continue
                spend = min((equity_open * risk_pct) / stop_dist, equity_open * max_pos_cap, cash)
                if spend < 15.0:
                    continue
                positions[sym] = [(spend * (1.0 - COST_PER_SIDE)) / op, spend, op, op]
                cash -= spend

        eq = cash
        for sym, pos in positions.items():
            s = store[sym]
            li = s["date_to_idx"].get(d)
            cl = s["closes"][li] if li is not None else pos[3]
            pos[3] = cl
            if cl > pos[2]:
                pos[2] = cl
            eq += pos[0] * cl
        curve.append(eq)

    yearly_returns[cur_year] = (curve[-1] / year_start_eq - 1.0) * 100.0
    cagr = ((curve[-1] / START_CAPITAL) ** (365.0 / len(curve)) - 1.0) * 100.0
    dd = calc_max_dd(curve)
    return {
        "final": curve[-1],
        "cagr": cagr,
        "dd": dd,
        "calmar": cagr / dd if dd > 0 else 0.0,
        "yearly_params": yearly_params,
        "yearly_returns": yearly_returns,
        "dates": wf_dates,
    }


def run_start_date_stress(store: dict, rankings: list, master_dates: list, atr_m: float, risk_p: float, slots: int, top_n: int):
    """Запускаем бота с нуля ($1,000 кэша) в 1-е число каждого месяца и проверяем итог через 1 и 2 года."""
    month_starts = []
    seen_ym = set()
    for i in range(201, len(master_dates)):
        ym = master_dates[i][:7]
        if ym not in seen_ym:
            seen_ym.add(ym)
            month_starts.append(i)

    res_1y, res_2y = [], []
    for si in month_starts:
        if si + 365 <= len(master_dates):
            r1 = simulate_range(store, rankings, master_dates, si, si + 365, atr_m, risk_p, slots, top_n=top_n)
            res_1y.append((master_dates[si], (r1["final"] / START_CAPITAL - 1.0) * 100.0, r1["dd"]))
        if si + 730 <= len(master_dates):
            r2 = simulate_range(store, rankings, master_dates, si, si + 730, atr_m, risk_p, slots, top_n=top_n)
            res_2y.append((master_dates[si], (r2["final"] / START_CAPITAL - 1.0) * 100.0, r2["dd"]))

    return res_1y, res_2y


def main():
    t0 = time.time()
    raw = fetch_universe_with_volume()
    store = prepare_store(raw)
    master_dates = store["BTC/USDT"]["dates"]
    start_idx = 201
    end_idx = len(master_dates)
    eval_dates = master_dates[start_idx:]
    rankings = precompute_daily_rankings(store, master_dates)

    # Buy & Hold BTC
    btc = store["BTC/USDT"]
    btc_qty = (START_CAPITAL * (1 - COST_PER_SIDE)) / btc["opens"][start_idx]
    bh_curve = [btc_qty * btc["closes"][i] for i in range(start_idx, end_idx)]
    bh_cagr = ((bh_curve[-1] / START_CAPITAL) ** (365.0 / len(eval_dates)) - 1.0) * 100.0
    bh_dd = calc_max_dd(bh_curve)

    # === 1. АВТО-ЛИКВИДНОСТЬ (ДИНАМИЧЕСКИЙ ТОП-N ИЗ 20 МОНЕТ) ===
    print("\n" + "=" * 90)
    print(f"💧 1. ТЕСТ АВТО-ЛИКВИДНОСТИ (20 монет с объёмами, {eval_dates[0]} — {eval_dates[-1]})")
    print("   Бот сам каждый день отбирает Топ-N самых ликвидных монет по 30-дневному объёму в $")
    print("=" * 90)
    print(f"{'Конфигурация':<34} | {'Итог':>9} | {'Годовых':>7} | {'Просадка':>8} | {'Кальм':>5} | {'PF':>5} | {'Сд':>4}")
    print("-" * 90)
    print(f"{'Buy & Hold BTC (эталон)':<34} | ${bh_curve[-1]:>8,.0f} | {bh_cagr:>+6.1f}% | -{bh_dd:>6.1f}% | {bh_cagr/bh_dd:>5.2f} | {'—':>5} | {'1':>4}")

    for top_n in [5, 8, 10, 15]:
        for label, atr_m, risk_p, slots in [
            ("V3 (4.5x/3.0%/4сл)", 4.5, 0.03, 4),
            ("V1 (5.0x/2.5%/5сл)", 5.0, 0.025, 5),
        ]:
            r = simulate_range(store, rankings, master_dates, start_idx, end_idx, atr_m, risk_p, slots, top_n=top_n)
            name = f"Авто Топ-{top_n:<2} | {label}"
            print(
                f"{name:<34} | ${r['final']:>8,.0f} | {r['cagr']:>+6.1f}% | "
                f"-{r['dd']:>6.1f}% | {r['calmar']:>5.2f} | {r['pf']:>5.2f} | {r['trades']:>4}"
            )

    # Покажем, какие именно монеты попали в Авто Топ-10 прямо сегодня
    print(f"\n📌 Актуальный Авто Топ-10 по объёму на {master_dates[-1]}:")
    print("   " + ", ".join(s.split("/")[0] for s in rankings[-1][:10]))

    # === 2. WALK-FORWARD (НАСТОЯЩИЙ СЛЕПОЙ ЭКЗАМЕН 2021–2026) ===
    print("\n" + "=" * 90)
    print("🔮 2. WALK-FORWARD (СЛЕПОЙ ТЕСТ В БУДУЩЕЕ 2021–2026 на Авто Топ-10)")
    print("   Каждый год бот вслепую берёт настройки, победившие на прошлых 3 годах")
    print("=" * 90)
    wf = run_walk_forward(store, rankings, master_dates, top_n=10)
    wf_start = next(i for i, d in enumerate(master_dates) if d >= "2021-01-01")
    fixed_v3 = simulate_range(store, rankings, master_dates, wf_start, end_idx, 4.5, 0.03, 4, top_n=10)
    bh_wf_qty = (START_CAPITAL * (1 - COST_PER_SIDE)) / btc["opens"][wf_start]
    bh_wf_curve = [bh_wf_qty * btc["closes"][i] for i in range(wf_start, end_idx)]
    bh_wf_cagr = ((bh_wf_curve[-1] / START_CAPITAL) ** (365.0 / len(bh_wf_curve)) - 1.0) * 100.0
    bh_wf_dd = calc_max_dd(bh_wf_curve)

    print(f"   {'Buy & Hold BTC (2021–2026)':<30} | Итог: ${bh_wf_curve[-1]:>7,.0f} | Годовых: {bh_wf_cagr:>+5.1f}% | Просадка: -{bh_wf_dd:.1f}%")
    print(f"   {'Слепой Walk-Forward (Авто-10)':<30} | Итог: ${wf['final']:>7,.0f} | Годовых: {wf['cagr']:>+5.1f}% | Просадка: -{wf['dd']:.1f}% | Кальмар: {wf['calmar']:.2f}")
    print(f"   {'Фиксированный V3 (Авто-10)':<30} | Итог: ${fixed_v3['final']:>7,.0f} | Годовых: {fixed_v3['cagr']:>+5.1f}% | Просадка: -{fixed_v3['dd']:.1f}% | Кальмар: {fixed_v3['calmar']:.2f}")
    print("\n   Выбор оптимизатора и слепой результат по каждому году:")
    for y, (am, rp, sl) in wf["yearly_params"].items():
        print(f"   • {y}: вслепую выбрано {am:.1f}x / {rp*100:.1f}% / {sl}сл  -->  итог года: {wf['yearly_returns'][y]:>+6.1f}%")

    # === 3. ТЕСТ СЛУЧАЙНЫХ ДАТ СТАРТА (ЧТО ЕСЛИ ЗАЙТИ В ХУДШИЙ МОМЕНТ?) ===
    print("\n" + "=" * 90)
    print("🎲 3. СТАРТ В РАЗНЫЕ МЕСЯЦЫ 2018–2025 С НУЛЯ (Авто Топ-10 + V3 4.5x/3%/4сл)")
    print("=" * 90)
    res_1y, res_2y = run_start_date_stress(store, rankings, master_dates, 4.5, 0.03, 4, top_n=10)
    for label, arr in [("Горизонт 1 год (365 дней)", res_1y), ("Горизонт 2 года (730 дней)", res_2y)]:
        rets = sorted(x[1] for x in arr)
        win_pct = sum(1 for r in rets if r > 0) / len(rets) * 100.0
        med = rets[len(rets) // 2]
        worst = min(arr, key=lambda x: x[1])
        best = max(arr, key=lambda x: x[1])
        avg_dd = sum(x[2] for x in arr) / len(arr)
        print(f"   ▶ {label} ({len(arr)} точек старта):")
        print(f"     • В плюсе: {win_pct:.1f}% запусков | Медиана дохода: {med:+.1f}% | Ср. просадка: -{avg_dd:.1f}%")
        print(f"     • Худший старт: {worst[0]} ({worst[1]:+.1f}%) | Лучший старт: {best[0]} ({best[1]:+.1f}%)")

    print("=" * 90)
    print(f"✅ Полная квантовая проверка завершена за {time.time() - t0:.1f} сек.")


if __name__ == "__main__":
    main()