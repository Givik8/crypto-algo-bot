"""
6-летняя лаборатория тестирования SMC-стратегий (2021-01-01 — 2026-11-29, 8 монет, ~400 000 часовых свечей).
- Строго без look-ahead bias (свинги подтверждаются через 3 свечи, 4H/1D видны только после закрытия).
- Консервативное исполнение: при спорной свече всегда засчитывается SL, издержки 0.12% на круг.
- Проверяет:
  1. Влияние каждого SMC-инструмента отдельно (2021-2023 vs слепые 2024-2026).
  2. Сравнение 10 осмысленных SMC-связок (FVG/OB, Edge/0.5 CE, RR 1:2/1:3, BE, Killzones, OTE, Sweep, Shift).
  3. Разбивку лучшего кандидата по всем 6 годам (2021..2026) и всем 8 монетам.
  4. Реальную симуляцию портфеля (риск 0.5% и 1.0%, макс. 3 открытые сделки) + проверку лимита пропа (-10%).
"""
import json
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import requests

PAIRS = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT",
    "XRP/USDT", "ADA/USDT", "AVAX/USDT", "LINK/USDT",
]
CACHE_FILE = Path("data/smc_6y_1h_cache.json")
ENDPOINTS = [
    "https://data-api.binance.vision/api/v3/klines",
    "https://api.binance.com/api/v3/klines",
]

START_FETCH_MS = int(datetime(2020, 11, 1, tzinfo=timezone.utc).timestamp() * 1000)
TEST_START_MS = int(datetime(2021, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
OOS_SPLIT_MS = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)

ROUND_TRIP_COST = 0.0012   # 0.12% на круг (комиссии + проскальзывание)
MIN_SL_PCT = 0.004         # Мин. стоп 0.4%
MAX_SL_PCT = 0.035         # Макс. стоп 3.5%
ORDER_TTL_HOURS = 24       # Лимитка ждёт заполнения макс. 24 часа


def fetch_1h_history(symbol: str) -> list:
    clean = symbol.replace("/", "").upper()
    now_ms = int(time.time() * 1000)
    since = START_FETCH_MS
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
            op_ms = int(c[0])
            if op_ms + 3600 * 1000 <= now_ms:
                all_c.append([op_ms, float(c[1]), float(c[2]), float(c[3]), float(c[4])])
        last_open = int(batch[-1][0])
        if last_open + 3600 * 1000 <= since or len(batch) < 1000:
            break
        since = last_open + 3600 * 1000
        time.sleep(0.05)

    by_t = {c[0]: c for c in all_c}
    return [by_t[t] for t in sorted(by_t.keys())]


def load_or_fetch_all() -> dict:
    if CACHE_FILE.exists():
        print("⚡ Загружаем 6-летнюю 1H историю 8 монет из локального кэша...")
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if all(p in cached for p in PAIRS):
            return cached

    data = {}
    for sym in PAIRS:
        print(f"⏳ Качаем {sym} (1H с нояб. 2020 по сегодня)...")
        data[sym] = fetch_1h_history(sym)

    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f)
    print(f"💾 Кэш сохранён ({CACHE_FILE.stat().st_size / (1024*1024):.1f} МБ).")
    return data


def resample_from_1h(c1: list, tf_hours: int) -> list:
    tf_ms = tf_hours * 3600 * 1000
    buckets = {}
    for c in c1:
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
    """BOS = слом основного тренда, Confirm = продолжение тренда."""
    shs, sls = find_swings(candles, left=left, right=right)
    n = len(candles)
    states = [None] * n
    bias = "NEUTRAL"
    last_sh, last_sl = None, None
    sh_ptr, sl_ptr = 0, 0
    conf_shs, conf_sls = [], []
    last_bos_idx = -999
    last_event_idx = -999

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
                if bias == "BEAR":
                    last_bos_idx = i
                bias = "BULL"
                last_sh = cl
                last_event_idx = i
            elif cl < last_sl:
                if bias == "BULL":
                    last_bos_idx = i
                bias = "BEAR"
                last_sl = cl
                last_event_idx = i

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
            "last_bos_idx": last_bos_idx,
            "last_event_idx": last_event_idx,
        }
    return states


