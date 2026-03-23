"""
voice_logic.py — модуль логики ИИ-звонаря «Виртуальный Офис».

• Создаёт ассистента и запускает исходящий звонок через Vapi API
• Получает статус / транскрипт звонка через Vapi GET /call/:id
• Читает журнал входящих/исходящих из call_log.json (пишет voice_server.py)
• Управляет настройками серверной части (toggle inbound, transfer phone)
• Использует Groq (Llama-3-70b) как LLM-провайдер (бесплатный tier)
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

# ---------------------------------------------------------------------------
# Настройки
# ---------------------------------------------------------------------------
VAPI_BASE_URL = "https://api.vapi.ai"
SERVER_BASE_URL = "http://127.0.0.1:8000"

BASE_DIR = Path(__file__).resolve().parent
LOG_FILE = BASE_DIR / "call_log.json"

OUTBOUND_SYSTEM_PROMPT = (
    "Ты — менеджер по развитию компании Neon Plex. "
    "Говори коротко (1-2 предложения за раз), делай естественные паузы, "
    "используй живую разговорную речь, избегай канцеляризмов. "
    "Цель звонка: узнать, нужен ли собеседнику ИИ-продавец для обработки "
    "входящих/исходящих звонков, и при интересе предложить отправить демо "
    "в WhatsApp. Если человек не заинтересован — вежливо попрощайся. "
    "Никогда не говори, что ты ИИ или бот."
)

OUTBOUND_FIRST_MESSAGE = (
    "Добрый день! Меня зовут Алексей, компания Neon Plex. "
    "Удобно сейчас буквально минуту поговорить?"
)

logger = logging.getLogger("voice_logic")
logging.basicConfig(level=logging.INFO)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _headers(vapi_api_key: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {vapi_api_key}",
        "Content-Type": "application/json",
    }


def build_assistant_config(groq_api_key: str) -> Dict[str, Any]:
    """Возвращает конфиг outbound-ассистента Vapi с Groq-провайдером."""
    return {
        "model": {
            "provider": "groq",
            "model": "llama3-70b-8192",
            "messages": [
                {"role": "system", "content": OUTBOUND_SYSTEM_PROMPT}
            ],
            "temperature": 0.7,
            "maxTokens": 250,
        },
        "voice": {
            "provider": "11labs",
            "voiceId": "ErXwobaYiN019PkySvjV",  # Antoni — мужской голос
        },
        "firstMessage": OUTBOUND_FIRST_MESSAGE,
        "endCallFunctionEnabled": True,
        "recordingEnabled": True,
        "silenceTimeoutSeconds": 30,
        "maxDurationSeconds": 120,
        "backgroundSound": "off",
        "name": "Neon Plex AI Caller",
    }


# ---------------------------------------------------------------------------
# Создание исходящего звонка
# ---------------------------------------------------------------------------

def make_call(
    vapi_api_key: str,
    groq_api_key: str,
    phone_number: str,
    customer_name: Optional[str] = None,
    phone_number_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Инициирует исходящий звонок через Vapi.

    Args:
        vapi_api_key:    API-ключ Vapi
        groq_api_key:    API-ключ Groq (передаётся в конфиг модели)
        phone_number:    Номер телефона в формате +7XXXXXXXXXX
        customer_name:   Имя клиента (необязательно)
        phone_number_id: ID купленного номера в Vapi (необязательно)
    """
    assistant_config = build_assistant_config(groq_api_key)

    # Если есть имя — персонализируем первое сообщение
    if customer_name:
        assistant_config["firstMessage"] = (
            f"Добрый день, {customer_name}! Меня зовут Алексей, компания Neon Plex. "
            f"Удобно сейчас буквально минуту поговорить?"
        )

    payload: Dict[str, Any] = {
        "assistant": assistant_config,
        "customer": {
            "number": phone_number,
        },
    }

    # Если указан ID номера Vapi — используем его как caller-id
    if phone_number_id:
        payload["phoneNumberId"] = phone_number_id

    logger.info("Запуск звонка на %s …", phone_number)

    try:
        resp = requests.post(
            f"{VAPI_BASE_URL}/call/phone",
            headers=_headers(vapi_api_key),
            json=payload,
            timeout=30,
        )
        data = resp.json()
    except Exception as exc:
        logger.error("Ошибка запроса к Vapi: %s", exc)
        return {"status_code": 500, "body": {"error": str(exc)}}

    if resp.status_code >= 400:
        logger.error("Vapi error %s: %s", resp.status_code, resp.text)
    else:
        logger.info("Звонок создан: %s", data.get("id", ""))

    return {"status_code": resp.status_code, "body": data}


