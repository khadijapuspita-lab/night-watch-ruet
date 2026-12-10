"""Condition evaluation (Rule Language §1.3, §1.4) and ruleset evaluation."""
import unicodedata

from .features import MISSING, resolve

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def jtype(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if v is None:
        return "null"
    if isinstance(v, list):
        return "list"
    return "obj"


def is_num(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def leaf(fact_val, op, value):
    missing = fact_val is MISSING or fact_val is None
    if op == "is_missing":
        return missing
    if missing:
        return False
    if op in ("eq", "neq"):
        if jtype(fact_val) != jtype(value) or jtype(value) in ("list", "obj", "null"):
            return False
        return (fact_val == value) if op == "eq" else (fact_val != value)
    if op in ("gt", "gte", "lt", "lte"):
        if not (is_num(fact_val) and is_num(value)):
            return False
        return {"gt": fact_val > value, "gte": fact_val >= value,
                "lt": fact_val < value, "lte": fact_val <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list) or jtype(fact_val) in ("list", "obj"):
            return False
        hit = any(jtype(x) == jtype(fact_val) and x == fact_val for x in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(value, list):
            return False
        f = _norm(fact_val)
        return any(isinstance(x, str) and _norm(x) in f for x in value)
    return False


def eval_cond(c, get):
    if "all" in c:
        return all(eval_cond(x, get) for x in c["all"])
    if "any" in c:
        return any(eval_cond(x, get) for x in c["any"])
    if "not" in c:
        return not eval_cond(c["not"], get)
    return leaf(get(c["fact"]), c["op"], c.get("value"))


def facts_of(c, acc):
    if "all" in c or "any" in c:
        for x in c.get("all", c.get("any", [])):
            facts_of(x, acc)
    elif "not" in c:
        facts_of(c["not"], acc)
    elif "fact" in c:
        acc.append(c["fact"])
    return acc


def evaluate(ruleset, ev, t, history, ctx):
    """ruleset: {"default": {...}, "rules": [compiled rule with id/priority/enabled]}.

    Returns (decision, reason_codes, matched_ids, freeze, facts)."""
    cache = {}

    def get(name):
        if name not in cache:
            cache[name] = resolve(name, ev, t, history, ctx)
        return cache[name]

    enabled = [r for r in ruleset["rules"] if r.get("enabled") and r.get("compiled")]
    enabled.sort(key=lambda r: (r["priority"], r["id"]))

    # facts: every non-event.* fact read by an enabled rule
    facts = {}
    for r in enabled:
        for name in facts_of(r["compiled"]["when"], []):
            if name.startswith("event.") or name in facts:
                continue
            v = get(name)
            facts[name] = None if v is MISSING else v

    matched = []
    for r in enabled:
        cr = r["compiled"]
        if eval_cond(cr["when"], get):
            matched.append(r)
            if cr["stop"]:
                break

    if not matched:
        d = ruleset["default"]
        return d["decision"], [d["reason"]], [], False, facts

    decision = max((m["compiled"]["then"]["decision"] for m in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for m in matched:
        rs = m["compiled"]["then"]["reason"]
        if rs != "NONE" and rs not in reasons:
            reasons.append(rs)
    if not reasons:
        reasons = ["NONE"]
    freeze = decision == "DECLINE" and any(
        m["compiled"]["then"]["decision"] == "DECLINE" and m["compiled"]["then"].get("freeze")
        for m in matched)
    return decision, reasons, [m["id"] for m in matched], freeze, facts
