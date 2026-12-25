# Automative Pixel

**[English](README.md) | [Русский](README_RU.md)**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-1C3C3C.svg)](https://github.com/langchain-ai/langgraph)
[![Grounding: Set--of--Marks](https://img.shields.io/badge/Grounding-Set--of--Marks-purple.svg)]()

Autonomous Android UI agent built with **LangGraph (Plan-and-Execute)**, **native Tool Calling (`ToolNode`)**, **Set-of-Marks (SoM)** visual grounding, and **ADB / `uiautomator2`**.

Given a high-level goal via CLI or Telegram, the agent plans subgoals, navigates apps, harvests candidate listings into deduplicated spatial memory, inspects truncated cards in batches, guards risky actions with human approval (`interrupt()`), and sends intermediate updates and a final comparative report.

---

## Demo (`v0.2.0`)

https://github.com/user-attachments/assets/11b4ebcf-d372-4807-a842-e83e17d44d04

Side-by-side recording (3x speed, live Android device via `scrcpy` + Telegram/logs): the agent receives an underspecified goal, pauses via `interrupt()` to ask a clarifying question, searches Ozon, inspects candidate cards in batches, compares options by price/performance (`₽/MHz`), scrolls back to the winner, adds it to the cart, and sends a comparative report.

---

## Architecture (`v0.2.0`)

```mermaid
flowchart TD
    A[Goal via CLI / Telegram] --> B[planner]
    B -->|ask_user| C[ask_planner_question / interrupt]
    C --> B
    B -->|run_worker| D[screen: ADB XML + Screenshot Pair]
    D --> E[llm: VLM + Native Tool Calling]
    E -->|tool call| F[guardrail L1]
    F -->|sensitive action: interrupt| U[UserGateway: Approve / Reject]
    U --> F
    F -->|allowed| G[tools: LangGraph ToolNode]
    G --> H[post_tool]
    H -->|next_step| D
    H -->|replan / stuck_replan| B
    B -->|is_finished| R[report]
```

**Core design choices:**
- **Dual-role graph (`planner` + `worker`)** — planner receives a clean raw screenshot (no SoM clutter) and decides subgoals, candidate quotas, winner selection, and clarifying questions; worker receives the annotated SoM screenshot + XML map and executes tool calls.
- **Native Tool Calling (`tools.py` + `ToolNode`)** — 12 LangGraph `@tool` actions (`click`, `click_vision`, `scroll`, `type_text`, `press_back`, `wait`, `launch_app`, `inspect_item`, `save_items`, `subgoal_done`, `notify_user`, `ask_user`) using `InjectedState`, `InjectedToolCallId`, and `Command` updates.
- **L1 Guardrails + `Human-in-the-Loop` (`guardrails.py`, `gateway.py`)** — deterministic checks for banking/payment packages and RU/EN high-risk action labels (including nearest-element lookup for `click_vision`). Pauses via LangGraph `interrupt()` and asks the active client (CLI menu or Telegram inline buttons) for `approve` / `reject`.
- **Transport-agnostic `UserGateway`** — same graph runs under `CLIGateway` (`main.py`) and `TelegramGateway` (`bot.py`) with mid-run user corrections (`user_inbox`) and `/stop`.
- **Dynamic safe scroll bounds (`device.py`)** — detects the main vertical `scrollable="true"` container and top horizontal sticky filter bars directly from the XML hierarchy, falling back to safe defaults if the window is too narrow.
- **Safe batch card inspection (`actions.py`)** — checks whether a click actually changed the screen before swiping/`press_back`, and aborts the rest of the batch if `press_back` fails to return to the original list.
- **Key rotation & reasoning control (`ai_client.py`)** — supports per-role reasoning effort (`none` / `low` / `medium` / `high`) and automatic API key rotation on quota/rate-limit errors.

---

## Evolution: `v0.1.0` → `v0.2.0`

The original single-agent `while`-loop prototype is preserved under the [`v0.1.0`](https://github.com/Fantasyyyc/automative-pixel/releases/tag/v0.1.0) release tag.

| Area | `v0.1.0` (Prototype) | `v0.2.0` (Current) |
| :--- | :--- | :--- |
| Control loop | Single `while`-loop (`agent.py`) | LangGraph `StateGraph` (`planner → screen → llm → guardrail → tools → post_tool → report`) |
| Actions | JSON-in-prompt + `if/elif` dispatcher | Native `@tool` + Pydantic schemas + `ToolNode` + `Command` |
| Vision input | Single annotated screenshot | Single capture `screenshot_pair()` (raw for planner, SoM for worker) |
| Safety | None | L1 `guardrails.py` + `interrupt()` / `Command(resume=...)` |
| User interaction | One-shot goal + final text | `notify_user`, `ask_user`, `ask_planner_question`, inline `Approve`/`Reject`, live corrections, `/stop` |
| Scrolling | Fixed `y = 0.25..0.72` | Dynamic bounds from XML `scrollable="true"` nodes with sticky-header offset & fallback |
| Batch inspection | Blind `press_back` on every ID | Screen-change check before swipe/back + return-to-list verification |
| Memory | Raw dict with duplicate/step bugs | Composite `norm_name + price` upsert, bidirectional `noprice` dedup, preserved `step_found`, explicit `Price:` line |

### Visual Grounding Improvement (Set-of-Marks)

<p align="center">
  <img src="assets/som_before_after.jpg" alt="Set-of-Marks Before vs After" width="760">
</p>

- **Before (`56` boxes):** opaque green squares placed dead-center covered text, prices, buttons, and icons, while `focusable="true"` pulled in non-clickable container noise.
- **After (`43` boxes):** outlined bounds with bold corner ID badges placed above the top-left edge, non-clickable `focusable`-only containers filtered out, and empty duplicate wrappers hidden — keeping every label and price legible for the VLM.

---

## Repository Structure

```text
automative-pixel/
├── actions.py       # Device action executors (click, type, scroll, safe batch inspect)
├── ai_client.py     # OpenAI-compatible VLM client (tool calling, reasoning control, key rotation)
├── bot.py           # TelegramGateway (inline Approve/Reject, mid-run inbox, /stop, /style)
├── config.py        # Runtime limits, timings, reasoning tiers, env configuration
├── device.py        # uiautomator2 wrapper, screenshot_pair(), dynamic scroll bounds
├── gateway.py       # UserGateway protocol, CLIGateway, run_with_gateway() interrupt loop
├── graph.py         # LangGraph StateGraph definition, nodes, routers, and CLI runner
├── guardrails.py    # Deterministic L1 safety checks (packages + RU/EN risky actions)
├── langgraph.json   # Config for `langgraph dev` graph visualization
├── main.py          # Interactive CLI entrypoint
├── parsing.py       # JSON parsing, coordinate extraction, fuzzy matching helpers
├── prompts.py       # Planner / Worker / Reporter system prompts & dynamic builders
├── start.bat        # Windows launcher (USB / Wi-Fi mDNS + CLI / Telegram selector)
├── tools.py         # Native LangGraph @tool definitions and memory merge logic
├── update_env.py    # Helper for writing Wi-Fi ADB target into .env
└── requirements.txt
```

---

## Getting Started

### Prerequisites
- Python **3.11+**
- Android device with **USB Debugging** or **Wireless Debugging** enabled
- `adb` installed and available in `PATH`

### Installation

```bash
git clone https://github.com/Fantasyyyc/automative-pixel.git
cd automative-pixel

python -m venv .venv
.\.venv\Scripts\activate  # Windows
pip install -r requirements.txt
```

### Configuration

Copy `.env.example` to `.env` and fill in your credentials:

```env
AGENT_API_KEYS=sk-key-1,sk-key-2
AGENT_BASE_URL=https://api.deepseek.com/v1
AGENT_MODEL_NAME=deepseek-flash

# Optional: Telegram bot mode
AGENT_TELEGRAM_TOKEN=your_bot_token
AGENT_TELEGRAM_USER_ID=your_telegram_user_id

# Optional: reasoning effort per role (none | low | medium | high)
# AGENT_ACTION_REASONING=low
# AGENT_PLANNER_REASONING=medium
# AGENT_REPORTER_REASONING=low
```

### Running

**Windows launcher (recommended):**
```powershell
.\start.bat
```
Choose **USB** or **Wi-Fi (mDNS auto-discovery + pairing)**, then choose **CLI (`main.py`)** or **Telegram Bot (`bot.py`)**.

**Direct launch:**
```powershell
.\.venv\Scripts\python.exe main.py     # Interactive CLI
.\.venv\Scripts\python.exe bot.py      # Telegram bot
.\.venv\Scripts\python.exe graph.py "Your goal here"
```

**Visualize the graph in LangGraph Studio:**
```powershell
.\.venv\Scripts\langgraph.exe dev
```

---

## Roadmap

- **`v0.3.0` — Conversational Supervisor, FastAPI & PostgreSQL (SQL):**
  - Two-layer architecture: chat orchestrator (`Supervisor`) on top of the Android execution graph
  - Async graph (`AsyncOpenAI`, `BaseDevice` abstraction)
  - **FastAPI** backend (`POST /tasks`, `/resume`, status streaming) + **PostgreSQL (SQL)** persistence (`AsyncPostgresSaver` for LangGraph checkpoints, relational tables for sessions, user limits, and free-form preferences replacing `InMemorySaver`)
- **`v0.4.0` — Optional L2 Guardrail & Benchmarks:**
  - Lightweight multilingual semantic guardrail check on top of L1
  - Reproducible task benchmarks comparing reasoning modes on accuracy, latency, and token cost
- **`v1.0.0` — Thin Android Client:**
  - Kotlin `AccessibilityService` + WebSocket transport (`WebSocketDevice`), removing the ADB requirement