# ---------------------------------------------------------------------------
# Получение статуса звонка через Vapi API
# ---------------------------------------------------------------------------

def get_call_details(vapi_api_key: str, call_id: str) -> Dict[str, Any]:
    """
    Запрашивает детали звонка по его ID через GET /call/:id.
    Возвращает dict с полями: call_status, transcript, summary, ended_reason,
    recording_url, interest.
    """
    try:
        resp = requests.get(
            f"{VAPI_BASE_URL}/call/{call_id}",
            headers=_headers(vapi_api_key),
            timeout=15,
        )
        if resp.status_code >= 400:
            return {"error": f"HTTP {resp.status_code}", "raw": resp.text}
        data = resp.json()
    except Exception as exc:
        return {"error": str(exc)}

    transcript = data.get("transcript", "") or ""
    summary = data.get("summary", "") or ""
    recording_url = data.get("recordingUrl", "") or ""
    ended_reason = data.get("endedReason", "") or ""
    call_status = data.get("status", "unknown")

    return {
        "call_status": call_status,
        "transcript": transcript,
        "summary": summary,
        "ended_reason": ended_reason,
        "recording_url": recording_url,
        "interest": classify_interest(transcript) if call_status == "ended" else "pending",
    }


def list_calls(vapi_api_key: str, limit: int = 25) -> List[Dict[str, Any]]:
    """Возвращает последние звонки из Vapi."""
    try:
        resp = requests.get(
            f"{VAPI_BASE_URL}/call",
            headers=_headers(vapi_api_key),
            params={"limit": limit},
            timeout=15,
        )
        if resp.status_code >= 400:
            return []
        return resp.json()
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Журнал звонков (из call_log.json, пишется voice_server.py)
# ---------------------------------------------------------------------------

def read_call_log(direction: str = "", limit: int = 50) -> List[Dict[str, Any]]:
    """
    Читает журнал звонков из локального JSON-файла.
    direction: 'inbound' | 'outbound' | '' (все)
    """
    if not LOG_FILE.exists():
        return []
    try:
        log = json.loads(LOG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    if direction:
        log = [e for e in log if e.get("direction") == direction]
    return log[:limit]


# ---------------------------------------------------------------------------
# Настройки сервера (через HTTP к voice_server.py)
# ---------------------------------------------------------------------------

def get_server_settings() -> Dict[str, Any]:
    """Получает настройки с voice_server."""
    try:
        resp = requests.get(f"{SERVER_BASE_URL}/settings", timeout=5)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    return {"inbound_enabled": False, "transfer_phone": "", "groq_api_key": "", "_offline": True}


def update_server_settings(data: Dict[str, Any]) -> Dict[str, Any]:
    """Обновляет настройки на voice_server."""
    try:
        resp = requests.post(
            f"{SERVER_BASE_URL}/settings",
            json=data,
            timeout=5,
        )
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    return {"error": "Server unavailable"}


def is_server_online() -> bool:
    """Проверяет, запущен ли voice_server."""
    try:
        resp = requests.get(f"{SERVER_BASE_URL}/", timeout=3)
        return resp.status_code == 200
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Классификация интереса по транскрипту
# ---------------------------------------------------------------------------

_POSITIVE_SIGNALS = [
    "интересно", "расскажите", "давайте", "хочу", "покажите",
    "отправьте", "да", "конечно", "подробнее", "демо",
    "попробовать", "сколько стоит", "whatsapp", "вотсап", "запишите",
]

_NEGATIVE_SIGNALS = [
    "не интересно", "не нужно", "нет спасибо", "нет, спасибо",
    "не надо", "не звоните", "до свидания",
]


def classify_interest(transcript: str) -> str:
    """Возвращает 'interested' / 'not_interested' / 'unclear'."""
    text = transcript.lower()
    neg = any(s in text for s in _NEGATIVE_SIGNALS)
    pos = any(s in text for s in _POSITIVE_SIGNALS)
    if neg and not pos:
        return "not_interested"
    if pos:
        return "interested"
    return "unclear"