def get_active_4h_pois_and_unswept(c4: list, atr4: list, h4_i: int, h4_st: dict, direction: str) -> tuple:
    """Быстрый O(lookback) поиск неинвалидированных 4H FVG/OB и неснятых 4H свингов."""
    pois = []
    start_k = max(2, h4_i - 25)
    eq = h4_st["eq"]

    min_cl_after = float("inf")
    max_cl_after = float("-inf")

    for k in range(h4_i, start_k - 1, -1):
        a = atr4[k]
        if a > 0:
            # 4H FVG на свечах k-2, k-1, k
            c0, c2 = c4[k - 2], c4[k]
            if direction == "LONG":
                bot, top = c0[2], c2[3]
                if (top - bot) >= 0.25 * a and (top + bot) * 0.5 <= eq and min_cl_after >= bot:
                    pois.append((bot, top))
            else:
                top, bot = c0[3], c2[2]
                if (top - bot) >= 0.25 * a and (top + bot) * 0.5 >= eq and max_cl_after <= top:
                    pois.append((bot, top))

            # 4H OB на свече k-1 с импульсом k
            ob, imp = c4[k - 1], c4[k]
            if abs(imp[4] - imp[1]) >= 1.0 * a:
                ob_bot, ob_top = ob[3], ob[2]
                if direction == "LONG":
                    if ob[4] < ob[1] and imp[4] > imp[1] and imp[4] > ob_top and (ob_top + ob_bot) * 0.5 <= eq and min_cl_after >= ob_bot:
                        pois.append((ob_bot, ob_top))
                else:
                    if ob[4] > ob[1] and imp[4] < imp[1] and imp[4] < ob_bot and (ob_top + ob_bot) * 0.5 >= eq and max_cl_after <= ob_top:
                        pois.append((ob_bot, ob_top))

        cl_k = c4[k][4]
        if cl_k < min_cl_after:
            min_cl_after = cl_k
        if cl_k > max_cl_after:
            max_cl_after = cl_k

    # Неснятые 4H свинги (для проверки ловушки ликвидности за POI)
    swings = h4_st["sls"] if direction == "LONG" else h4_st["shs"]
    unswept = []
    for s_idx, lvl in swings:
        if s_idx >= h4_i:
            continue
        if direction == "LONG":
            if not any(c4[m][3] < lvl for m in range(s_idx + 1, h4_i + 1)):
                unswept.append(lvl)
        else:
            if not any(c4[m][2] > lvl for m in range(s_idx + 1, h4_i + 1)):
                unswept.append(lvl)

    return pois[:4], unswept


def find_fresh_1h_zones(c1: list, atr1: list, idx: int, direction: str, lookback: int = 8) -> list:
    """Быстрый O(lookback) поиск самого свежего нетронутого 1H FVG и 1H OB."""
    start_k = max(2, idx - lookback + 1)
    min_low_after = float("inf")
    max_high_after = float("-inf")
    fvg_found = None
    ob_found = None

    for k in range(idx, start_k - 1, -1):
        a = atr1[k]
        if a > 0:
            if fvg_found is None:
                c0, c1_b, c2 = c1[k - 2], c1[k - 1], c1[k]
                if direction == "LONG":
                    bot, top = c0[2], c2[3]
                    if (top - bot) >= 0.25 * a and min_low_after > top:
                        fvg_found = {
                            "kind": "FVG",
                            "bot": bot,
                            "top": top,
                            "base": min(c0[3], c1_b[3], c2[3]),
                            "key": f"FVG_L_{c1_b[0]}",
                        }
                else:
                    top, bot = c0[3], c2[2]
                    if (top - bot) >= 0.25 * a and max_high_after < bot:
                        fvg_found = {
                            "kind": "FVG",
                            "bot": bot,
                            "top": top,
                            "base": max(c0[2], c1_b[2], c2[2]),
                            "key": f"FVG_S_{c1_b[0]}",
                        }

            if ob_found is None:
                ob, imp = c1[k - 1], c1[k]
                if abs(imp[4] - imp[1]) >= 1.0 * a:
                    bot, top = ob[3], ob[2]
                    if direction == "LONG":
                        if ob[4] < ob[1] and imp[4] > imp[1] and imp[4] > top and min_low_after > top:
                            ob_found = {
                                "kind": "OB",
                                "bot": bot,
                                "top": top,
                                "base": bot,
                                "key": f"OB_L_{ob[0]}",
                            }
                    else:
                        if ob[4] > ob[1] and imp[4] < imp[1] and imp[4] < bot and max_high_after < bot:
                            ob_found = {
                                "kind": "OB",
                                "bot": bot,
                                "top": top,
                                "base": top,
                                "key": f"OB_S_{ob[0]}",
                            }

        if fvg_found is not None and ob_found is not None:
            break

        lo_k, hi_k = c1[k][3], c1[k][2]
        if lo_k < min_low_after:
            min_low_after = lo_k
        if hi_k > max_high_after:
            max_high_after = hi_k

    out = []
    if fvg_found:
        out.append(fvg_found)
    if ob_found:
        out.append(ob_found)
    return out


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


