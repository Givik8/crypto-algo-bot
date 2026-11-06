"""
Скрипт для скачивания РЕАЛЬНОЙ истории ставок финансирования (Funding Rate)
с глобальной биржи Binance (без API-ключей, только публичные данные).
"""
import ccxt
from datetime import datetime

def fetch_real_funding_history():
    # Подключаемся к Binance. Ключи не нужны.
    exchange = ccxt.binance({
        'enableRateLimit': True,
        'options': {'defaultType': 'future'} # Явно указываем, что нам нужны фьючерсы
    })
    
    # В ccxt бессрочный фьючерс BTCUSDT для Binance обозначается так:
    symbol = 'BTC/USDT:USDT' 
    
    print(f"⏳ Скачиваем историю фандинга с Binance для {symbol}... (займет пару секунд)")

    try:
        # Запрашиваем последние 10 записей. (Позже увеличим лимит до 1000)
        history = exchange.fetch_funding_rate_history(symbol, limit=10)
        
        print("\n✅ Успешно скачано! Последние 10 ставок финансирования:")
        print("-" * 60)
        
        for entry in history:
            # Переводим время из миллисекунд в читаемый формат
            dt = datetime.fromtimestamp(entry['timestamp'] / 1000).strftime('%Y-%m-%d %H:%M:%S')
            
            # Переводим ставку в проценты
            rate_percent = entry['fundingRate'] * 100
            
            print(f"📅 {dt} | Ставка: {rate_percent:.4f}%")
            
        print("-" * 60)
        print("🎉 Готово. Это реальные данные с рынка.")

    except Exception as e:
        print(f"❌ Ошибка при скачивании: {e}")

if __name__ == "__main__":
    fetch_real_funding_history()