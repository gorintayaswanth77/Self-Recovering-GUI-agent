# RE:RE:RE — Self-Recovering Browser Agent & Chat Interface

A local-first browser automation agent (`Fara1.5-9B` served via LM Studio + Playwright) paired with **Fara-Restore** failure recovery (`RETRY`, `REPLAN`, `RESTART`, `STOP`) and a sketch-inspired chat interface.

## Project Structure

```text
gui-agent/
├── app/
│   ├── __init__.py
│   ├── main.py                      # CLI entrypoint (`python -m app.main`)
│   ├── config.py                    # Runtime constants, server/CORS config, recovery config
│   │
│   ├── agent/
│   │   ├── orchestrator.py          # Screenshot -> VLM -> action -> recovery execution loop
│   │   ├── model.py                 # LM Studio VLM client, fallbacks, tool-call parsing
│   │   ├── actions.py               # Playwright GUI actions, chaining, UI question callback
│   │   ├── browser.py               # Navigation tracking, settling waits, XHR health, recovery
│   │   ├── screenshots.py           # Viewport capture, JPEG resizing, thumbnails, pixel diff
│   │   ├── observations.py          # DOM focus/scroll/control inspection and user feedback
│   │   └── prompts.py               # Message trimming, cloning, REPLAN/RESTART builders
│   │
│   ├── recovery/
│   │   ├── monitor.py               # Pre-action validation and post-step failure detection
│   │   ├── diagnoser.py             # Failure category and context classification
│   │   ├── controller.py             # Fixed/adaptive recovery strategy selection & escalation
│   │   ├── verification.py          # Pending-recovery and termination-readiness verification
│   │   └── interaction_ledger.py    # Persistent control transition state across turns
│   │
│   ├── evaluation/
│   │   ├── fault_injection.py       # Deterministic fault injection for experiments
│   │   ├── metrics.py               # Step/run profiling accumulators and injected-fault logs
│   │   └── results.py               # Run files (`runs/`), screenshot saving, secret redaction
│   │
│   └── interfaces/
│       ├── cli.py                   # CLI parser (`--mode`, `--max-steps`, `--inject-fault`)
│       └── server.py                # Localhost-only FastAPI backend for the RE:RE:RE chat UI
│
├── frontend/                        # React + Vite + Tailwind CSS + Lucide chat interface
├── prompts/
│   └── system_prompt.txt            # System prompt for the browser agent
├── tests/
│   ├── test_recovery.py             # Core recovery, orchestrator, and headless Chromium tests
│   └── test_server.py               # FastAPI server, hooks, and redaction tests
├── runs/                            # Persisted local run JSON files & step screenshots
├── agent.py                         # Compatibility CLI entrypoint & module facade
├── recovery.py                      # Compatibility re-export shim
└── requirements.txt
```

## Setup

### 1. Python Backend

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
```

Start LM Studio on `http://127.0.0.1:1234/v1` with the `fara1.5-9b` model loaded.

### 2. Frontend

```bash
cd frontend
npm install
```

## Running the RE:RE:RE Chat Application

### Single-command launcher (Recommended)

Starts both the FastAPI backend (`http://127.0.0.1:8000`) and React + Vite frontend (`http://127.0.0.1:5173`), waits until both are ready, opens the browser, and shuts down both on `Ctrl+C`:

```bash
.venv\Scripts\python.exe run_ui.py
```

### Two-terminal manual launch (Preserved)

**Terminal 1 — FastAPI backend (`http://127.0.0.1:8000`):**

```bash
.venv\Scripts\python.exe -m app.interfaces.server
```

**Terminal 2 — React + Vite UI (`http://127.0.0.1:5173`):**

```bash
cd frontend
npm run dev
```

Open `http://127.0.0.1:5173` in your browser.

## CLI Usage (Preserved)

```bash
python agent.py --mode full --max-steps 50 "Go to books.toscrape.com and find the cheapest 5-star book in Mystery."
```

Options:
- `--mode {none,fixed,full}` (default: `full`)
- `--max-steps N` (default: `50`)
- `--inject-fault JSON` (optional test-only fault injection config)

## Testing

Backend & recovery test suite:

```bash
.venv\Scripts\python.exe -m unittest -v
```

Frontend production build check:

```bash
cd frontend
npm run build
```
