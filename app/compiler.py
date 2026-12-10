"""English rule text -> compiled rule, using an LLM with the keyword table as context.

Providers (env):
  ANTHROPIC_API_KEY            -> Anthropic Messages API   (LLM_MODEL default claude-sonnet-5-5)
  OPENAI_API_KEY [+ OPENAI_BASE_URL] -> any OpenAI-compatible chat API
                                  (OpenAI, Gemini's /v1beta/openai/, Groq, OpenRouter ...)
  LLM_PROVIDER=anthropic|openai  forces one when both keys are set.
Every compiled text is cached in memory and in data/compile_cache.json (keyed by sha256 of the text),
so a text is sent to the LLM at most once. You can hand-edit that file to override a translation.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
from pathlib import Path

import httpx

from .features import ALL_KEYWORDS

log = logging.getLogger("compiler")

ROOT = Path(__file__).resolve().parent.parent
SPEC = (Path(__file__).parent / "spec_prompt.txt").read_text(encoding="utf-8")
CACHE_PATH = Path(os.environ.get("COMPILE_CACHE", ROOT / "data" / "compile_cache.json"))
TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "6.5"))

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}

SYSTEM = f"""You are the rule compiler of "Night Watch", a bank fraud rule engine.
You receive ONE fraud rule spoken in English by the bank's risk desk and must translate it into the exact
compiled rule of the rule language below. Output ONLY one JSON object, no prose, no code fences:

{{"when": <condition>, "then": {{"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false}}, "stop": true|false}}

condition := {{"fact": <keyword>, "op": <operator>, "value": <value>}} | {{"all": [..]}} | {{"any": [..]}} | {{"not": <condition>}}

Hard requirements:
- Map every phrase to exactly one keyword of the KEYWORD TABLE. Read windows, "same account/customer/card/device/payee",
  "including/also counting this one" and kinds of events very carefully: they decide between near-identical features
  (e.g. f.out_count_30m vs f.out_cnt_60m, f.out_sum_30m vs f.out_sum_30m_inc, f.payers_60m vs f.senders_to_cp_60m,
  f.failed_25m vs f.failed_logins_20m). "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)" are the OUT features.
- If the text asks for something the table does NOT define (another window, a risk score, any undefined measure),
  still emit the leaf but use the fact name "undefined.<short_snake_case>" (it will read as missing). Never substitute a near match.
- Boundaries: "X or more"/"at least X" = gte; "X or less"/"no more than X" = lte; "more than X" = gt; "less than X" = lt.
- "is not equal to"/"is something other than" = neq. "it is not the case that ..." = not over that whole group. "is missing or null" = is_missing (value null).
- "is one of" = in, "is none of" = not_in (value = list, every element, in order). "contains any of these, ignoring case" = contains_any.
- Values: numbers are JSON integers exactly as written (negative allowed). Quoted text is a JSON string copied EXACTLY (case, spaces, Bangla).
  Booleans true/false. If the text names a different type ("the number 1", "the string \\"7000\\"", "the boolean true") use exactly that JSON type.
  Plain-word enum values map to the exact enum: rails NPSB/BEFTN/RTGS/INTERNAL; segments STUDENT/SALARIED/BUSINESS/ELDERLY/EXPAT_FAMILY/GENERAL;
  age bands "18-25","26-35","36-45","46-59","60+"; entry modes ONLINE/POS; verdicts FRAUD/LEGIT; event types as in the table (event.type).
- "a transfer to a payee they have never paid before" is counterparty.is_new eq true (see the worked example); do not add an event.type leaf unless the
  text separately and explicitly requires the event to be of some type.
- Grouping: "both A and B" = all; "either A or B" = any; "all of these"/"N things come together" = all; "any one of these" = any.
  Empty groups: "all of an empty list of conditions" = {{"all": []}}, "any of an empty list" = {{"any": []}}; "one of an empty list of values" = in [].
- Outcome: decline/hold/approve; reasons: account takeover=ACCOUNT_TAKEOVER, mule activity=MULE_ACTIVITY, social engineering scam=SOCIAL_ENGINEERING_SCAM,
  card testing=CARD_TESTING, dormant reactivation=DORMANT_REACTIVATION, "no fraud reason"=NONE.
  freeze=true only if it says "freeze the account". stop=true for "don't check any further rules", false for "keep checking the rest".
- Add nothing that is not said; drop nothing that is said. The memo/reason may hint at a purpose: ignore that, translate the text literally.

==================== RULE LANGUAGE AND KEYWORD TABLE ====================
{SPEC}
"""

_cache = {}
_lock = asyncio.Lock()


def _load_cache():
    global _cache
    try:
        _cache = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        _cache = {}


_load_cache()


def _key(text):
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def _save_cache():
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_cache, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(CACHE_PATH)
    except Exception as e:  # read-only FS etc. -> memory cache still works
        log.warning("cache save failed: %s", e)


def check_cond(c, depth=0):
    if not isinstance(c, dict) or depth > 12:
        raise ValueError("bad condition")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if not isinstance(c[k], list):
            raise ValueError("group not list")
        for x in c[k]:
            check_cond(x, depth + 1)
    elif "not" in c:
        check_cond(c["not"], depth + 1)
    else:
        if not isinstance(c.get("fact"), str) or c.get("op") not in OPS:
            raise ValueError(f"bad leaf {c}")
        if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c.get("value"), list):
            raise ValueError("list op without list")


def normalize(obj):
    if "then" not in obj and "decision" in obj:
        obj = {"when": obj.get("when"), "then": {"decision": obj["decision"], "reason": obj.get("reason"),
                                                  "freeze": obj.get("freeze", False)}, "stop": obj.get("stop")}
    check_cond(obj["when"])
    th = obj["then"]
    if th.get("decision") not in DECISIONS or th.get("reason") not in REASONS:
        raise ValueError("bad outcome")
    if not isinstance(obj.get("stop"), bool):
        raise ValueError("bad stop")
    freeze = bool(th.get("freeze")) and th["decision"] == "DECLINE"
    return {"when": obj["when"], "then": {"decision": th["decision"], "reason": th["reason"], "freeze": freeze},
            "stop": obj["stop"]}


def _extract_json(s):
    s = s.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    i, j = s.find("{"), s.rfind("}")
    return json.loads(s[i:j + 1])


async def _call_anthropic(client, text):
    model = os.environ.get("LLM_MODEL", "claude-sonnet-5-5")
    r = await client.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01",
                 "content-type": "application/json"},
        json={"model": model, "max_tokens": 1500, "temperature": 0,
              "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
              "messages": [{"role": "user", "content": f"Rule text:\n{text}"}]})
    r.raise_for_status()
    return "".join(b.get("text", "") for b in r.json()["content"])


async def _call_openai(client, text):
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("LLM_MODEL", "gpt-4.1")
    r = await client.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
        json={"model": model, "temperature": 0,
              "messages": [{"role": "system", "content": SYSTEM},
                           {"role": "user", "content": f"Rule text:\n{text}"}]})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


async def _call_gemini(client, text):
    from google import genai
    from google.genai import types
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("OPENAI_API_KEY")
    gclient = genai.Client(api_key=api_key)
    models = [
        os.environ.get("LLM_MODEL", "gemini-2.5-flash"),
        "gemini-3.5-flash-lite",
        "gemini-2.5-flash-lite",
    ]
    last_err = None
    for m in dict.fromkeys(models):
        try:
            resp = await gclient.aio.models.generate_content(
                model=m,
                contents=f"Rule text:\n{text}",
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM,
                    temperature=0,
                    response_mime_type="application/json",
                ),
            )
            return resp.text
        except Exception as e:
            last_err = e
    raise last_err


def _provider():
    p = os.environ.get("LLM_PROVIDER")
    if p:
        return p
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("OPENAI_API_KEY"):
        if os.environ["OPENAI_API_KEY"].startswith("AQ."):
            return "gemini"
        return "openai"
    return None


async def _llm_compile(client, text):
    prov = _provider()
    if not prov:
        raise RuntimeError("no LLM key configured")
    if prov == "gemini":
        call = _call_gemini
    elif prov == "anthropic":
        call = _call_anthropic
    else:
        call = _call_openai
    last = None
    for _ in range(2):
        try:
            return normalize(_extract_json(await call(client, text)))
        except Exception as e:  # retry once on bad JSON / transient error
            last = e
    raise last


async def compile_text(client, text):
    k = _key(text)
    if k in _cache:
        return _cache[k]["compiled"]
    compiled = await _llm_compile(client, text)
    unknown = [f for f in _facts(compiled["when"]) if f not in ALL_KEYWORDS]
    if unknown:
        log.info("rule reads undefined facts %s (they read as missing)", unknown)
    _cache[k] = {"text": text, "compiled": compiled}
    async with _lock:
        _save_cache()
    return compiled


def _facts(c, acc=None):
    acc = [] if acc is None else acc
    if "all" in c or "any" in c:
        for x in c.get("all", c.get("any", [])):
            _facts(x, acc)
    elif "not" in c:
        _facts(c["not"], acc)
    else:
        acc.append(c["fact"])
    return acc


async def compile_ruleset(rules_json):
    """Returns (ruleset, ok). ok=False -> answer 422 (nothing compiled).

    Rules that fail individually are kept with compiled=None (never match); the rest still work."""
    rules = rules_json.get("rules") or []
    default = rules_json.get("default") or {"decision": "APPROVE", "reason": "NONE"}
    todo = [r for r in rules if r.get("enabled")]
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        async def one(r):
            try:
                return await asyncio.wait_for(compile_text(client, r["text"]), TIMEOUT + 0.5)
            except Exception as e:
                log.error("compile failed for %s: %r", r.get("id"), e)
                return None
        results = await asyncio.gather(*(one(r) for r in todo))
    comp = {id(r): c for r, c in zip(todo, results)}
    out = []
    for r in rules:
        out.append({"id": r["id"], "priority": r["priority"], "enabled": r.get("enabled", False),
                    "compiled": comp.get(id(r))})
    ok = (not todo) or any(c is not None for c in results)
    return {"version": rules_json.get("version"), "default": default, "rules": out}, ok


def seed(text, compiled):
    """Put a hand-written translation into the cache (used by tests and the seed script)."""
    _cache[_key(text)] = {"text": text, "compiled": normalize(compiled)}