def simulate_exec(c1: list, start_idx: int, direction: str, entry: float, sl: float, rr: float, be_trigger: float = 0.0):
    """
    Консервативная симуляция сделки с лимитным входом.
    Возвращает (fill_ms, exit_ms, r_pnl) или None.
    """
    risk = abs(entry - sl)
    if risk <= 0 or entry <= 0:
        return None
    sl_pct = risk / entry
    if not (MIN_SL_PCT <= sl_pct <= MAX_SL_PCT):
        return None

    tp = entry + rr * risk if direction == "LONG" else entry - rr * risk
    be_lvl = (entry + be_trigger * risk if direction == "LONG" else entry - be_trigger * risk) if be_trigger > 0 else None
    fee_r = ROUND_TRIP_COST / sl_pct

    n = len(c1)
    fill_idx = None
    end_wait = min(n, start_idx + 1 + ORDER_TTL_HOURS)

    for k in range(start_idx + 1, end_wait):
        op, hi, lo = c1[k][1], c1[k][2], c1[k][3]
        if direction == "LONG":
            if op <= sl:
                return None
            if lo <= entry:
                fill_idx = k
                if lo <= sl:
                    return (c1[k][0], c1[k][0] + 3600000, -1.0 - fee_r)
                break
        else:
            if op >= sl:
                return None
            if hi >= entry:
                fill_idx = k
                if hi >= sl:
                    return (c1[k][0], c1[k][0] + 3600000, -1.0 - fee_r)
                break

    if fill_idx is None:
        return None

    fill_ms = c1[fill_idx][0]
    cur_sl = sl
    in_be = False

    for k in range(fill_idx + 1, n):
        hi, lo = c1[k][2], c1[k][3]
        if direction == "LONG":
            if lo <= cur_sl:
                return (fill_ms, c1[k][0] + 3600000, (-fee_r if in_be else -1.0 - fee_r))
            if hi >= tp:
                return (fill_ms, c1[k][0] + 3600000, rr - fee_r)
            if be_lvl is not None and not in_be and hi >= be_lvl:
                cur_sl = entry
                in_be = True
        else:
            if hi >= cur_sl:
                return (fill_ms, c1[k][0] + 3600000, (-fee_r if in_be else -1.0 - fee_r))
            if lo <= tp:
                return (fill_ms, c1[k][0] + 3600000, rr - fee_r)
            if be_lvl is not None and not in_be and lo <= be_lvl:
                cur_sl = entry
                in_be = True

    return None


