"""
Честный бэктест правил SMC-сканера на 1 годе истории 1H/4H/1D (Топ-5 EU USDC).
- Строго без look-ahead bias (свинги подтверждаются через 3 свечи, 4H/1D видны только после закрытия).
- Консервативное исполнение: лимитный вход по краю свежего 1H FVG, при спорной свече засчитывается SL.
- Издержки: 0.12% на круг (комиссия + проскальзывание), вычитаются напрямую из R.
- Сравнение: Режим A (стандарт) vs Режим B (строгий A+), RR 1:2 vs 1:3 + частота касаний 4H POI.
"""
import json
import time
from pathlib import Path
import requests

PAIRS = ["BTC/USDC", "ETH/USDC", "SOL/USDC", "BNB/USDC", "XRP/USDC"]
CACHE_FILE = Path("data/smc_1h_cache.json")
ENDPOINTS = [
    "https://data-api.binance.vision/api/v3/klines",
    "https://api.binance.com/api/v3/klines",
]

DAYS_TOTAL = 425        # 60 дней на разогрев 1D/4H структуры + ~365 дней чистого теста
WARMUP_DAYS = 60
ROUND_TRIP_COST = 0.0012  # 0.12% суммарно (комиссии + проскальзывание)
MIN_SL_PCT = 0.004        # Мин. стоп 0.4%
MAX_SL_PCT = 0.035        # Макс. стоп 3.5%
ORDER_TTL_HOURS = 24      # Лимитка ждёт заполнения макс. 24 часа


def fetch_1h_history(symbol: str, days: int = DAYS_TOTAL) -> list:
    clean = symbol.replace("/", "").upper()
    now_ms = int(time.time() * 1000)
    since = now_ms - days * 24 * 3600 * 1000
    all_c = []

    while since < now_ms - 3600 * 1000:
        batch = None
        for url in ENDPOINTS:
            try:
                r = requests.get(
                    url,
                    params={"symbol": clean, "interval": "1h", "startTime": since, "limit": 1000},
                    timeout=15,
                )
                if r.status_code == 200:
                    batch = r.json()
                    break
            except Exception:
                time.sleep(0.5)
        if not batch:
            break
        for c in batch:
            if int(c[6]) <= now_ms:  # только закрытые свечи
                all_c.append([
                    int(c[0]), float(c[1]), float(c[2]), float(c[3]), float(c[4]), int(c[6])
                ])
        last_open = int(batch[-1][0])
        if last_open + 3600 * 1000 <= since or len(batch) < 1000:
            break
        since = last_open + 3600 * 1000
        time.sleep(0.12)

    # Убираем возможные дубликаты
    by_t = {c[0]: c for c in all_c}
    return [by_t[t] for t in sorted(by_t.keys())]


def load_or_fetch_all() -> dict:
    if CACHE_FILE.exists():
        print("⚡ Загружаем 1H историю Топ-5 из локального кэша...")
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if all(p in cached for p in PAIRS):
            return cached

    data = {}
    for sym in PAIRS:
        print(f"⏳ Качаем {sym} (1H за {DAYS_TOTAL} дн.)...")
        data[sym] = fetch_1h_history(sym, DAYS_TOTAL)

    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    print("💾 Кэш сохранён в data/smc_1h_cache.json.")
    return data


def resample_from_1h(candles_1h: list, tf_hours: int) -> list:
    """Собирает 4H или 1D свечи из 1H. Хранит официальный момент закрытия бакета."""
    tf_ms = tf_hours * 3600 * 1000
    buckets = {}
    for c in candles_1h:
        b = c[0] // tf_ms
        if b not in buckets:
            buckets[b] = [b * tf_ms, c[1], c[2], c[3], c[4], (b + 1) * tf_ms - 1]
        else:
            agg = buckets[b]
            if c[2] > agg[2]:
                agg[2] = c[2]
            if c[3] < agg[3]:
                agg[3] = c[3]
            agg[4] = c[4]
    return [buckets[b] for b in sorted(buckets.keys())]


