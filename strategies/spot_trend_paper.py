"""
Модуль 1: Спотовый трендовый бот v2.0 (Paper Trading, пары USDC под правила ЕС/MiCA).
Конфигурация V1 (подтверждена независимым аудитом):
- База: 20 крупных монет в парах USDC -> ежедневный авто-отбор Топ-10 по 30-дневному объёму в $
- Портфель: макс. 5 слотов (потолок 20% капитала на монету), сложный процент
- Фильтр режима рынка: альты покупаются только при BTC > EMA 200
- Вход: Close > EMA 50, EMA 50 > EMA 200, приоритет по импульсу ROC(30)
- Выход: трейлинг-стоп 5.0x ATR(14) от пика или закрытие ниже EMA 200
- Риск на сделку: 2.5% от текущего банка
- Защита от опозданий (Max Chase Guard): пропуск покупки при отрыве > +3% от закрытия свечи
"""
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.market_data import fetch_daily_klines
from monitoring.telegram_bot import send_message

UNIVERSE = [
    "BTC/USDC", "ETH/USDC", "SOL/USDC", "BNB/USDC", "XRP/USDC",
    "ADA/USDC", "AVAX/USDC", "LINK/USDC", "DOGE/USDC", "TRX/USDC",
    "BCH/USDC", "UNI/USDC", "LTC/USDC", "ETC/USDC", "XLM/USDC",
    "VET/USDC", "ATOM/USDC", "ALGO/USDC", "DOT/USDC", "FIL/USDC",
]

BTC_SYMBOL = "BTC/USDC"
TOP_N_LIQUIDITY = 10      # Авто-отбор Топ-10 по 30-дневному объёму
START_CAPITAL = 1000.0
MAX_POSITIONS = 5         # Макс. 5 открытых монет
RISK_PER_TRADE = 0.025    # 2.5% риска от текущего банка на стоп
MAX_POS_CAP = 0.20        # Потолок 20% капитала на одну монету
ATR_MULT = 5.0            # Трейлинг-стоп 5.0x ATR(14)
ROC_DAYS = 30             # Окно импульса для отбора лидеров
MAX_CHASE_PCT = 0.03      # Отмена входа, если цена улетела > +3% от закрытия дня
COST_PER_SIDE = 0.0015    # 0.10% комиссия + 0.05% проскальзывание
MIN_ORDER_USD = 15.0

STATE_FILE = ROOT_DIR / "data" / "paper_portfolio.json"


def fmt_price(price: float) -> str:
    if price >= 100:
        return f"${price:,.2f}"
    if price >= 1:
        return f"${price:.3f}"
    return f"${price:.4f}"


def strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)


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


