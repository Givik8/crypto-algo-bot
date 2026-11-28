"""
Загрузчик публичных дневных свечей Binance без API-ключей.
Использует data-api.binance.vision (работает без геоблокировок в Codespaces и GitHub Actions)
с автоматическим переключением на api.binance.com при сбое.
"""
import time
import requests

ENDPOINTS = [
    "https://data-api.binance.vision/api/v3/klines",
    "https://api.binance.com/api/v3/klines",
]


def fetch_daily_klines(symbol: str, limit: int = 260) -> list:
    """
    Возвращает список свечей:
    [open_time_ms, open, high, low, close, volume, close_time_ms]
    symbol передаётся в формате 'BTC/USDT' или 'BTCUSDT'.
    """
    clean_symbol = symbol.replace("/", "").upper()
    params = {"symbol": clean_symbol, "interval": "1d", "limit": limit}
    last_error = None

    for url in ENDPOINTS:
        try:
            resp = requests.get(url, params=params, timeout=15)
            if resp.status_code != 200:
                last_error = f"{url} -> HTTP {resp.status_code}: {resp.text[:120]}"
                continue
            raw = resp.json()
            candles = [
                [
                    int(c[0]),     # open_time_ms
                    float(c[1]),   # open
                    float(c[2]),   # high
                    float(c[3]),   # low
                    float(c[4]),   # close
                    float(c[5]),   # volume
                    int(c[6]),     # close_time_ms
                ]
                for c in raw
            ]
            return candles
        except Exception as e:
            last_error = f"{url} -> {e}"
            time.sleep(0.5)

    raise RuntimeError(f"Не удалось скачать свечи {symbol}. Последняя ошибка: {last_error}")