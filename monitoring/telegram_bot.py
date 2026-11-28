"""
Модуль отправки уведомлений и отчётов в Telegram.
При первом запуске сам определяет твой CHAT_ID после того, как ты нажал Start в боте.
"""
import os
import requests
from dotenv import load_dotenv

load_dotenv()


def get_token() -> str:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise ValueError("Не найден TELEGRAM_BOT_TOKEN в файле .env")
    return token


def detect_chat_id(token: str):
    """Ищет твой личный chat_id по последнему сообщению боту."""
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    resp = requests.get(url, timeout=10).json()
    if not resp.get("ok"):
        print(f"❌ Ошибка Telegram API: {resp}")
        return None

    updates = resp.get("result", [])
    for item in reversed(updates):
        if "message" in item:
            return str(item["message"]["chat"]["id"])
        if "my_chat_member" in item:
            return str(item["my_chat_member"]["chat"]["id"])
    return None


def send_message(text: str, chat_id=None) -> bool:
    """Отправляет сообщение в Telegram с поддержкой HTML-разметки."""
    token = get_token()
    target_id = chat_id or os.getenv("TELEGRAM_CHAT_ID")
    if not target_id:
        raise ValueError("Не указан TELEGRAM_CHAT_ID в файле .env")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": target_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=10)
        data = resp.json()
        if data.get("ok"):
            print("✅ Сообщение успешно отправлено в Telegram.")
            return True
        print(f"❌ Ошибка отправки в Telegram: {data}")
        return False
    except Exception as e:
        print(f"❌ Сетевая ошибка Telegram: {e}")
        return False


if __name__ == "__main__":
    token = get_token()
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not chat_id:
        print("🔍 Ищем твой TELEGRAM_CHAT_ID...")
        chat_id = detect_chat_id(token)
        if not chat_id:
            print("❌ Бот тебя пока не видит.")
            print("👉 Открой своего бота в Telegram, нажми START (или напиши ему 'Привет') и запусти этот скрипт снова.")
            raise SystemExit(1)
        print(f"✅ Найден твой CHAT_ID: {chat_id}")
        print(f'👉 Добавь эту строку второй строчкой в файл .env:\nTELEGRAM_CHAT_ID="{chat_id}"')

    send_message(
        "<b>✅ Связь установлена!</b>\n"
        "Бот <code>crypto-algo-bot</code> подключён и готов к сборке торгового ядра v1.0.",
        chat_id=chat_id,
    )