def load_state() -> dict:
    if STATE_FILE.exists():
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "start_capital": START_CAPITAL,
        "cash": START_CAPITAL,
        "positions": {},
        "closed_trades": [],
        "equity_history": [],
        "last_processed_date": None,
    }


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def analyze_market() -> tuple:
    """Скачивает дневные свечи USDC по базе монет и отбирает Авто Топ-10 по объёму."""
    now_ms = int(time.time() * 1000)
    market = {}
    skipped = []
    candle_date = None

    for sym in UNIVERSE:
        try:
            candles = fetch_daily_klines(sym, limit=260)
        except Exception:
            skipped.append(f"{sym} (нет пары/ошибка API)")
            continue

        if candles[-1][6] > now_ms:
            live_price = candles[-1][4]
            closed = candles[:-1]
        else:
            live_price = candles[-1][4]
            closed = candles

        if len(closed) < 210:
            skipped.append(f"{sym} (история {len(closed)} дн. < 210)")
            continue

        closes = [c[4] for c in closed]
        ema50 = calc_ema(closes, 50)[-1]
        ema200 = calc_ema(closes, 200)[-1]
        atr14 = calc_atr(closed, 14)[-1]
        roc30 = (closes[-1] / closes[-(ROC_DAYS + 1)]) - 1.0
        vol30_usd = sum(c[4] * c[5] for c in closed[-30:]) / 30.0
        last_close = closes[-1]

        c_date = datetime.fromtimestamp(closed[-1][0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        if sym == BTC_SYMBOL:
            candle_date = c_date

        market[sym] = {
            "last_close": last_close,
            "live_price": live_price,
            "ema50": ema50,
            "ema200": ema200,
            "atr14": atr14,
            "roc30": roc30,
            "vol30_usd": vol30_usd,
            "trend_ok": last_close > ema50 and ema50 > ema200,
            "date": c_date,
        }
        time.sleep(0.08)

    if BTC_SYMBOL not in market:
        raise RuntimeError(f"Не удалось загрузить данные по {BTC_SYMBOL}.")

    print(f"✅ Загружено {len(market)}/{len(UNIVERSE)} USDC-пар.")
    if skipped:
        print(f"ℹ️ Пропущены: {', '.join(skipped)}")

    ranked = sorted(market.keys(), key=lambda s: market[s]["vol30_usd"], reverse=True)
    active_top = ranked[:TOP_N_LIQUIDITY]
    return market, active_top, candle_date


def build_report(
    state: dict, market: dict, active_top: list, candle_date: str, actions: list, already_done: bool
) -> str:
    btc = market[BTC_SYMBOL]
    btc_bull = btc["last_close"] > btc["ema200"]
    regime_str = "🟢 БЫЧИЙ (альты разрешены)" if btc_bull else "🔴 МЕДВЕЖИЙ (альты заблокированы)"

    cash = state["cash"]
    positions = state["positions"]
    equity = cash + sum(
        pos["qty"] * (market[sym]["live_price"] if sym in market else pos["entry_price"])
        for sym, pos in positions.items()
    )
    total_pnl_pct = (equity / state["start_capital"] - 1.0) * 100
    top_str = ", ".join(s.split("/")[0] for s in active_top)

    lines = [
        "<b>🤖 Spot Trend Bot v2.0 [EU USDC | Авто Топ-10]</b>",
        f"📅 Закрытая свеча: <code>{candle_date}</code> (UTC)",
    ]
    if already_done:
        lines.append("ℹ️ <i>Повторный запуск за сегодня — новые сделки не открывались.</i>")

    lines.extend([
        "",
        f"<b>Режим рынка:</b> {regime_str}",
        f"BTC: {fmt_price(btc['live_price'])} | EMA200: {fmt_price(btc['ema200'])}",
        f"💧 <b>Авто Топ-10 (USDC):</b> {top_str}",
        "",
        "<b>💼 Виртуальный портфель (сложный %):</b>",
        f"• Баланс: <b>${equity:,.2f}</b> ({total_pnl_pct:+.2f}%)",
        f"• Свободный кэш: ${cash:,.2f} USDC",
        f"• Позиций: {len(positions)}/{MAX_POSITIONS} | Закрыто сделок: {len(state['closed_trades'])}",
    ])

    lines.append("")
    lines.append("<b>⚡ Действия сегодня:</b>")
    if actions:
        lines.extend(actions)
    else:
        lines.append("• Сигналов на вход/выход нет.")

    if positions:
        lines.append("")
        lines.append("<b>📌 Открытые позиции:</b>")
        for sym, pos in positions.items():
            cur_p = market[sym]["live_price"] if sym in market else pos["entry_price"]
            cur_val = pos["qty"] * cur_p
            pnl_pct = (cur_val / pos["entry_cost"] - 1.0) * 100
            lines.append(
                f"• <b>{sym}</b>: {pnl_pct:+.1f}% (${cur_val:.0f}) | "
                f"Вход {fmt_price(pos['entry_price'])} → {fmt_price(cur_p)} | "
                f"Стоп {fmt_price(pos['stop_price'])}"
            )

    bull_coins = [
        f"{sym.split('/')[0]} ({market[sym]['roc30']*100:+.0f}%)"
        for sym in sorted(active_top, key=lambda s: market[s]["roc30"], reverse=True)
        if market[sym]["trend_ok"]
    ]
    lines.append("")
    if bull_coins:
        lines.append(f"<b>📡 Радар (в тренде из Топ-10):</b> {', '.join(bull_coins)}")
    else:
        lines.append("<b>📡 Радар:</b> ни одна из Топ-10 монет не в тренде (сидим в USDC).")

    return "\n".join(lines)


def run_daily_cycle():
    print("⏳ Сканируем базу USDC-пар и отбираем Авто Топ-10 по объёму...")
    market, active_top, candle_date = analyze_market()
    state = load_state()
    actions = []

    if state["last_processed_date"] == candle_date:
        print(f"ℹ️ Свеча за {candle_date} уже обработана ранее. Отправляем статус.")
        report = build_report(state, market, active_top, candle_date, actions, already_done=True)
        print("\n" + strip_html(report))
        send_message(report)
        return

    positions = state["positions"]
    cash = state["cash"]

    # 1. ПРОВЕРКА ВЫХОДОВ (по всем открытым позициям, даже если монета выпала из Топ-10)
    to_close = []
    for sym, pos in positions.items():
        if sym not in market:
            continue
        m = market[sym]
        if m["last_close"] > pos["peak"]:
            pos["peak"] = m["last_close"]
        stop_price = pos["peak"] - ATR_MULT * m["atr14"]
        pos["stop_price"] = stop_price

        if m["last_close"] < stop_price:
            to_close.append((sym, "Трейлинг-стоп 5.0xATR"))
        elif m["last_close"] < m["ema200"]:
            to_close.append((sym, "Закрытие ниже EMA 200"))

    for sym, reason in to_close:
        pos = positions.pop(sym)
        sell_price = market[sym]["live_price"]
        proceeds = (pos["qty"] * sell_price) * (1 - COST_PER_SIDE)
        pnl_usd = proceeds - pos["entry_cost"]
        pnl_pct = (proceeds / pos["entry_cost"] - 1.0) * 100
        cash += proceeds

        state["closed_trades"].append({
            "symbol": sym,
            "entry_date": pos["entry_date"],
            "exit_date": candle_date,
            "entry_price": pos["entry_price"],
            "exit_price": sell_price,
            "pnl_usd": round(pnl_usd, 2),
            "pnl_pct": round(pnl_pct, 2),
            "reason": reason,
        })
        actions.append(
            f"• 🔴 <b>ПРОДАЖА {sym}</b> по {fmt_price(sell_price)} "
            f"({pnl_usd:+.2f}$ / {pnl_pct:+.1f}%) — {reason}"
        )

    # 2. ОЦЕНКА БАНКА (СЛОЖНЫЙ ПРОЦЕНТ)
    equity_now = cash + sum(
        pos["qty"] * (market[sym]["live_price"] if sym in market else pos["entry_price"])
        for sym, pos in positions.items()
    )

    # 3. ПОИСК НОВЫХ ВХОДОВ СТРОГО ИЗ АКТУАЛЬНОГО АВТО ТОП-10
    free_slots = MAX_POSITIONS - len(positions)
    btc_bull = market[BTC_SYMBOL]["last_close"] > market[BTC_SYMBOL]["ema200"]

    if free_slots > 0 and cash >= MIN_ORDER_USD:
        candidates = []
        for sym in active_top:
            if sym in positions:
                continue
            if sym != BTC_SYMBOL and not btc_bull:
                continue
            m = market[sym]
            if m["trend_ok"]:
                candidates.append((m["roc30"], sym))

        candidates.sort(reverse=True)

        for _, sym in candidates[:free_slots]:
            if cash < MIN_ORDER_USD:
                break
            m = market[sym]
            buy_price = m["live_price"]

            # Защита от убежавшей цены (Max Chase Guard)
            chase_pct = (buy_price / m["last_close"]) - 1.0
            if chase_pct > MAX_CHASE_PCT:
                actions.append(
                    f"• ⏸️ <b>ПРОПУСК {sym}</b>: цена улетела на +{chase_pct*100:.1f}% "
                    f"выше закрытия дня (лимит +{MAX_CHASE_PCT*100:.0f}%)."
                )
                continue

            stop_dist_pct = (ATR_MULT * m["atr14"]) / buy_price
            if stop_dist_pct <= 0:
                continue

            risk_dollars = equity_now * RISK_PER_TRADE
            target_alloc = min(risk_dollars / stop_dist_pct, equity_now * MAX_POS_CAP)
            spend = min(target_alloc, cash)
            if spend < MIN_ORDER_USD:
                continue

            qty = (spend * (1 - COST_PER_SIDE)) / buy_price
            cash -= spend
            stop_price = buy_price - ATR_MULT * m["atr14"]

            positions[sym] = {
                "qty": qty,
                "entry_price": buy_price,
                "entry_cost": spend,
                "entry_date": candle_date,
                "peak": buy_price,
                "stop_price": stop_price,
            }
            actions.append(
                f"• 🟢 <b>ПОКУПКА {sym}</b> на ${spend:.2f} по {fmt_price(buy_price)} "
                f"| Стоп: {fmt_price(stop_price)}"
            )

    # 4. СОХРАНЯЕМ СОСТОЯНИЕ
    final_equity = cash + sum(
        pos["qty"] * (market[sym]["live_price"] if sym in market else pos["entry_price"])
        for sym, pos in positions.items()
    )
    state["cash"] = round(cash, 4)
    state["positions"] = positions
    state["last_processed_date"] = candle_date
    state["equity_history"].append({
        "date": candle_date,
        "equity": round(final_equity, 2),
        "cash": round(cash, 2),
        "positions_count": len(positions),
    })
    save_state(state)

    report = build_report(state, market, active_top, candle_date, actions, already_done=False)
    print("\n" + strip_html(report))
    send_message(report)


if __name__ == "__main__":
    run_daily_cycle()