def calc_atr_series(candles: list, period: int = 14) -> list:
    n = len(candles)
    tr = [0.0] * n
    for i in range(1, n):
        h, l, pc = candles[i][2], candles[i][3], candles[i - 1][4]
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
    atr = [0.0] * n
    if n <= period:
        return atr
    atr[period] = sum(tr[1 : period + 1]) / period
    for i in range(period + 1, n):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


def find_swings(candles: list, left: int = 3, right: int = 3) -> tuple:
    shs, sls = [], []
    n = len(candles)
    for i in range(left, n - right):
        hi, lo = candles[i][2], candles[i][3]
        if all(hi > candles[j][2] for j in range(i - left, i)) and all(
            hi >= candles[j][2] for j in range(i + 1, i + right + 1)
        ):
            shs.append((i, hi))
        if all(lo < candles[j][3] for j in range(i - left, i)) and all(
            lo <= candles[j][3] for j in range(i + 1, i + right + 1)
        ):
            sls.append((i, lo))
    return shs, sls


def precompute_structure(candles: list, left: int = 3, right: int = 3) -> list:
    """
    Для каждой свечи i считает структуру строго на момент закрытия i:
    BOS = слом основного тренда, Confirm = продолжение тренда.
    """
    shs, sls = find_swings(candles, left=left, right=right)
    n = len(candles)
    states = [None] * n
    bias = "NEUTRAL"
    last_sh = None
    last_sl = None
    sh_ptr = 0
    sl_ptr = 0
    conf_shs = []
    conf_sls = []

    for i in range(n):
        while sh_ptr < len(shs) and shs[sh_ptr][0] + right <= i:
            last_sh = shs[sh_ptr][1]
            conf_shs.append(shs[sh_ptr])
            sh_ptr += 1
        while sl_ptr < len(sls) and sls[sl_ptr][0] + right <= i:
            last_sl = sls[sl_ptr][1]
            conf_sls.append(sls[sl_ptr])
            sl_ptr += 1

        cl = candles[i][4]
        if last_sh is not None and last_sl is not None:
            if cl > last_sh:
                bias = "BULL"
                last_sh = cl
            elif cl < last_sl:
                bias = "BEAR"
                last_sl = cl

        if conf_shs and conf_sls:
            rh = max(p for _, p in conf_shs[-3:])
            rl = min(p for _, p in conf_sls[-3:])
            rng = max(rh - rl, 1e-9)
            eq = (rh + rl) / 2.0
            if bias == "BULL":
                ote_low, ote_high = rh - 0.79 * rng, rh - 0.62 * rng
            else:
                ote_low, ote_high = rl + 0.62 * rng, rl + 0.79 * rng
        else:
            eq = ote_low = ote_high = cl

        states[i] = {
            "bias": bias,
            "eq": eq,
            "ote_low": ote_low,
            "ote_high": ote_high,
            "shs": conf_shs[-8:],
            "sls": conf_sls[-8:],
        }
    return states


def get_active_4h_pois(c4: list, atr4: list, h4_i: int, direction: str, eq: float) -> list:
    """Возвращает неинвалидированные 4H FVG и OB в зоне Discount (LONG) / Premium (SHORT)."""
    pois = []
    start_k = max(2, h4_i - 30)
    # 4H FVG
    for k in range(h4_i, start_k - 1, -1):
        a = atr4[k]
        if a <= 0:
            continue
        c0, c2 = c4[k - 2], c4[k]
        if direction == "LONG":
            bot, top = c0[2], c2[3]
            if top - bot < 0.25 * a or (top + bot) / 2.0 > eq:
                continue
            if any(c4[m][4] < bot for m in range(k + 1, h4_i + 1)):
                continue
            pois.append((bot, top, f"FVG_{c4[k-1][0]}"))
        else:
            top, bot = c0[3], c2[2]
            if top - bot < 0.25 * a or (top + bot) / 2.0 < eq:
                continue
            if any(c4[m][4] > top for m in range(k + 1, h4_i + 1)):
                continue
            pois.append((bot, top, f"FVG_{c4[k-1][0]}"))

    # 4H OB
    for k in range(h4_i - 1, start_k - 1, -1):
        a = atr4[k]
        if a <= 0:
            continue
        ob, imp = c4[k], c4[k + 1]
        if abs(imp[4] - imp[1]) < 1.0 * a:
            continue
        bot, top = ob[3], ob[2]
        if direction == "LONG":
            if not (ob[4] < ob[1] and imp[4] > imp[1] and imp[4] > top) or (top + bot) / 2.0 > eq:
                continue
            if any(c4[m][4] < bot for m in range(k + 2, h4_i + 1)):
                continue
            pois.append((bot, top, f"OB_{ob[0]}"))
        else:
            if not (ob[4] > ob[1] and imp[4] < imp[1] and imp[4] < bot) or (top + bot) / 2.0 < eq:
                continue
            if any(c4[m][4] > top for m in range(k + 2, h4_i + 1)):
                continue
            pois.append((bot, top, f"OB_{ob[0]}"))
    return pois


