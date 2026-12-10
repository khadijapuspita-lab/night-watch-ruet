# Night Watch — Byte City AI Hackathon (RUET CSE Fest 2K27), Mission 01

A real-time fraud rule engine: `GET /health`, `POST /decide`.
Python 3.12 + FastAPI, all state in memory, one process.

## Architecture

```
POST /decide
  │ 1. validate_shape()        400 MALFORMED_JSON / MISSING_FIELD / INVALID_FIELD / UNKNOWN_TYPE
  │ 2. session lookup          400 UNKNOWN_SESSION, 400 UNKNOWN_ACCOUNT
  │ 3. Night.submit()          per-session ordering:
  │      seq already answered  → same answer (or 409 PAYLOAD_MISMATCH)
  │      seq given up / past   → 409 STALE_SEQ
  │      seq ahead of next     → buffered; gap timer (config.gap_timeout_ms) then the gap is given up
  │ 4. Night.process()         in strict seq order, under a per-session asyncio.Lock
  │      SESSION_START / RULES_UPDATE → LLM compiles English → JSON rules (cached)   (422 only if nothing compiles)
  │      money in              → credit, APPROVE
  │      money out             → frozen? → funds? → rule engine → hold capacity → freeze → ledger
  │      ANALYST_VERDICT       → release / capture open holds, mark confirmed-fraud payees
  └─ every answer is stored under its seq, so duplicates repeat it exactly
```

| File | What it does |
|---|---|
| `app/main.py` | API, per-night ordering, gap timeout, ledger, holds, freezes, verdicts |
| `app/validate.py` | Request schema checks (§7, §8.4) |
| `app/features.py` | Every built-in fact and every `f.*` feature of the keyword table, computed from the night's history |
| `app/engine.py` | Condition evaluator with strict typing and missing-value semantics (Rule Language §1.3–1.4) |
| `app/compiler.py` | English → compiled rule with an LLM; the whole rule language + keyword table is the system prompt; results cached in `data/compile_cache.json` |
| `replay.py` | Replays `Night_Watch_Night_0.json` against your server and diffs every field |
| `compile_check.py` | Prints what the LLM compiles every rule text into, so you can eyeball it |
| `tests/` | pytest end-to-end tests (no API key needed) |

Design choices worth knowing:
- **Decisions never depend on the LLM at request time except for compiling**: rules are compiled once on SESSION_START / RULES_UPDATE, then evaluated deterministically. Identical texts are never recompiled (whitespace-normalised sha256 cache).
- **Multiple matched rules**: final decision is the most severe (DECLINE > HOLD > APPROVE); `reason_codes` = reasons of the matched rules in evaluation order, de-duplicated, `NONE` dropped unless it is the only one. **Check this against Night 0 with `replay.py`** — if the expected answers differ, change the last block of `engine.evaluate()`.
- If one rule of a ruleset fails to compile, the rest still apply and the event is ACKed (a 422 is only sent if nothing at all compiles).
- Payload identity for duplicates ignores `received_at`.
- Single worker (`--workers 1`) on purpose: the nights live in that process's memory.

## Run locally

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...          # or: OPENAI_API_KEY (+ OPENAI_BASE_URL for Gemini/Groq/OpenRouter)
uvicorn app.main:app --port 8000
python -m pytest -q                          # tests
python compile_check.py Night_Watch_Night_0.json   # see the translations
python replay.py Night_Watch_Night_0.json          # compare with the expected answers
```

LLM settings (env): `LLM_PROVIDER` (`anthropic`|`openai`), `LLM_MODEL` (default `claude-sonnet-5-5` / `gpt-4.1`), `LLM_TIMEOUT` (seconds, default 6.5).
Free option: Gemini — `OPENAI_API_KEY=<gemini key>`, `OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai`, `LLM_MODEL=gemini-2.5-flash`.

## Deploy (Render, free)

1. Push this folder to GitHub.
2. Render → New → Blueprint → pick the repo (uses `render.yaml`), set `ANTHROPIC_API_KEY`.
3. Open `https://<app>.onrender.com/health` → `{"status":"ok"}`.
4. Submit the base URL + repo link.

Free Render instances sleep after 15 minutes idle; the grader waits 90 s for `/health`, but a restart wipes running nights. Ping `/health` every 5 minutes for the 48-hour window (e.g. cron-job.org or UptimeRobot) or use a paid/always-on host (Railway, Fly.io, a VPS with `docker build . && docker run -p 80:8000 -e ANTHROPIC_API_KEY=... night-watch`).
