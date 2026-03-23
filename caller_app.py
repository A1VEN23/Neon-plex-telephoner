# -*- coding: utf-8 -*-
"""
caller_app.py -- Streamlit-админка ИИ-звонаря "Виртуальный Офис".

Запуск:  streamlit run caller_app.py
"""

import time
import urllib.parse

import pandas as pd
import streamlit as st

from voice_logic import (
    make_call,
    get_call_details,
    list_calls,
    classify_interest,
    read_call_log,
    get_server_settings,
    update_server_settings,
    is_server_online,
)

# ---------------------------------------------------------------------------
# Конфиг страницы
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="ИИ-Звонарь -- Neon Plex",
    page_icon=":telephone_receiver:",
    layout="wide",
)

# ---------------------------------------------------------------------------
# Стили
# ---------------------------------------------------------------------------
st.markdown(
    """
    <style>
    .block-container {padding-top: 2rem;}
    .stButton>button {border-radius: 8px; font-weight: 600;}
    div[data-testid="stSidebar"] {background: #0e1117;}
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------
if "call_ids" not in st.session_state:
    st.session_state.call_ids = []

# ---------------------------------------------------------------------------
# Sidebar -- API-ключи
# ---------------------------------------------------------------------------
with st.sidebar:
    st.title("Настройки")
    st.caption("Ключи хранятся только в текущей сессии браузера.")

    vapi_key = st.text_input("Vapi API Key", type="password", key="vapi_key")
    groq_key = st.text_input("Groq API Key", type="password", key="groq_key")
    phone_number_id = st.text_input(
        "Vapi Phone Number ID",
        help="ID купленного номера в Vapi (Dashboard -> Phone Numbers)",
        key="phone_number_id",
    )

    st.divider()
    st.markdown(
        "**Бесплатные лимиты:**\n"
        "- Vapi -- $10 кредитов\n"
        "- Groq -- бесплатный tier (Llama-3-70b)\n"
    )

# ---------------------------------------------------------------------------
# Утилиты
# ---------------------------------------------------------------------------

def _keys_ok() -> bool:
    if not vapi_key or not groq_key:
        st.warning("Сначала введите API-ключи в боковой панели.")
        return False
    return True


def _format_phone(raw: str) -> str:
    """Нормализует номер в формат +7XXXXXXXXXX."""
    digits = "".join(c for c in raw if c.isdigit() or c == "+")
    if digits.startswith("8") and len(digits) == 11:
        digits = "+7" + digits[1:]
    if not digits.startswith("+"):
        digits = "+" + digits
    return digits


def _whatsapp_link(phone: str, text: str) -> str:
    """Генерирует ссылку wa.me с готовым текстом."""
    clean = phone.lstrip("+")
    encoded = urllib.parse.quote(text)
    return f"https://wa.me/{clean}?text={encoded}"


def _save_call_id(call_id: str, phone: str, name: str = ""):
    """Сохраняет call_id в session_state для отслеживания."""
    st.session_state.call_ids.append({
        "id": call_id,
        "phone": phone,
        "name": name,
    })


WHATSAPP_TEMPLATE = (
    "Здравствуйте! Это Алексей из Neon Plex\n\n"
    "Как и обещал, отправляю демо нашего ИИ-продавца.\n\n"
    "Демо: [ссылка]\n\n"
    "Напишите, если будут вопросы -- с удовольствием отвечу!"
)

# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

st.title("ИИ-Звонарь -- Виртуальный Офис")
st.caption("Исходящие + входящие звонки с ИИ-ассистентом | Vapi.ai + Groq (Llama-3-70b)")

tab_test, tab_mass, tab_inbound, tab_results = st.tabs(
    [":telephone_receiver: Тестовый звонок",
     ":clipboard: Массовый обзвон",
     ":inbox_tray: Входящая линия",
     ":bar_chart: Результаты"]
)

# ---- TAB 1: Тестовый звонок -------------------------------------------------
with tab_test:
    st.subheader("Тестовый звонок на свой номер")
    st.markdown("Введите номер -- ИИ позвонит вам, чтобы вы могли проверить качество.")

    col1, col2 = st.columns([3, 1])
    with col1:
        test_phone = st.text_input(
            "Номер телефона",
            placeholder="+7 999 123-45-67",
            key="test_phone",
        )
    with col2:
        test_name = st.text_input("Ваше имя (необяз.)", key="test_name")

    if st.button("ТЕСТОВЫЙ ЗВОНОК МНЕ", type="primary", use_container_width=True):
        if _keys_ok() and test_phone:
            phone = _format_phone(test_phone)
            with st.spinner("Запускаю звонок..."):
                result = make_call(
                    vapi_api_key=vapi_key,
                    groq_api_key=groq_key,
                    phone_number=phone,
                    customer_name=test_name or None,
                    phone_number_id=phone_number_id or None,
                )
            if result["status_code"] < 400:
                call_id = result["body"].get("id", "")
                _save_call_id(call_id, phone, test_name or "")
                st.success(f"Звонок запущен!  ID: `{call_id}`")
                st.info("Ожидайте входящий звонок в течение 10-30 секунд.")
            else:
                st.error(f"Ошибка Vapi ({result['status_code']})")
                st.json(result["body"])
        elif not test_phone:
            st.warning("Введите номер телефона.")

# ---- TAB 2: Массовый обзвон -------------------------------------------------
with tab_mass:
    st.subheader("Массовый обзвон по списку")

    if "contacts" not in st.session_state:
        st.session_state.contacts = pd.DataFrame(
            {"Номер телефона": [""], "Имя владельца": [""]}
        )

    st.markdown("Заполните таблицу вручную или загрузите CSV-файл.")

    uploaded = st.file_uploader("Загрузить CSV", type=["csv"], key="csv_upload")
    if uploaded is not None:
        try:
            df_up = pd.read_csv(uploaded)
            cols = df_up.columns.tolist()
            phone_col = next(
                (c for c in cols if "номер" in c.lower() or "phone" in c.lower()),
                cols[0],
            )
            name_col = next(
                (c for c in cols if "имя" in c.lower() or "name" in c.lower()),
                cols[1] if len(cols) > 1 else cols[0],
            )
            st.session_state.contacts = pd.DataFrame({
                "Номер телефона": df_up[phone_col].astype(str).tolist(),
                "Имя владельца": df_up[name_col].astype(str).tolist(),
            })
        except Exception as exc:
            st.error(f"Не удалось прочитать CSV: {exc}")

    edited_df = st.data_editor(
        st.session_state.contacts,
        num_rows="dynamic",
        use_container_width=True,
        key="contacts_editor",
    )
    st.session_state.contacts = edited_df

    if st.button("ЗАПУСТИТЬ ОБЗВОН", type="primary", use_container_width=True):
        if not _keys_ok():
            st.stop()

        valid_rows = edited_df[edited_df["Номер телефона"].str.strip().astype(bool)]
        if valid_rows.empty:
            st.warning("Таблица пуста -- добавьте хотя бы один номер.")
            st.stop()

        progress = st.progress(0, text="Запуск обзвона...")
        total = len(valid_rows)
        success = 0

        for i, (idx, row) in enumerate(valid_rows.iterrows()):
            phone = _format_phone(str(row["Номер телефона"]))
            name = str(row["Имя владельца"]).strip() or None

            res = make_call(
                vapi_api_key=vapi_key,
                groq_api_key=groq_key,
                phone_number=phone,
                customer_name=name,
                phone_number_id=phone_number_id or None,
            )
            if res["status_code"] < 400:
                success += 1
                cid = res["body"].get("id", "")
                if cid:
                    _save_call_id(cid, phone, name or "")

            progress.progress(
                (i + 1) / total,
                text=f"Звонок {i + 1}/{total} -- {phone}",
            )
            time.sleep(1.5)

        progress.empty()
        st.success(f"Обзвон завершён: {success}/{total} звонков запущено.")

# ---- TAB 3: Входящая линия ---------------------------------------------------
with tab_inbound:
    st.subheader("Входящая линия -- Виртуальный Офис")

    # --- Статус сервера ---
    server_online = is_server_online()
    if server_online:
        st.success("[OK] Сервер voice_server.py **запущен** (порт 8000)")
    else:
        st.error(
            "[!] Сервер voice_server.py **не запущен**. "
            "Запустите его командой:\n\n"
            "```\nuvicorn voice_server:app --host 0.0.0.0 --port 8000\n```"
        )

    st.divider()

    # --- Настройки входящих ---
    st.markdown("### Настройки входящей линии")

    settings = get_server_settings()
    is_offline = settings.get("_offline", False)

    col_tog, col_phone = st.columns([1, 2])
    with col_tog:
        inbound_on = st.toggle(
            "Принимать входящие",
            value=settings.get("inbound_enabled", False) if not is_offline else False,
            key="inbound_toggle",
            disabled=is_offline,
        )
    with col_phone:
        transfer_phone = st.text_input(
            "Номер для перевода звонка (Transfer Call)",
            value=settings.get("transfer_phone", ""),
            placeholder="+7 999 000-00-00",
            help="Если клиент попросит позвать человека -- звонок переведётся на этот номер",
            key="transfer_phone_input",
            disabled=is_offline,
        )

    if not is_offline:
        need_update = (
            inbound_on != settings.get("inbound_enabled")
            or transfer_phone != settings.get("transfer_phone", "")
        )
        if need_update:
            result = update_server_settings({
                "inbound_enabled": inbound_on,
                "transfer_phone": transfer_phone,
            })
            if "error" not in result:
                st.toast("Настройки сохранены!")
            else:
                st.warning("Не удалось сохранить настройки на сервере.")

    st.divider()

    # --- Инструкция по настройке Vapi ---
    with st.expander("Как настроить входящие в Vapi Dashboard"):
        st.markdown(
            """
**Шаг 1.** Запустите `voice_server.py` и пробросьте порт наружу:

```bash
uvicorn voice_server:app --host 0.0.0.0 --port 8000
ngrok http 8000
```

**Шаг 2.** Скопируйте URL из ngrok (например `https://xxxx.ngrok-free.app`).

**Шаг 3.** Откройте [Vapi Dashboard](https://dashboard.vapi.ai) -> **Phone Numbers**.

**Шаг 4.** Выберите ваш номер -> в поле **Server URL** вставьте:

```
https://xxxx.ngrok-free.app/inbound
```

**Шаг 5.** Сохраните. Теперь при звонке на ваш номер Vapi пришлёт POST на `/inbound`,
и наш сервер подключит ИИ-ассистента к разговору.

> **Для webhook-событий** (транскрипты, записи) в **Settings -> General -> Server URL** укажите:
> `https://xxxx.ngrok-free.app/webhook/vapi`
            """
        )

    st.divider()

    # --- Журнал входящих звонков ---
    st.markdown("### Журнал звонков")

    col_ref, col_filter = st.columns([1, 2])
    with col_ref:
        refresh_inbound = st.button("Обновить журнал", key="refresh_inbound")
    with col_filter:
        log_direction = st.radio(
            "Показать",
            ["Только входящие", "Только исходящие", "Все звонки"],
            horizontal=True,
            key="log_direction",
        )

    dir_map = {
        "Только входящие": "inbound",
        "Только исходящие": "outbound",
        "Все звонки": "",
    }
    log_entries = read_call_log(direction=dir_map[log_direction], limit=50)

    if not log_entries:
        st.info("Журнал пуст. Звонки появятся после первого входящего/исходящего вызова.")
    else:
        # Сводная таблица
        table_data = []
        for entry in log_entries:
            status = entry.get("status", "--")
            status_label = {
                "interested": "[+] interested",
                "not_interested": "[-] not_interested",
                "unclear": "[?] unclear",
                "ringing": "[~] ringing",
            }.get(status, status)

            dir_label = "IN" if entry.get("direction") == "inbound" else "OUT"

            table_data.append({
                "Время": entry.get("time", "--"),
                "Тип": dir_label,
                "Номер клиента": entry.get("phone", "--"),
                "Статус": status_label,
                "Транскрипция": (entry.get("transcript", "") or "")[:120],
            })

        st.dataframe(
            pd.DataFrame(table_data),
            use_container_width=True,
            hide_index=True,
        )

        # Подробности каждого звонка
        st.markdown("#### Подробности")
        for entry in log_entries:
            cid = entry.get("call_id", "???")
            phone = entry.get("phone", "")
            status = entry.get("status", "--")
            dir_label = "IN" if entry.get("direction") == "inbound" else "OUT"

            with st.expander(f"{dir_label} | {phone} | {entry.get('time', '')} | {status}"):
                if entry.get("transcript"):
                    st.text_area("Транскрипт", entry["transcript"], height=150, key=f"inb_tr_{cid}")
                if entry.get("summary"):
                    st.text_area("Саммари", entry["summary"], height=80, key=f"inb_sm_{cid}")
                if entry.get("recording_url"):
                    st.audio(entry["recording_url"])
                st.caption(f"ID: {cid} | Причина завершения: {entry.get('ended_reason', '--')}")

                # WhatsApp для заинтересованных
                if status == "interested" and phone:
                    wa_link = _whatsapp_link(
                        _format_phone(phone),
                        WHATSAPP_TEMPLATE,
                    )
                    st.link_button(
                        "Отправить демо в WhatsApp",
                        url=wa_link,
                        type="primary",
                    )

# ---- TAB 4: Результаты ------------------------------------------------------
with tab_results:
    st.subheader("Результаты звонков")

    if not vapi_key:
        st.warning("Введите Vapi API Key, чтобы загрузить результаты.")
    else:
        col_r1, col_r2 = st.columns([1, 3])
        with col_r1:
            refresh = st.button("Обновить результаты")
        with col_r2:
            source = st.radio(
                "Источник",
                ["Звонки этой сессии", "Все звонки из Vapi"],
                horizontal=True,
                key="result_source",
            )

        calls_data = []

        if refresh or st.session_state.call_ids:
            if source == "Звонки этой сессии":
                for entry in st.session_state.call_ids:
                    details = get_call_details(vapi_key, entry["id"])
                    details["_id"] = entry["id"]
                    details["_phone"] = entry["phone"]
                    details["_name"] = entry.get("name", "")
                    calls_data.append(details)
            else:
                raw_calls = list_calls(vapi_key, limit=25)
                for c in raw_calls:
                    cid = c.get("id", "")
                    transcript = c.get("transcript", "") or ""
                    calls_data.append({
                        "_id": cid,
                        "_phone": c.get("customer", {}).get("number", "--"),
                        "_name": "",
                        "call_status": c.get("status", "unknown"),
                        "transcript": transcript,
                        "summary": c.get("summary", "") or "",
                        "ended_reason": c.get("endedReason", "") or "",
                        "recording_url": c.get("recordingUrl", "") or "",
                        "interest": classify_interest(transcript) if c.get("status") == "ended" else "pending",
                    })

        if not calls_data:
            st.info("Пока нет звонков. Сделайте тестовый звонок или запустите обзвон, затем нажмите Обновить.")
        else:
            for data in calls_data:
                cid = data.get("_id", "???")
                phone = data.get("_phone", "")
                interest = data.get("interest", "pending")
                call_status = data.get("call_status", "unknown")

                status_label = {
                    "interested": "[+]",
                    "not_interested": "[-]",
                    "unclear": "[?]",
                    "pending": "[~]",
                }.get(interest, "[ ]")

                label = f"{status_label}  {phone}  --  {call_status}"
                if data.get("_name"):
                    label = f"{status_label}  {data['_name']} ({phone})  --  {call_status}"

                with st.expander(label):
                    if data.get("error"):
                        st.error(f"Ошибка: {data['error']}")
                        continue

                    st.markdown(f"**ID:** `{cid}`")
                    st.markdown(f"**Статус звонка:** {call_status} | **Интерес:** {interest}")
                    st.markdown(f"**Причина завершения:** {data.get('ended_reason') or '--'}")

                    if data.get("recording_url"):
                        st.audio(data["recording_url"])

                    if data.get("transcript"):
                        st.text_area("Транскрипт", data["transcript"], height=150, key=f"tr_{cid}")

                    if data.get("summary"):
                        st.text_area("Саммари", data["summary"], height=80, key=f"sm_{cid}")

                    # WhatsApp-кнопка для заинтересованных
                    if interest == "interested":
                        st.divider()
                        st.markdown("### Отправить демо в WhatsApp")

                        wa_phone = st.text_input(
                            "Номер для WhatsApp",
                            value=phone,
                            key=f"wa_phone_{cid}",
                        )
                        wa_text = st.text_area(
                            "Текст сообщения",
                            value=WHATSAPP_TEMPLATE,
                            height=120,
                            key=f"wa_text_{cid}",
                        )

                        if wa_phone:
                            link = _whatsapp_link(_format_phone(wa_phone), wa_text)
                            st.link_button(
                                "Отправить сообщение в 1 клик",
                                url=link,
                                type="primary",
                                use_container_width=True,
                            )

# ---------------------------------------------------------------------------
# Footer
# ---------------------------------------------------------------------------
st.divider()
st.caption("Neon Plex (c) 2026 | ИИ-Звонарь v2.0 -- Виртуальный Офис | Vapi.ai + Groq (Llama-3-70b)")
