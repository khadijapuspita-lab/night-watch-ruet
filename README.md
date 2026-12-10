# Night Watch - Real-Time Fraud Decisioning Engine

FastAPI-based real-time transaction risk and fraud decisioning service built for the **Byte City AI Hackathon (RUET CSE Fest 2K27)**.

## System Architecture
- **Stateful Per-Session Engine (`app/engine.py`, `app/features.py`):** Maintains per-account balances, account freezes, rolling velocity windows, login/SIM-swap history, and hourly hold capacities in memory with ordered sequence handling and gap timeouts.
- **Live Rule Compiler (`app/compiler.py`):** Translates natural-language bank rules into structured AST rule definitions via Google Gemini API with deterministic local caching (`data/compile_cache.json`).
- **Strict Protocol & Schema Validation (`app/validate.py`, `app/main.py`):** Enforces rulebook request validation, idempotent duplicate handling, and standard `400` / `409` error codes.