def extract_events_for_symbol(sym: str, c1: list) -> list:
    """Один проход по 6 годам 1H свечей: собираем все кандидаты с их признаками и исходами."""
    c4 = resample_from_1h(c1, 4)
    c1d = resample_from_1h(c1, 24)

    st_1d = precompute_structure(c1d, left=2, right=2)
    st_4h = precompute_structure(c4, left=3, right=3)
    st_1h = precompute_structure(c1, left=3, right=3)
    atr_4h = calc_atr_series(c4, 14)
    atr_1h = calc_atr_series(c1, 14)

    d_ptr = 0
    h4_ptr = 0
    cached_h4_key = None
    cached_pois = []
    cached_unswept = []
    seen_zone_keys = set()
    events = []

    for i in range(60, len(c1) - 2):
        op_ms = c1[i][0]
        if op_ms < TEST_START_MS:
            continue
        t_close = op_ms + 3600 * 1000 - 1

        while d_ptr + 1 < len(c1d) and c1d[d_ptr + 1][5] <= t_close:
            d_ptr += 1
        while h4_ptr + 1 < len(c4) and c4[h4_ptr + 1][5] <= t_close:
            h4_ptr += 1

        d1 = st_1d[d_ptr]
        h4 = st_4h[h4_ptr]
        h1 = st_1h[i]

        # Берём рабочее направление по 4H (а совпадение с 1D запишем отдельным флагом!)
        if h4["bias"] == "NEUTRAL":
            continue
        direction = "LONG" if h4["bias"] == "BULL" else "SHORT"

        h4_key = (h4_ptr, direction)
        if cached_h4_key != h4_key:
            cached_pois, cached_unswept = get_active_4h_pois_and_unswept(c4, atr_4h, h4_ptr, h4, direction)
            cached_h4_key = h4_key

        zones = find_fresh_1h_zones(c1, atr_1h, i, direction, lookback=8)
        if not zones:
            continue

        price = c1[i][4]
        a1 = atr_1h[i]
        if a1 <= 0:
            continue

        hour_utc = datetime.fromtimestamp(op_ms / 1000, tz=timezone.utc).hour
        in_kz = (7 <= hour_utc < 10) or (12 <= hour_utc < 16)
        year = datetime.fromtimestamp(op_ms / 1000, tz=timezone.utc).year
        is_oos = op_ms >= OOS_SPLIT_MS

        d1_aligned = (d1["bias"] == h4["bias"])
        in_h4_ote = (h4["ote_low"] <= price <= h4["ote_high"])
        in_h4_zone = (direction == "LONG" and price <= h4["eq"]) or (direction == "SHORT" and price >= h4["eq"])
        h1_aligned = (h1["bias"] == h4["bias"])
        h1_recent_shift = (h1_aligned and (i - h1["last_event_idx"]) <= 8)

        swings_sweep = h1["sls"] if direction == "LONG" else h1["shs"]
        sweep_ext = detect_1h_sweep(c1, swings_sweep, i, direction, lookback=12)
        has_sweep = sweep_ext is not None

        for z in zones:
            if z["key"] in seen_zone_keys:
                continue

            if direction == "LONG":
                entry_edge = z["top"]
                if price < z["bot"] or (price - entry_edge) / entry_edge > 0.025:
                    continue
                ref_ext = min(z["base"], sweep_ext) if has_sweep else z["base"]
                sl = ref_ext - 0.15 * a1
            else:
                entry_edge = z["bot"]
                if price > z["top"] or (entry_edge - price) / entry_edge > 0.025:
                    continue
                ref_ext = max(z["base"], sweep_ext) if has_sweep else z["base"]
                sl = ref_ext + 0.15 * a1

            entry_ce = (z["bot"] + z["top"]) * 0.5

            near_h4_poi = any(max(z["bot"], pb * 0.995) <= min(z["top"], pt * 1.005) for pb, pt in cached_pois)
            has_trap = any(
                (direction == "LONG" and z["bot"] * 0.975 <= lvl <= z["bot"] * 0.998)
                or (direction == "SHORT" and z["top"] * 1.002 <= lvl <= z["top"] * 1.025)
                for lvl in cached_unswept
            )

            outcomes = {
                "edge_rr2": simulate_exec(c1, i, direction, entry_edge, sl, 2.0, 0.0),
                "edge_rr3": simulate_exec(c1, i, direction, entry_edge, sl, 3.0, 0.0),
                "edge_rr2_be": simulate_exec(c1, i, direction, entry_edge, sl, 2.0, 1.0),
                "edge_rr3_be": simulate_exec(c1, i, direction, entry_edge, sl, 3.0, 1.5),
                "ce_rr2": simulate_exec(c1, i, direction, entry_ce, sl, 2.0, 0.0),
                "ce_rr3": simulate_exec(c1, i, direction, entry_ce, sl, 3.0, 0.0),
            }
            if all(v is None for v in outcomes.values()):
                continue

            seen_zone_keys.add(z["key"])
            events.append({
                "sym": sym,
                "year": year,
                "is_oos": is_oos,
                "dir": direction,
                "kind": z["kind"],
                "d1_ok": d1_aligned,
                "h4_poi": near_h4_poi,
                "h4_ote": in_h4_ote,
                "h4_dp": in_h4_zone,
                "h1_shift": h1_recent_shift,
                "h1_ok": h1_aligned,
                "sweep": has_sweep,
                "kz": in_kz,
                "no_trap": not has_trap,
                "out": outcomes,
            })

    return events