def detect_1h_sweep(c1: list, swings: list, idx: int, direction: str, lookback: int = 12):
    start_k = max(0, idx - lookback + 1)
    for k in range(idx, start_k - 1, -1):
        bar = c1[k]
        for s_idx, lvl in reversed(swings):
            if s_idx >= k - 3:
                continue
            if direction == "LONG" and bar[3] < lvl and bar[4] > lvl:
                return bar[3]
            if direction == "SHORT" and bar[2] > lvl and bar[4] < lvl:
                return bar[2]
    return None


def find_fresh_1h_fvg(c1: list, atr1: list, idx: int, direction: str, lookback: int = 10):
    """Ищет самый свежий неинвалидированный и ещё не протестированный 1H FVG."""
    start_k = max(2, idx - lookback + 1)
    for k in range(idx, start_k - 1, -1):
        a = atr1[k]
        if a <= 0:
            continue
        c0, c1_b, c2 = c1[k - 2], c1[k - 1], c1[k]
        if direction == "LONG":
            bot, top = c0[2], c2[3]
            if top - bot < 0.25 * a:
                continue
            # Не пробит и ещё не касался края входа после формирования
            if any(c1[m][3] <= top for m in range(k + 1, idx + 1)):
                continue
            return {
                "bot": bot,
                "top": top,
                "base": min(c0[3], c1_b[3], c2[3]),
                "key": f"L_{c1_b[0]}",
            }
        else:
            top, bot = c0[3], c2[2]
            if top - bot < 0.25 * a:
                continue
            if any(c1[m][2] >= bot for m in range(k + 1, idx + 1)):
                continue
            return {
                "bot": bot,
                "top": top,
                "base": max(c0[2], c1_b[2], c2[2]),
                "key": f"S_{c1_b[0]}",
            }
    return None


def simulate_trade(c1: list, start_idx: int, direction: str, entry: float, sl: float, rr: float):
    """
    Лимитка ждёт заполнения ORDER_TTL_HOURS часов.
    Консервативное правило: если в одной свече задеты SL и TP — засчитываем SL.
    """
    risk = abs(entry - sl)
    tp = entry + rr * risk if direction == "LONG" else entry - rr * risk
    sl_pct = risk / entry
    fee_r = ROUND_TRIP_COST / sl_pct

    n = len(c1)
    fill_idx = None
    end_wait = min(n, start_idx + 1 + ORDER_TTL_HOURS)

    for k in range(start_idx + 1, end_wait):
        op, hi, lo = c1[k][1], c1[k][2], c1[k][3]
        if direction == "LONG":
            if op <= sl:
                return None  # пролетели стоп гэпом до входа
            if lo <= entry:
                fill_idx = k
                if lo <= sl:  # консервативно: задело стоп на свече входа
                    return (-1.0 - fee_r, k)
                break
        else:
            if op >= sl:
                return None
            if hi >= entry:
                fill_idx = k
                if hi >= sl:
                    return (-1.0 - fee_r, k)
                break

    if fill_idx is None:
        return None  # лимитка не исполнилась за 24ч

    for k in range(fill_idx + 1, n):
        hi, lo = c1[k][2], c1[k][3]
        if direction == "LONG":
            if lo <= sl:
                return (-1.0 - fee_r, k)
            if hi >= tp:
                return (rr - fee_r, k)
        else:
            if hi >= sl:
                return (-1.0 - fee_r, k)
            if lo <= tp:
                return (rr - fee_r, k)

    return None  # сделка не закрылась до конца теста


