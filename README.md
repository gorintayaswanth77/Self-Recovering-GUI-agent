# Fara-Restore GUI Agent

A screenshot-driven browser automation agent using `fara1.5-9b` served locally via LM Studio (`http://127.0.0.1:1234/v1`) and Playwright Chrome/Chromium, paired with **Fara-Restore** — a lightweight, rule-based failure monitoring and recovery layer.

## Project Structure

- `agent.py` — Main observation-action loop, Playwright browser execution, pre-action validation hooks, lightweight DOM feedback collection, JSONL/JSON logging, and CLI entrypoint.
- `recovery.py` — Fara-Restore failure detection (`Monitor`), failure-aware recovery decisions & verification (`Controller`), bounded control transition tracking (`InteractionLedger`), and prompt recovery helpers.
- `system_prompt.txt` — Fara `computer_use` system prompt and action schema.
- `test_recovery.py` — Unit and headless Chromium tests for recovery, click-target awareness, state tracking, and termination checks.

## Setup

1. Create and activate a Python virtual environment, then install dependencies:

   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   playwright install chromium
   ```

2. Start LM Studio's local OpenAI-compatible server at `http://127.0.0.1:1234/v1` with `fara1.5-9b` loaded.

## Usage

```bash
python agent.py --mode full --max-steps 50 "Open https://books.toscrape.com/ and find the cheapest book."
```

### CLI Options

- `--mode`: Recovery mode (`none`, `retry`, `full`; default: `full`)
  - `none`: Baseline agent with no monitoring or recovery.
  - `retry`: Monitor + Level 1 hints only.
  - `full`: Full failure-aware escalation (`RETRY` -> `REPLAN` -> `RESTART` -> `STOP`).
- `--max-steps`: Maximum agent steps per run (default: `50`).

Run artifacts (`steps.jsonl`, `result.json`, and step screenshots) are saved under `runs/<timestamp>/`.

## Testing

```bash
python -m py_compile agent.py recovery.py test_recovery.py
python -m unittest -v test_recovery.py
```
