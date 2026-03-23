"""
voice_server.py — FastAPI-сервер «Виртуальный Офис».

• POST /inbound        — Vapi вызывает при входящем звонке, возвращает assistant config
• POST /webhook/vapi   — Vapi шлёт события (end-of-call-report и др.)
• GET  /log            — журнал звонков (читает Streamlit)
• GET  /settings       — текущие настройки
• POST /settings       — обновить настройки (toggle inbound и др.)

Запуск:
    uvicorn voice_server:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# ---------------------------------------------------------------------------
# Пути к файлам-хранилищам (JSON)
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
LOG_FILE = BASE_DIR / "call_log.json"
SETTINGS_FILE = BASE_DIR / "server_settings.json"

# ---------------------------------------------------------------------------
# Логгер
# ---------------------------------------------------------------------------
logger = logging.getLogger("voice_server")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
)

# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(title="Neon Plex — Virtual Office Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Утилиты для JSON-хранилищ
# ---------------------------------------------------------------------------
MSK = timedelta(hours=3)


def _now_msk() -> str:
    return datetime.now(timezone(MSK)).strftime("%Y-%m-%d %H:%M:%S")


def _read_json(path: Path, default: Any = None) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default if default is not None else []


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _append_log(entry: Dict[str, Any]) -> None:
    """Добавляет запись в журнал звонков."""
    log = _read_json(LOG_FILE, [])
    log.insert(0, entry)  # новые — сверху
    # Храним максимум 500 записей
    _write_json(LOG_FILE, log[:500])


def _get_settings() -> Dict[str, Any]:
    defaults = {
        "inbound_enabled": True,
        "transfer_phone": "",
        "groq_api_key": "",
    }
    saved = _read_json(SETTINGS_FILE, {})
    defaults.update(saved)
    return defaults


def _save_settings(data: Dict[str, Any]) -> None:
    current = _get_settings()
    current.update(data)
    _write_json(SETTINGS_FILE, current)


# ---------------------------------------------------------------------------
# Промпты
# ---------------------------------------------------------------------------

INBOUND_SYSTEM_PROMPT = (
    "Ты принимаешь входящий звонок в компанию Neon Code. "
    "Ты -- персональный ассистент компании. "
    "Говори коротко (1-2 предложения), живым разговорным языком, без канцеляризмов. "
    "Твоя задача:\n"
    "1. Приветствовать клиента и узнать, чем можешь помочь.\n"
    "2. Ответить на базовые вопросы об услугах и ценах:\n"
    "   - Мы создаём ИИ-продавцов для бизнеса (обработка входящих/исходящих звонков).\n"
    "   - Стоимость: от 15 000 руб/мес за базовый тариф, есть бесплатное демо.\n"
    "   - Подключение занимает 1-2 дня.\n"
    "3. Если клиент заинтересован -- предложить записать его на демо (спросить имя, "
    "удобное время, и номер WhatsApp для отправки деталей).\n"
    "4. Если клиент агрессивен, недоволен или просит позвать человека / главного / "
    "менеджера / руководителя -- НЕМЕДЛЕННО вызови функцию transferCall.\n"
    "Никогда не говори, что ты ИИ или бот. Представляйся как ассистент компании Neon Code."
)

INBOUND_FIRST_MESSAGE = (
    "Здравствуйте! Компания Neon Code, ассистент на связи. Чем могу помочь?"
)

OUTBOUND_SYSTEM_PROMPT = (
    "Ты — менеджер по развитию компании Neon Plex. "
    "Говори коротко (1-2 предложения за раз), делай естественные паузы, "
    "используй живую разговорную речь, избегай канцеляризмов. "
    "Цель звонка: узнать, нужен ли собеседнику ИИ-продавец для обработки "
    "входящих/исходящих звонков, и при интересе предложить отправить демо "
    "в WhatsApp. Если человек не заинтересован — вежливо попрощайся. "
    "Никогда не говори, что ты ИИ или бот."
)


# ---------------------------------------------------------------------------
# Конфиг ассистента для входящих
# ---------------------------------------------------------------------------

def _build_inbound_assistant(settings: Dict[str, Any]) -> Dict[str, Any]:
    """Конфиг ассистента для входящих звонков с Transfer Call."""
    transfer_phone = settings.get("transfer_phone", "")

    # Функция transferCall — Vapi встроенная
    functions = []
    if transfer_phone:
        functions.append({
            "name": "transferCall",
            "description": (
                "Перевести звонок на живого менеджера. Вызывай, когда клиент "
                "просит позвать человека, главного, менеджера, руководителя, "
                "или если клиент агрессивен/недоволен."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "destination": {
                        "type": "string",
                        "description": "Номер телефона для перевода",
                    }
                },
                "required": ["destination"],
            },
        })

    assistant: Dict[str, Any] = {
        "model": {
            "provider": "groq",
            "model": "llama3-70b-8192",
            "messages": [
                {"role": "system", "content": INBOUND_SYSTEM_PROMPT}
            ],
            "temperature": 0.6,
            "maxTokens": 300,
        },
        "voice": {
            "provider": "11labs",
            "voiceId": "ErXwobaYiN019PkySvjV",
        },
        "firstMessage": INBOUND_FIRST_MESSAGE,
        "endCallFunctionEnabled": True,
        "recordingEnabled": True,
        "silenceTimeoutSeconds": 30,
        "maxDurationSeconds": 300,
        "backgroundSound": "off",
        "name": "Neon Plex Inbound Assistant",
    }

    if functions:
        assistant["model"]["functions"] = functions
        # Говорим модели, куда переводить
        assistant["model"]["messages"][0]["content"] += (
            f"\n\nКогда вызываешь transferCall, передавай destination = \"{transfer_phone}\"."
        )

    # Vapi serverUrl для получения функций — не нужен, т.к. transferCall встроен
    if transfer_phone:
        assistant["forwardingPhoneNumber"] = transfer_phone

    return assistant


# ===========================================================================
#                           ENDPOINTS
# ===========================================================================

# ---------------------------------------------------------------------------
# 1. POST /inbound — Vapi вызывает при входящем звонке
# ---------------------------------------------------------------------------
@app.post("/inbound")
async def handle_inbound(request: Request):
    """
    Vapi шлёт POST на этот URL при входящем звонке.
    Мы возвращаем конфиг ассистента, которого Vapi подключит к звонку.
    """
    body = await request.json()
    message = body.get("message", {})
    msg_type = message.get("type", "")

    logger.info("POST /inbound  type=%s", msg_type)

    settings = _get_settings()

    # Если входящие выключены — сбрасываем звонок
    if not settings.get("inbound_enabled", True):
        logger.info("Входящие отключены — hangup")
        return JSONResponse({"error": "Inbound disabled"}, status_code=403)

    # assistant-request — Vapi просит конфиг ассистента
    if msg_type == "assistant-request":
        customer = message.get("call", {}).get("customer", {})
        caller_number = customer.get("number", "unknown")
        logger.info("Входящий звонок от %s", caller_number)

        # Записываем в лог
        _append_log({
            "time": _now_msk(),
            "direction": "inbound",
            "phone": caller_number,
            "status": "ringing",
            "transcript": "",
            "call_id": message.get("call", {}).get("id", ""),
        })

        assistant = _build_inbound_assistant(settings)
        return JSONResponse({"assistant": assistant})

    # function-call — модель вызвала transferCall
    if msg_type == "function-call":
        fn = message.get("functionCall", {})
        fn_name = fn.get("name", "")
        logger.info("Function call: %s", fn_name)

        if fn_name == "transferCall":
            dest = fn.get("parameters", {}).get(
                "destination",
                settings.get("transfer_phone", ""),
            )
            logger.info("Перевод звонка на %s", dest)
            return JSONResponse({
                "result": f"Перевожу звонок на {dest}. Пожалуйста, оставайтесь на линии."
            })

    # end-of-call-report
    if msg_type == "end-of-call-report":
        _handle_end_of_call(message)
        return JSONResponse({"ok": True})

    # Любой другой тип — OK
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------------------
# 2. POST /webhook/vapi — универсальный webhook для ВСЕХ звонков
# ---------------------------------------------------------------------------
@app.post("/webhook/vapi")
async def vapi_webhook(request: Request):
    """Обрабатывает webhook-события от Vapi (для outbound и inbound)."""
    body = await request.json()
    message = body.get("message", {})
    msg_type = message.get("type", "")
    call_id = message.get("call", {}).get("id", "")

    logger.info("Webhook [%s] call=%s", msg_type, call_id)

    if msg_type == "end-of-call-report":
        _handle_end_of_call(message)

    return JSONResponse({"ok": True})


def _handle_end_of_call(message: Dict[str, Any]) -> None:
    """Обрабатывает end-of-call-report — обновляет лог."""
    call_id = message.get("call", {}).get("id", "")
    transcript = message.get("transcript", "") or ""
    summary = message.get("summary", "") or ""
    ended_reason = message.get("endedReason", "") or ""
    recording_url = message.get("recordingUrl", "") or ""
    caller = message.get("call", {}).get("customer", {}).get("number", "")
    call_type = message.get("call", {}).get("type", "")
    direction = "inbound" if call_type == "inboundPhoneCall" else "outbound"

    # Классификация
    interest = _classify(transcript)

    # Пытаемся обновить существующую запись в логе
    log = _read_json(LOG_FILE, [])
    updated = False
    for entry in log:
        if entry.get("call_id") == call_id:
            entry["status"] = interest
            entry["transcript"] = transcript
            entry["summary"] = summary
            entry["ended_reason"] = ended_reason
            entry["recording_url"] = recording_url
            updated = True
            break

    if not updated:
        log.insert(0, {
            "time": _now_msk(),
            "direction": direction,
            "phone": caller,
            "status": interest,
            "transcript": transcript,
            "summary": summary,
            "ended_reason": ended_reason,
            "recording_url": recording_url,
            "call_id": call_id,
        })

    _write_json(LOG_FILE, log[:500])
    logger.info("Звонок %s завершён → %s", call_id, interest)


# ---------------------------------------------------------------------------
# 3. GET /log — журнал звонков
# ---------------------------------------------------------------------------
@app.get("/log")
async def get_call_log(direction: str = "", limit: int = 50):
    """
    Возвращает журнал звонков.
    ?direction=inbound|outbound  — фильтр по направлению
    ?limit=50                    — лимит записей
    """
    log = _read_json(LOG_FILE, [])
    if direction:
        log = [e for e in log if e.get("direction") == direction]
    return log[:limit]


# ---------------------------------------------------------------------------
# 4. GET/POST /settings — настройки сервера
# ---------------------------------------------------------------------------
@app.get("/settings")
async def get_settings():
    return _get_settings()


@app.post("/settings")
async def update_settings(request: Request):
    body = await request.json()
    _save_settings(body)
    logger.info("Настройки обновлены: %s", body)
    return _get_settings()


# ---------------------------------------------------------------------------
# 5. Health check
# ---------------------------------------------------------------------------
@app.get("/")
async def health():
    settings = _get_settings()
    return {
        "service": "Neon Plex Virtual Office",
        "status": "running",
        "inbound_enabled": settings.get("inbound_enabled", True),
    }


# ---------------------------------------------------------------------------
# Классификация
# ---------------------------------------------------------------------------
_POS = [
    "интересно", "расскажите", "давайте", "хочу", "покажите",
    "отправьте", "да", "конечно", "подробнее", "демо",
    "попробовать", "сколько стоит", "whatsapp", "вотсап", "запишите",
]
_NEG = [
    "не интересно", "не нужно", "нет спасибо", "нет, спасибо",
    "не надо", "не звоните", "до свидания",
]


def _classify(transcript: str) -> str:
    text = transcript.lower()
    neg = any(s in text for s in _NEG)
    pos = any(s in text for s in _POS)
    if neg and not pos:
        return "not_interested"
    if pos:
        return "interested"
    return "unclear"