def eval_subset(events: list, exec_key: str, max_concurrent: int = 3) -> dict:
    """Честная симуляция в R: без пересечения сделок по одной монете и макс. N позиций одновременно."""
    valid = []
    for e in events:
        res = e["out"][exec_key]
        if res is not None:
            valid.append((res[0], res[1], res[2], e["sym"], e["year"]))
    valid.sort(key=lambda x: x[0])

    active = []  # (exit_ms, sym, r_pnl, year)
    closed = []

    for fill_ms, exit_ms, r_pnl, sym, year in valid:
        # Закрываем завершившиеся до нового входа
        still = []
        for a in active:
            if a[0] <= fill_ms:
                closed.append(a)
            else:
                still.append(a)
        active = still

        if len(active) >= max_concurrent or any(a[1] == sym for a in active):
            continue
        active.append((exit_ms, sym, r_pnl, year))

    for a in sorted(active, key=lambda x: x[0]):
        closed.append(a)

    closed.sort(key=lambda x: x[0])
    n = len(closed)
    if n == 0:
        return {"n": 0, "wr": 0.0, "exp": 0.0, "tot_r": 0.0, "dd_r": 0.0, "pf": 0.0, "closed": []}

    wins = [x[2] for x in closed if x[2] > 0]
    losses = [abs(x[2]) for x in closed if x[2] < 0]
    tot_r = sum(x[2] for x in closed)
    wr = len(wins) / n * 100.0
    pf = sum(wins) / sum(losses) if losses and sum(losses) > 0 else 0.0

    eq, peak, dd_r = 0.0, 0.0, 0.0
    for x in closed:
        eq += x[2]
        if eq > peak:
            peak = eq
        if peak - eq > dd_r:
            dd_r = peak - eq

    return {"n": n, "wr": wr, "exp": tot_r / n, "tot_r": tot_r, "dd_r": dd_r, "pf": pf, "closed": closed}


def simulate_compound_portfolio(closed: list, risk_pct: float, start_eq: float = 10000.0) -> dict:
    eq = start_eq
    peak = start_eq
    max_dd = 0.0
    for _, _, r_pnl, _ in closed:
        eq *= (1.0 + risk_pct * r_pnl)
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak * 100.0
        if dd > max_dd:
            max_dd = dd
    years = 5.91
    cagr = ((eq / start_eq) ** (1.0 / years) - 1.0) * 100.0 if eq > 0 else -100.0
    return {"final": eq, "cagr": cagr, "dd": max_dd, "prop_ok": max_dd < 10.0}


