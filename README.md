# Automative Pixel (v1 Baseline)

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Architecture: VLM + ADB](https://img.shields.io/badge/Architecture-VLM%20%2B%20ADB-orange.svg)]()
[![Grounding: Set--of--Marks](https://img.shields.io/badge/Grounding-Set--of--Marks-purple.svg)]()

An autonomous, multi-step **Vision-Language Mobile Agent** designed for Android GUI navigation, deep data harvesting, and multi-criteria product selection using **VLM visual grounding (Set-of-Marks)**, **XML accessibility trees**, and **ADB automation**.

Built from first principles without heavy agentic frameworks, featuring custom spatial memory, trap detection, batched spec inspection, and resilient multi-key API rotation.

---

## 🎬 Autonomous Execution Demo

<!-- DEMO VIDEO PLACEHOLDER -->
<div align="center">
  <a href="YOUR_VIDEO_LINK_HERE">
    <img src="https://via.placeholder.com/1200x675.png?text=Click+to+Watch+Autonomous+Ozon+DDR5+Search+%26+Harvesting+Demo+(scrcpy)" alt="Automative Pixel Demo Video" width="850">
  </a>
  <p><em>Demo: Agent independently launches Ozon, performs search, handles UI banners, scrolls, batches item inspections, and selects the optimal item based on price/specs constraints.</em></p>
</div>
<!-- /DEMO VIDEO PLACEHOLDER -->

---

## ⚡ Key Architectural Highlights

* **Hybrid Visual-Semantic Grounding**: Merges visual **Set-of-Marks (SoM)** numbered overlays on compressed screenshots with pruned **XML hierarchy trees**, ensuring both visual contextual awareness and precise text resolution.
* **Anti-Greedy Two-Phase Gate**: Enforces a strict two-phase state machine (`Phase 1: Exploration & Harvest` $\rightarrow$ `Phase 2: Selection & Decision`). The agent is mathematically constrained from picking the first match until the search boundary or target candidate quota ($N$) is satisfied.
* **Batched Item Inspection (`inspect_item`)**: Overcomes mobile card truncation by opening multiple cards, harvesting expanded specs via relative swipes, and returning to the list in a single turn—reducing LLM step consumption by ~70%.
* **Trap Detection & Blacklisting**: Automatically detects dead-end UI clicks (e.g., promotional popups or unhandled overlays) when an action is immediately followed by a `back` event, permanently blacklisting the element ID (`AVOID_TRAP`).
* **Spatial Memory & Deduplication**: Maintains persistent spatial candidate tracking with relative scroll distance counters and normalized text deduplication across dynamic view recycling.
* **Fail-Safe Multi-Key Rotation**: Built-in client-side key pool management with proactive per-request load balancing, automatic failover on 429/quota limits, and session-wide dead-key isolation.

---

## 🧠 System Architecture

```mermaid
flowchart TD
    A[Android Device via ADB] -->|Capture Screenshot & XML Hierarchy| B[Device & UI Parser]
    B -->|Generate SoM Overlay & Clean XML Map| C[Prompt Builder]
    C -->|Dynamic Prompt + Base64 Screenshot| D[VLM Action Agent]
    D -->|Strict JSON Decision| E{Phase 1 or Phase 2?}
    E -->|Phase 1: Harvest & Explore| F[Action Dispatcher]
    E -->|Phase 2: Goal Satisfied| G[Strategic Reporter Agent]
    F -->|click / scroll / type / inspect_item / back| A
    G -->|Final Comparative Verdict| H[Device Notification / Telegram Bot]
```

---

## 📁 Repository Structure

```text
automative-pixel/
├── actions.py         # Concrete device action executors (click, type, scroll, batch inspect)
├── agent.py           # Core perception-action loop and spatial memory management
├── ai_client.py       # OpenAI-compatible VLM client with multi-key failover & rotation
├── bot.py             # Asynchronous Telegram bridge with thread-safe execution
├── config.py          # Centralized configuration, timeouts, coordinates, and loggers
├── device.py          # uiautomator2 wrapper, coordinate transforms & SoM drawer
├── main.py            # Interactive CLI entrypoint
├── parsing.py         # Pure parsing utilities: JSON extraction, fuzzy matching, coords
├── prompts.py         # System prompt protocol and dynamic prompt templates
├── requirements.txt   # Core project dependencies
└── .env.example       # Environment configuration template
```

---

## 🚀 Getting Started

### Prerequisites
1. **Android Device or Emulator** with **USB Debugging** enabled.
2. **ADB installed** and accessible in system `PATH`.
3. **Python 3.10+**.

### 1. Installation

Clone the repository and set up a clean virtual environment:

```bash
git clone https://github.com/your-username/automative-pixel.git
cd automative-pixel

python -m venv .venv

# On Windows:
.\.venv\Scripts\activate
# On Linux/macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Configuration

Create your `.env` file from the provided template:

```bash
cp .env.example .env
```

Configure your environment variables in `.env`:

```env
# Required: OpenAI or OpenAI-compatible VLM endpoint
AGENT_BASE_URL="https://api.openai.com/v1"
AGENT_MODEL_NAME="gpt-4o"
AGENT_API_KEYS="sk-key1,sk-key2,sk-key3"

# Optional: Wi-Fi connection (defaults to USB if omitted)
# AGENT_CONNECTION_TYPE="wifi"
# AGENT_WIFI_TARGET="192.168.1.100"

# Optional: Telegram bot execution
AGENT_TELEGRAM_TOKEN="your_bot_token"
AGENT_TELEGRAM_USER_ID="your_telegram_id"
```

---

## 💻 Running the Agent

### CLI Mode
Connect your device via USB (or Wi-Fi ADB) and launch the interactive terminal:

```bash
python main.py
```
Enter your high-level goal when prompted:
```text
[Goal] > Find the best DDR5 32GB RAM kit on Ozon under 12000 RUB, compare candidates, and add the winner to cart.
```

### Telegram Bot Mode (Optional)
Run the agent in background daemon mode with asynchronous Telegram controls:

```bash
python bot.py
```
* Send `/style <tone>` to customize the final reporter's summary persona.
* Send plain text to dispatch a new goal to the phone.

---

## 🛡️ Robustness & Edge-Case Handling

| Challenge | Mechanism in this Implementation |
| :--- | :--- |
| **Hallucinated Coordinates** | Strict relative normalization (`0..1`), XML-backed fallback resolution (`resolve_element_id`). |
| **Premature Winner Selection** | JSON field order enforcement (`state_evaluation` generated *before* `action`) and gating rules. |
| **Dynamic View Recycling** | Spatial memory stores normalized text signatures rather than volatile UI element indices. |
| **Transient API Failures** | Automatic key rotation with retryable error classification (`429`, `timeout`, `quota`). |
| **Infinite Navigation Loops** | Trap detection blacklists recurring dead-end target elements into `failed_targets`. |

---

## 🔮 Evolution & Roadmap (v2 Transition)

This repository serves as the **standalone baseline core (v1)**. The next iteration transitions this engine into a distributed production system:

- [ ] **State Machine Refactor**: Migration to **LangGraph (`StateGraph`)** for formal cyclic graph execution.
- [ ] **Control Plane API**: **FastAPI** backend with WebSockets for real-time thought streaming.
- [ ] **Persistent Trace Logging**: **PostgreSQL** schema tracking tasks, steps, and token economics.
- [ ] **Observability**: **Langfuse** OpenTelemetry tracing integration for latency, cost, and eval monitoring.
- [ ] **Containerization**: Full `docker-compose` deployment with host-bridged ADB networking.

---

## 📄 License
This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.