def test_symbol(sym: str, c1: list, mode: str, rr: float) -> dict:
    c4 = resample_from_1h(c1, 4)
    c1d = resample_from_1h(c1, 24)

    st_1d = precompute_structure(c1d, left=2, right=2)
    st_4h = precompute_structure(c4, left=3, right=3)
    st_1h = precompute_structure(c1, left=3, right=3)
    atr_4h = calc_atr_series(c4, 14)
    atr_1h = calc_atr_series(c1, 14)

    start_idx = WARMUP_DAYS * 24
    d_ptr = 0
    h4_ptr = 0
    cached_h4_key = None
    cached_pois = []

    used_fvgs = set()
    seen_poi_touches = set()
    poi_touches_count = 0

    signals = 0
    outcomes = []  # (exit_idx, r_pnl)
    busy_until = -1

    for i in range(start_idx, len(c1) - 2):
        t_close = c1[i][5]
        while d_ptr + 1 < len(c1d) and c1d[d_ptr + 1][5] <= t_close:
            d_ptr += 1
        while h4_ptr + 1 < len(c4) and c4[h4_ptr + 1][5] <= t_close:
            h4_ptr += 1

        d1 = st_1d[d_ptr]
        h4 = st_4h[h4_ptr]
        h1 = st_1h[i]

        active_bias = d1["bias"] if d1["bias"] != "NEUTRAL" else h4["bias"]
        if active_bias == "NEUTRAL":
            continue
        direction = "LONG" if active_bias == "BULL" else "SHORT"

        # Кэшируем 4H POI на текущую 4H свечу
        poi_cache_key = (h4_ptr, direction)
        if cached_h4_key != poi_cache_key:
            cached_pois = get_active_4h_pois(c4, atr_4h, h4_ptr, direction, h4["eq"])
            cached_h4_key = poi_cache_key

        price = c1[i][4]
        # Считаем уникальные касания 4H POI (для оценки частоты радара под 15m)
        for p_bot, p_top, p_id in cached_pois[:2]:
            if p_bot * 0.996 <= price <= p_top * 1.004 and p_id not in seen_poi_touches:
                seen_poi_touches.add(p_id)
                poi_touches_count += 1

        if i <= busy_until:
            continue

        fvg = find_fresh_1h_fvg(c1, atr_1h, i, direction, lookback=10)
        if not fvg or fvg["key"] in used_fvgs:
            continue

        swings_sweep = h1["sls"] if direction == "LONG" else h1["shs"]
        sweep_ext = detect_1h_sweep(c1, swings_sweep, i, direction, lookback=12)

        in_h4_ote = h4["ote_low"] <= price <= h4["ote_high"]
        in_h4_zone = (direction == "LONG" and price <= h4["eq"]) or (direction == "SHORT" and price >= h4["eq"])
        in_h1_zone = (direction == "LONG" and price <= h1["eq"] * 1.005) or (
            direction == "SHORT" and price >= h1["eq"] * 0.995
        )
        near_h4_poi = any(max(fvg["bot"], pb * 0.995) <= min(fvg["top"], pt * 1.005) for pb, pt, _ in cached_pois[:3])

        if mode == "A":
            if not (sweep_ext is not None or near_h4_poi or (in_h4_zone and in_h1_zone)):
                continue
        else:  # Строгий режим B (A+): обязательно 4H POI/OTE + 1H Sweep + совпадение 1D и 4H
            if not (sweep_ext is not None and (near_h4_poi or in_h4_ote) and d1["bias"] == h4["bias"]):
                continue

        a1 = atr_1h[i]
        if a1 <= 0:
            continue

        if direction == "LONG":
            entry = fvg["top"]
            if price < fvg["bot"] or (price - entry) / entry > 0.025:
                continue
            ref_ext = min(fvg["base"], sweep_ext) if sweep_ext is not None else fvg["base"]
            sl = ref_ext - 0.15 * a1
            risk = entry - sl
        else:
            entry = fvg["bot"]
            if price > fvg["top"] or (entry - price) / entry > 0.025:
                continue
            ref_ext = max(fvg["base"], sweep_ext) if sweep_ext is not None else fvg["base"]
            sl = ref_ext + 0.15 * a1
            risk = sl - entry

        sl_pct = risk / entry if entry > 0 else 0
        if risk <= 0 or not (MIN_SL_PCT <= sl_pct <= MAX_SL_PCT):
            continue

        used_fvgs.add(fvg["key"])
        signals += 1
        res = simulate_trade(c1, i, direction, entry, sl, rr)
        if res is not None:
            r_pnl, exit_i = res
            outcomes.append((exit_i, r_pnl))
            busy_until = exit_i

    return {
        "symbol": sym,
        "signals": signals,
        "outcomes": outcomes,
        "poi_touches": poi_touches_count,
    }


