# Night Watch - Real-Time Fraud Decisioning Engine

FastAPI-based real-time transaction risk and fraud decisioning service built for the **Byte City AI Hackathon (RUET CSE Fest 2K27)**.

## System Architecture
- **Stateful Per-Session Engine (`app/engine.py`, `app/features.py`):** Maintains per-account balances, account freezes, rolling velocity windows, login/SIM-swap history, and hourly hold capacities in memory with ordered sequence handling and gap timeouts.
- **Live Rule Compiler (`app/compiler.py`):** Translates natural-language bank rules into structured AST rule definitions via Google Gemini API with deterministic local caching (`data/compile_cache.json`).
- **Strict Protocol & Schema Validation (`app/validate.py`, `app/main.py`):** Enforces rulebook request validation, idempotent duplicate handling, and standard `400` / `409` error codes.

## Credits & Acknowledgments
- **AI Coding Assistants:** Google Gemini, ChatGPT, and Claude (used for code generation, architecture review, debugging, and rulebook verification).
- **LLM API & Models:** Google Gemini API (`google-genai` SDK) with `gemini-2.5-flash` (plus `gemini-3.5-flash-lite` and `gemini-2.5-flash-lite` fallback support).
- **Libraries & Frameworks:** Python 3.12, FastAPI (`0.115.6`), Uvicorn (`0.32.1`), HTTPX (`0.28.1`), Pytest (`8.3.4`), and `google-genai`.
- **Hosting & Developer Tools:** Render (cloud deployment), Docker, Git, and GitHub.

## API Endpoints
- `GET /health` - Service health probe.
- `POST /decide` - Real-time session and transaction decision endpoint.

## Environment Variables
- `GEMINI_API_KEY` - Google Gemini API key.
- `LLM_MODEL` - Primary Gemini model (`gemini-2.5-flash`).

## Running Locally
- Install: `pip install -r requirements.txt`
- Start: `uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1`

## Verification
- Unit tests: `pytest -v`
- Replay trace: `python replay.py Night_Watch_Night_0.json <BASE_URL>`
