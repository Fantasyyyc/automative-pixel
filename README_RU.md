# Automative Pixel

**[English](README.md) | [Русский](README_RU.md)**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-1C3C3C.svg)](https://github.com/langchain-ai/langgraph)
[![Grounding: Set--of--Marks](https://img.shields.io/badge/Grounding-Set--of--Marks-purple.svg)]()

Автономный Android UI-агент на базе **LangGraph (Plan-and-Execute)**, **нативного Tool Calling (`ToolNode`)**, визуальной разметки **Set-of-Marks (SoM)** и **ADB / `uiautomator2`**.

Пользователь ставит задачу через CLI или Telegram — агент сам планирует подцели, открывает приложения, собирает карточки кандидатов в память с дедупликацией, раскрывает обрезанные карточки батчем, запрашивает подтверждение перед опасными действиями (`interrupt()`), присылает промежуточные сводки и итоговое сравнение.

---

## Демо (`v0.2.0`)

https://github.com/user-attachments/assets/22593389-62a6-45e6-a5aa-fddd090a5db4

Запись side-by-side (ускорение 3x, живой Android через `scrcpy` + Telegram/логи): агент получает размытую задачу, ставит граф на паузу через `interrupt()` и задаёт уточняющий вопрос, ищет товары в Ozon, батчем открывает карточки, сравнивает варианты по цена/производительность (`₽/МГц`), возвращается к победителю, добавляет его в корзину и присылает сравнительный отчёт.

---

## Архитектура (`v0.2.0`)

```mermaid
flowchart TD
    A[Задача из CLI / Telegram] --> B[planner]
    B -->|ask_user| C[ask_planner_question / interrupt]
    C --> B
    B -->|run_worker| D[screen: ADB XML + пара скриншотов]
    D --> E[llm: VLM + Native Tool Calling]
    E -->|tool call| F[guardrail L1]
    F -->|опасное действие: interrupt| U[UserGateway: Approve / Reject]
    U --> F
    F -->|разрешено| G[tools: LangGraph ToolNode]
    G --> H[post_tool]
    H -->|next_step| D
    H -->|replan / stuck_replan| B
    B -->|is_finished| R[report]
```

**Ключевые решения:**
- **Две роли в графе (`planner` + `worker`)** — планировщик получает чистый скриншот (без зелёных рамок SoM), ставит подцели, задаёт квоту кандидатов, выбирает победителя и может уточнить требования у пользователя; воркер получает размеченный SoM-скриншот + XML-карту и вызывает инструменты.
- **Нативный Tool Calling (`tools.py` + `ToolNode`)** — 12 инструментов LangGraph `@tool` (`click`, `click_vision`, `scroll`, `type_text`, `press_back`, `wait`, `launch_app`, `inspect_item`, `save_items`, `subgoal_done`, `notify_user`, `ask_user`) через `InjectedState`, `InjectedToolCallId` и `Command`.
- **L1 Guardrails + `Human-in-the-Loop` (`guardrails.py`, `gateway.py`)** — детерминированная проверка чувствительных пакетов (банки, платежи, установщики) и RU/EN паттернов опасных действий (включая поиск ближайшего элемента для `click_vision`). Ставит граф на паузу через `interrupt()` и запрашивает `approve` / `reject` у активного клиента (меню в CLI или inline-кнопки в Telegram).
- **Единый транспорт `UserGateway`** — один и тот же граф работает под `CLIGateway` (`main.py`) и `TelegramGateway` (`bot.py`) с живыми правками во время выполнения (`user_inbox`) и командой `/stop`.
- **Динамическая зона скролла (`device.py`)** — вычисляет безопасные границы вертикального свайпа прямо из XML-узлов `scrollable="true"` и сдвигает верх ниже закреплённой полоски фильтров; при слишком узком окне откатывается на безопасный дефолт.
- **Безопасный батч-осмотр карточек (`actions.py`)** — перед свайпом и `press_back` проверяет, реально ли открылась карточка, и прерывает остаток батча, если `press_back` не вернул обратно на список.
- **Ротация ключей и управление reasoning (`ai_client.py`)** — раздельный уровень reasoning для каждой роли (`none` / `low` / `medium` / `high`) и автоматическое переключение API-ключей при 429/ошибках квоты.

---

## Эволюция: `v0.1.0` → `v0.2.0`

Исходный прототип в одном `while`-цикле сохранён в релизе [`v0.1.0`](https://github.com/Fantasyyyc/automative-pixel/releases/tag/v0.1.0).

| Узел | `v0.1.0` (прототип) | `v0.2.0` (текущая версия) |
| :--- | :--- | :--- |
| Цикл управления | Один `while`-цикл (`agent.py`) | LangGraph `StateGraph` (`planner → screen → llm → guardrail → tools → post_tool → report`) |
| Действия | JSON в промпте + `if/elif` диспетчер | Нативные `@tool` + Pydantic-схемы + `ToolNode` + `Command` |
| Вход зрения | Один размеченный скриншот | Один снимок `screenshot_pair()` (чистый для planner, SoM для worker) |
| Безопасность | Отсутствует | L1 `guardrails.py` + `interrupt()` / `Command(resume=...)` |
| Общение с юзером | Только ввод задачи и итог | `notify_user`, `ask_user`, `ask_planner_question`, inline `Approve`/`Reject`, живые правки, `/stop` |
| Скролл | Фиксированные `y = 0.25..0.72` | Динамические границы из XML `scrollable="true"` с обходом шапки фильтров и фоллбэком |
| Осмотр карточек | Слепой `press_back` на каждый ID | Проверка смены экрана до свайпа/назад + проверка возврата в список |
| Память товаров | Сырой словарь с дублями | Композитный ключ `norm_name + price`, двусторонняя дедупликация `noprice`, сохранение `step_found`, явное поле `Price:` |

### Улучшение визуальной разметки (Set-of-Marks)

<p align="center">
  <img src="assets/som_before_after.jpg" alt="Set-of-Marks до и после" width="760">
</p>

- **До (`56` рамок):** непрозрачные зелёные квадраты по центру залепляли текст, цены, кнопки и иконки, а флаг `focusable="true"` притаскивал некликабельные контейнеры.
- **После (`43` рамки):** контуры элементов и жирные жёлтые бейджи над левым верхним углом, отфильтрован некликабельный `focusable`-мусор и скрыты пустые дублирующие обёртки — все подписи и цены остаются читаемыми для VLM.

---

## Структура репозитория

```text
automative-pixel/
├── actions.py       # Исполнители действий на устройстве (click, type, scroll, safe batch inspect)
├── ai_client.py     # OpenAI-совместимый VLM-клиент (tool calling, reasoning, ротация ключей)
├── bot.py           # TelegramGateway (inline Approve/Reject, user_inbox, /stop, /style)
├── config.py        # Лимиты, тайминги, уровни reasoning и чтение .env
├── device.py        # Обёртка uiautomator2, screenshot_pair(), динамические границы скролла
├── gateway.py       # Протокол UserGateway, CLIGateway, цикл run_with_gateway()
├── graph.py         # LangGraph StateGraph: узлы, роутеры и запуск из CLI
├── guardrails.py    # Детерминированные L1-проверки (пакеты + RU/EN опасные действия)
├── langgraph.json   # Конфиг для визуализации графа в `langgraph dev`
├── main.py          # Интерактивный CLI-запуск
├── parsing.py       # Парсинг JSON, координат и нечёткое сопоставление текста
├── prompts.py       # Системные промпты Planner / Worker / Reporter
├── start.bat        # Лаунчер для Windows (выбор USB / Wi-Fi mDNS и CLI / Telegram)
├── tools.py         # Нативные @tool функции и слияние памяти товаров
├── update_env.py    # Хелпер записи Wi-Fi ADB адреса в .env
└── requirements.txt
```

---

## Быстрый старт

### Требования
- Python **3.11+**
- Android-устройство с включённым **USB Debugging** или **Wireless Debugging**
- Установленный `adb` в `PATH`

### Установка

```bash
git clone https://github.com/Fantasyyyc/automative-pixel.git
cd automative-pixel

python -m venv .venv
.\.venv\Scripts\activate  # Windows
pip install -r requirements.txt
```

### Настройка

Скопируйте `.env.example` в `.env` и заполните ключи:

```env
AGENT_API_KEYS=sk-key-1,sk-key-2
AGENT_BASE_URL=https://api.deepseek.com/v1
AGENT_MODEL_NAME=deepseek-flash

# Опционально: Telegram-бот
AGENT_TELEGRAM_TOKEN=your_bot_token
AGENT_TELEGRAM_USER_ID=your_telegram_user_id

# Опционально: уровень reasoning для ролей (none | low | medium | high)
# AGENT_ACTION_REASONING=low
# AGENT_PLANNER_REASONING=medium
# AGENT_REPORTER_REASONING=low
```

### Запуск

**Через лаунчер (Windows, рекомендуется):**
```powershell
.\start.bat
```
Выберите **USB** или **Wi-Fi (автопоиск mDNS + сопряжение)**, затем **CLI (`main.py`)** или **Telegram Bot (`bot.py`)**.

**Напрямую:**
```powershell
.\.venv\Scripts\python.exe main.py     # Интерактивный CLI
.\.venv\Scripts\python.exe bot.py      # Telegram-бот
.\.venv\Scripts\python.exe graph.py "Ваша задача"
```

**Визуализация графа в LangGraph Studio:**
```powershell
.\.venv\Scripts\langgraph.exe dev
```

---

## Дорожная карта

- **`v0.3.0` — Диалоговый Supervisor, FastAPI и PostgreSQL (SQL):**
  - Двухслойная архитектура: чат-оркестратор (`Supervisor`) поверх Android-графа
  - Перевод графа на `async` (`AsyncOpenAI`, абстракция `BaseDevice`)
  - **FastAPI**-бэкенд (`POST /tasks`, `/resume`, стриминг статусов) + **PostgreSQL (SQL)** (`AsyncPostgresSaver` для чекпоинтов графа, реляционные таблицы сессий, лимитов и предпочтений пользователя вместо `InMemorySaver`)
- **`v0.4.0` — Опциональный L2 Guardrail и бенчмарки:**
  - Лёгкий мультиязычный семантический классификатор поверх L1
  - Воспроизводимые бенчмарки режимов reasoning по точности, задержке и стоимости токенов
- **`v1.0.0` — Тонкий Android-клиент:**
  - Kotlin `AccessibilityService` + WebSocket (`WebSocketDevice`) без необходимости в ADB