def summarize(title: str, per_coin: list):
    all_out = []
    total_sig = sum(x["signals"] for x in per_coin)
    total_poi = sum(x["poi_touches"] for x in per_coin)
    for x in per_coin:
        all_out.extend(x["outcomes"])
    all_out.sort(key=lambda t: t[0])

    n = len(all_out)
    wins = [r for _, r in all_out if r > 0]
    losses = [abs(r) for _, r in all_out if r <= 0]
    wr = (len(wins) / n * 100.0) if n else 0.0
    total_r = sum(r for _, r in all_out)
    exp_r = total_r / n if n else 0.0
    pf = (sum(wins) / sum(losses)) if losses and sum(losses) > 0 else 0.0

    # Макс. просадка в R (при риске 1% на сделку: -10R ≈ -10% депо)
    eq, peak, max_dd_r = 0.0, 0.0, 0.0
    for _, r in all_out:
        eq += r
        if eq > peak:
            peak = eq
        if peak - eq > max_dd_r:
            max_dd_r = peak - eq

    print(
        f"{title:<28} | Сигн:{total_sig:>4} | Исп:{n:>3} | WR:{wr:>5.1f}% | "
        f"Матож:{exp_r:>+6.2f}R | Итог:{total_r:>+7.1f}R | Просад:-{max_dd_r:>4.1f}R | PF:{pf:>4.2f}"
    )
    return total_poi


def main():
    t0 = time.time()
    data = load_or_fetch_all()
    sample_c = data[PAIRS[0]]
    test_days = (len(sample_c) - WARMUP_DAYS * 24) / 24.0

    print("\n" + "=" * 104)
    print(f"🧪 ЧЕСТНЫЙ БЭКТЕСТ SMC-СКАНЕРА НА ТОП-5 EU USDC (~{test_days:.0f} дней, издержки 0.12% на круг)")
    print("   1R = твой риск на сделку (при риске 1% итог +15R = +15% к депозиту)")
    print("=" * 104)

    configs = [
        ("Режим A (Стандарт) | RR 1:2", "A", 2.0),
        ("Режим A (Стандарт) | RR 1:3", "A", 3.0),
        ("Режим B (Строгий A+)| RR 1:2", "B", 2.0),
        ("Режим B (Строгий A+)| RR 1:3", "B", 3.0),
    ]

    details_a2 = None
    total_poi = 0
    for title, mode, rr in configs:
        per_coin = [test_symbol(sym, data[sym], mode, rr) for sym in PAIRS]
        total_poi = summarize(title, per_coin)
        if mode == "A" and rr == 2.0:
            details_a2 = per_coin

    print("\n📌 Разбивка по монетам (Режим A, RR 1:2):")
    for x in details_a2:
        outs = [r for _, r in x["outcomes"]]
        n = len(outs)
        wr = (sum(1 for r in outs if r > 0) / n * 100.0) if n else 0.0
        tot = sum(outs)
        print(f"   • {x['symbol']:<10} | Исполнено: {n:>3} | WR: {wr:>5.1f}% | Итог: {tot:>+6.1f}R | Касаний 4H POI: {x['poi_touches']}")

    weeks = max(test_days / 7.0, 1.0)
    print("\n" + "=" * 104)
    print(f"👀 Частота алертов «Цена в 4H POI (открой 15m)»: {total_poi} за год (~{total_poi/weeks:.1f} уведомлений в неделю на Топ-5)")
    print(f"✅ Проверка завершена за {time.time() - t0:.1f} сек.")
    print("=" * 104)


if __name__ == "__main__":
    main()