def main():
    t0 = time.time()
    data = load_or_fetch_all()
    all_events = []
    for sym in PAIRS:
        evs = extract_events_for_symbol(sym, data[sym])
        all_events.extend(evs)
        print(f"   • {sym:<10}: найдено {len(evs):>4} событий за 6 лет")

    print(f"\n✅ Всего собрано {len(all_events)} сырых SMC-кандидатов за {time.time() - t0:.1f} сек.")

    # === 1. ВЛИЯНИЕ КАЖДОГО SMC-ИНСТРУМЕНТА (2021-2023 vs СЛЕПЫЕ 2024-2026) ===
    print("\n" + "=" * 108)
    print("🔬 1. ВЛИЯНИЕ КАЖДОГО SMC-ИНСТРУМЕНТА (База: край зоны, RR 1:2, макс. 3 сделки одновременно)")
    print("   Смотрим честно обе половины: 2021-2023 (IS) и 2024-2026 (OOS)")
    print("=" * 108)
    print(f"{'Фактор / Фильтр':<30} | {'ВСЕГО: Сд | Матож | ИтогR | PF':<31} | {'2021-23 (IS)':<16} | {'2024-26 (OOS)':<16}")
    print("-" * 108)

    factors = [
        ("ВСЕ события (база 4H тренд)", lambda e: True, "edge_rr2"),
        ("Тип зоны: только 1H FVG", lambda e: e["kind"] == "FVG", "edge_rr2"),
        ("Тип зоны: только 1H OB", lambda e: e["kind"] == "OB", "edge_rr2"),
        ("Вход: середина 0.5 зоны (CE)", lambda e: True, "ce_rr2"),
        ("Исполнение: RR 1:3", lambda e: True, "edge_rr3"),
        ("Исполнение: RR 1:2 + BE@1R", lambda e: True, "edge_rr2_be"),
        ("Исполнение: RR 1:3 + BE@1.5R", lambda e: True, "edge_rr3_be"),
        ("Направление: только LONG", lambda e: e["dir"] == "LONG", "edge_rr2"),
        ("Направление: только SHORT", lambda e: e["dir"] == "SHORT", "edge_rr2"),
        ("Фильтр: 1D == 4H тренд", lambda e: e["d1_ok"], "edge_rr2"),
        ("Фильтр: в Discount/Premium 4H", lambda e: e["h4_dp"], "edge_rr2"),
        ("Фильтр: внутри 4H OTE", lambda e: e["h4_ote"], "edge_rr2"),
        ("Фильтр: опора на 4H POI", lambda e: e["h4_poi"], "edge_rr2"),
        ("Фильтр: был 1H Sweep ликв.", lambda e: e["sweep"], "edge_rr2"),
        ("Фильтр: свежий 1H Shift/BOS", lambda e: e["h1_shift"], "edge_rr2"),
        ("Фильтр: только Killzones", lambda e: e["kz"], "edge_rr2"),
        ("Фильтр: БЕЗ ловушки ликвидн.", lambda e: e["no_trap"], "edge_rr2"),
    ]

    for name, fn, ek in factors:
        sub = [e for e in all_events if fn(e)]
        r_all = eval_subset(sub, ek)
        r_is = eval_subset([e for e in sub if not e["is_oos"]], ek)
        r_oos = eval_subset([e for e in sub if e["is_oos"]], ek)
        all_s = f"{r_all['n']:>4} | {r_all['exp']:>+5.2f} | {r_all['tot_r']:>+6.1f} | {r_all['pf']:>4.2f}"
        is_s = f"{r_is['exp']:>+5.2f}R (PF {r_is['pf']:.2f})"
        oos_s = f"{r_oos['exp']:>+5.2f}R (PF {r_oos['pf']:.2f})"
        print(f"{name:<30} | {all_s:<31} | {is_s:<16} | {oos_s:<16}")

    # === 2. СРАВНЕНИЕ 10 ОСМЫСЛЕННЫХ SMC-СВЯЗОК ===
    strategies = [
        ("S1: 1D+4H + FVG (край, 1:2)", lambda e: e["d1_ok"] and e["kind"] == "FVG", "edge_rr2"),
        ("S2: 1D+4H + FVG (0.5 CE, 1:2)", lambda e: e["d1_ok"] and e["kind"] == "FVG", "ce_rr2"),
        ("S3: 1D+4H + FVG (0.5 CE, 1:3)", lambda e: e["d1_ok"] and e["kind"] == "FVG", "ce_rr3"),
        ("S4: 1D+4H + OB (край, 1:2)", lambda e: e["d1_ok"] and e["kind"] == "OB", "edge_rr2"),
        ("S5: 1D+4H + 4H D/P + FVG (1:2)", lambda e: e["d1_ok"] and e["h4_dp"] and e["kind"] == "FVG", "edge_rr2"),
        ("S6: 1D+4H + 4H POI + Sweep (1:2)", lambda e: e["d1_ok"] and e["h4_poi"] and e["sweep"], "edge_rr2"),
        ("S7: 1D+4H + OTE/POI + FVG (0.5, 1:3)", lambda e: e["d1_ok"] and (e["h4_poi"] or e["h4_ote"]) and e["kind"] == "FVG", "ce_rr3"),
        ("S8: 1D+4H + Sweep + Shift + FVG (1:2)", lambda e: e["d1_ok"] and e["sweep"] and e["h1_shift"] and e["kind"] == "FVG", "edge_rr2"),
        ("S9: 1D+4H + Killzone + FVG (1:2+BE)", lambda e: e["d1_ok"] and e["kz"] and e["kind"] == "FVG", "edge_rr2_be"),
        ("S10: 1D+4H + NoTrap + 4H D/P (0.5, 1:2)", lambda e: e["d1_ok"] and e["no_trap"] and e["h4_dp"], "ce_rr2"),
    ]

    print("\n" + "=" * 116)
    print("🏆 2. СРАВНЕНИЕ 10 SMC-СВЯЗОК ЗА 6 ЛЕТ (2021–2026, 8 монет, макс. 3 сделки одновременно)")
    print("=" * 116)
    print(f"{'Стратегия':<40} | {'Сд':>4} | {'WR':>5} | {'Матож':>6} | {'ИтогR':>7} | {'DD_R':>6} | {'PF':>4} | {'21-23 R':>7} | {'24-26 R':>7}")
    print("-" * 116)

    scored = []
    for name, fn, ek in strategies:
        sub = [e for e in all_events if fn(e)]
        r_all = eval_subset(sub, ek)
        r_is = eval_subset([e for e in sub if not e["is_oos"]], ek)
        r_oos = eval_subset([e for e in sub if e["is_oos"]], ek)
        print(
            f"{name:<40} | {r_all['n']:>4} | {r_all['wr']:>4.1f}% | {r_all['exp']:>+5.2f}R | "
            f"{r_all['tot_r']:>+6.1f}R | -{r_all['dd_r']:>4.1f}R | {r_all['pf']:>4.2f} | "
            f"{r_is['tot_r']:>+6.1f}R | {r_oos['tot_r']:>+6.1f}R"
        )
        # Оцениваем по устойчивости: минимум из PF первой и второй половины
        min_pf = min(r_is["pf"], r_oos["pf"]) if (r_is["n"] >= 30 and r_oos["n"] >= 30) else 0.0
        scored.append((min_pf, r_all["exp"], name, fn, ek, r_all))

    # Берём самую устойчивую связку (работающую в обеих половинах) на глубокий разбор
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    _, _, best_name, best_fn, best_ek, best_res = scored[0]

    print("\n" + "=" * 96)
    print(f"🔎 3. ГЛУБОКИЙ РАЗБОР САМОЙ УСТОЙЧИВОЙ СВЯЗКИ: {best_name}")
    print("=" * 96)

    # По годам
    by_year = defaultdict(list)
    by_sym = defaultdict(list)
    for item in best_res["closed"]:
        by_year[item[3]].append(item[2])
        by_sym[item[1]].append(item[2])

    print("📅 По годам (разные фазы рынка):")
    for y in sorted(by_year.keys()):
        arr = by_year[y]
        wins = [x for x in arr if x > 0]
        losses = [abs(x) for x in arr if x < 0]
        pf = sum(wins) / sum(losses) if losses and sum(losses) > 0 else 0.0
        print(f"   • {y}: сделок {len(arr):>3} | WR {len(wins)/len(arr)*100:>5.1f}% | Итог {sum(arr):>+6.1f}R | PF {pf:.2f}")

    print("\n🪙 По монетам (проверка, что плюс не на одном случайном активе):")
    for sym in PAIRS:
        arr = by_sym.get(sym, [])
        if not arr:
            continue
        wins = [x for x in arr if x > 0]
        losses = [abs(x) for x in arr if x < 0]
        pf = sum(wins) / sum(losses) if losses and sum(losses) > 0 else 0.0
        print(f"   • {sym:<10}: сделок {len(arr):>3} | WR {len(wins)/len(arr)*100:>5.1f}% | Итог {sum(arr):>+6.1f}R | PF {pf:.2f}")

    print("\n💼 Симуляция реального счёта ($10,000, сложный %, макс. 3 сделки одновременно):")
    for risk_p in [0.0025, 0.005, 0.01]:
        p = simulate_compound_portfolio(best_res["closed"], risk_p, 10000.0)
        prop_tag = "✅ Проходит лимит пропа (-10%)" if p["prop_ok"] else "❌ Вылет с пропа (DD > 10%)"
        print(
            f"   • Риск {risk_p*100:>4.2f}% на сделку: Итог ${p['final']:>10,.0f} | "
            f"Годовых {p['cagr']:>+6.1f}% | Макс. просадка -{p['dd']:>5.1f}% | {prop_tag}"
        )
    print("=" * 96)


if __name__ == "__main__":
    main()