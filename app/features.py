"""Facts and features (Rule Language §1.5, §1.6, §2).

History entries are dicts: {"ev": <event>, "t": <epoch seconds>}.
MISSING is represented by the sentinel MISSING (serialised as null).
"""
from datetime import datetime, date

MISSING = object()

OUT4 = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}


def ts_epoch(ts):
    return int(datetime.fromisoformat(ts).timestamp())


def get_path(ev, path):
    cur = ev
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return MISSING
        cur = cur[p]
    return MISSING if cur is None else cur


# --- key extractors (the key shared with the current event) ---
KEYS = {
    "account": lambda e: get_path(e, "account_id"),
    "customer": lambda e: get_path(e, "customer.id"),
    "card": lambda e: get_path(e, "card_id"),
    "device": lambda e: get_path(e, "device_id"),
    "payee": lambda e: get_path(e, "counterparty.account_id"),
}


def _tkey(v):
    return (type(v).__name__, v)


def amt_ge(n):
    return lambda e: (lambda a: a is not MISSING and isinstance(a, int) and not isinstance(a, bool) and a >= n)(get_path(e, "amount"))


def amt_le(n):
    return lambda e: (lambda a: a is not MISSING and isinstance(a, int) and not isinstance(a, bool) and a <= n)(get_path(e, "amount"))


def success_is(b):
    return lambda e: e.get("success") is b


def first_seen_missing(e):
    return get_path(e, "counterparty.first_seen") is MISSING


# kind: count | sum | max | distinct | mins_since | latest
def F(kind, types, key, window=None, inc=False, filt=None, field=None):
    return dict(kind=kind, types=set(types), key=key, window=window, inc=inc, filt=filt, field=field)


FEATURES = {
    "f.agents_90m": F("distinct", ["MFS_CASHOUT"], "account", 90, True, field="agent_id"),
    "f.bills_20m": F("count", ["BILL_PAY"], "account", 20),
    "f.card_30m": F("count", ["CARD_TXN"], "card", 30),
    "f.card_cnt_5m": F("count", ["CARD_TXN"], "card", 5),
    "f.card_count_10m": F("count", ["CARD_TXN"], "card", 10),
    "f.card_max_120m": F("max", ["CARD_TXN"], "card", 120, True, field="amount"),
    "f.card_max_30m": F("max", ["CARD_TXN"], "card", 30, field="amount"),
    "f.card_txn_15m": F("count", ["CARD_TXN"], "card", 15),
    "f.cash_count_60m": F("count", ["MFS_CASHOUT"], "customer", 60),
    "f.cash_max_45m": F("max", ["MFS_CASHOUT"], "account", 45, field="amount"),
    "f.cashouts_10m": F("count", ["MFS_CASHOUT"], "account", 10),
    "f.cp_senders_30m": F("distinct", ["TRANSFER"], "payee", 30, True, field="account_id"),
    "f.cust_amt_60m": F("sum", ["TRANSFER", "LOGIN"], "customer", 60, field="amount"),
    "f.dev_big_60m": F("count", ["TRANSFER", "MFS_CASHOUT"], "device", 60, filt=amt_ge(10000)),
    "f.dev_fail_30m": F("count", ["LOGIN"], "device", 30, filt=success_is(False)),
    "f.dev_people_60m": F("distinct", ["LOGIN", "TRANSFER"], "device", 60, field="customer.id"),
    "f.devices_60m": F("distinct", ["LOGIN"], "customer", 60, field="device_id"),
    "f.failed_25m": F("count", ["LOGIN"], "customer", 25, filt=success_is(False)),
    "f.last_memo": F("latest", ["TRANSFER"], "account", field="memo"),
    "f.last_out_memo": F("latest", ["TRANSFER", "MFS_CASHOUT"], "account", field="memo"),
    "f.last_reset_method": F("latest", ["PASSWORD_RESET"], "customer", field="method"),
    "f.mins_since_device_change": F("mins_since", ["DEVICE_CHANGE"], "customer"),
    "f.mins_since_fail": F("mins_since", ["LOGIN"], "customer", filt=success_is(False)),
    "f.mins_since_login": F("mins_since", ["LOGIN"], "customer", filt=success_is(True)),
    "f.mins_since_out": F("mins_since", OUT4, "account"),
    "f.mins_since_reset": F("mins_since", ["PASSWORD_RESET"], "customer"),
    "f.mins_since_sim_swap": F("mins_since", ["SIM_SWAP"], "customer"),
    "f.new_device": F("latest", ["DEVICE_CHANGE"], "customer", field="new_device_id"),
    "f.out_cnt_60m": F("count", OUT4, "account", 60),
    "f.out_new_sum_90m": F("sum", ["TRANSFER"], "account", 90, filt=first_seen_missing, field="amount"),
    "f.out_sum_30m_inc": F("sum", OUT4, "account", 30, True, field="amount"),
    "f.payers_60m": F("distinct", ["TRANSFER"], "payee", 60, field="account_id"),
    "f.senders_15m": F("distinct", ["TRANSFER"], "payee", 15, True, field="account_id"),
    "f.senders_to_cp_60m": F("distinct", ["TRANSFER"], "payee", 60, True, field="account_id"),
    "f.small_card_10m": F("count", ["CARD_TXN"], "card", 10, filt=amt_le(100)),
    "f.tr_max_60m": F("max", ["TRANSFER"], "account", 60, field="amount"),
}
for n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{n}m"] = F("count", ["LOGIN"], "customer", n, filt=success_is(False))
for n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{n}m"] = F("count", OUT4, "account", n)
for n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{n}m"] = F("sum", OUT4, "account", n, field="amount")

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

EVENT_KEYWORDS = {
    "event.type", "event.amount", "event.account_id", "event.customer.id", "event.customer.segment",
    "event.customer.age_band", "event.customer.account_age_days", "event.customer.last_active_days",
    "event.customer.avg_monthly_out", "event.customer.home_geo", "event.geo", "event.device_id",
    "event.rail", "event.memo", "event.counterparty.account_id", "event.counterparty.bank",
    "event.counterparty.name", "event.counterparty.first_seen", "event.agent_id", "event.card_id",
    "event.merchant.id", "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country", "event.success",
    "event.old_device_id", "event.new_device_id", "event.method", "event.beneficiary.account_id",
    "event.beneficiary.bank", "event.beneficiary.name", "event.ref_seq", "event.verdict",
}

ALL_KEYWORDS = set(FEATURES) | BUILTINS | EVENT_KEYWORDS


def compute_feature(name, ev, t, history):
    spec = FEATURES[name]
    keyf = KEYS[spec["key"]]
    k = keyf(ev)
    if k is MISSING:
        return MISSING
    kk = _tkey(k)
    lo = t - spec["window"] * 60 if spec["window"] is not None else None

    def qualifies(e):
        if e.get("type") not in spec["types"]:
            return False
        ek = keyf(e)
        if ek is MISSING or _tkey(ek) != kk:
            return False
        if spec["filt"] and not spec["filt"](e):
            return False
        return True

    kind = spec["kind"]
    if kind in ("mins_since", "latest"):
        for h in reversed(history):
            if qualifies(h["ev"]):
                if kind == "mins_since":
                    return (t - h["t"]) // 60
                return get_path(h["ev"], spec["field"])
        return MISSING

    pool = [h["ev"] for h in history if lo <= h["t"] <= t and qualifies(h["ev"])]
    if spec["inc"] and qualifies(ev):
        pool.append(ev)
    if kind == "count":
        return len(pool)
    vals = [get_path(e, spec["field"]) for e in pool]
    vals = [v for v in vals if v is not MISSING]
    if kind == "sum":
        return sum(v for v in vals if isinstance(v, int) and not isinstance(v, bool))
    if kind == "max":
        nums = [v for v in vals if isinstance(v, int) and not isinstance(v, bool)]
        return max(nums) if nums else MISSING
    if kind == "distinct":
        return len({_tkey(v) for v in vals})
    raise ValueError(kind)


def compute_builtin(name, ev, t, history, ctx):
    typ = ev.get("type")
    out = typ in OUT4
    if name == "account.balance":
        return ctx["balance"] if out else MISSING
    if name == "txn.hour":
        return int(ev["ts"][11:13]) if out else MISSING
    if name == "txn.geo_is_home":
        if not out or "geo" not in ev or ev["geo"] is None:
            return MISSING
        return ev["geo"] == get_path(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        if not out:
            return MISSING
        avg = get_path(ev, "customer.avg_monthly_out")
        avg = avg if isinstance(avg, int) and not isinstance(avg, bool) else 0
        return ev["amount"] * 100 // max(1, avg)
    if typ != "TRANSFER":
        return MISSING
    cp = ev.get("counterparty") or {}
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return MISSING
        return (date.fromisoformat(ev["ts"][:10]) - date.fromisoformat(fs)).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in ctx["confirmed_fraud"]
    if name == "counterparty.mins_since_beneficiary_add":
        cid = get_path(ev, "customer.id")
        pid = cp.get("account_id")
        for h in reversed(history):
            e = h["ev"]
            if (e.get("type") == "BENEFICIARY_ADD" and get_path(e, "customer.id") == cid
                    and get_path(e, "beneficiary.account_id") == pid):
                return (t - h["t"]) // 60
        return MISSING
    return MISSING


def resolve(name, ev, t, history, ctx):
    if name.startswith("event."):
        if name not in EVENT_KEYWORDS:
            return MISSING
        return get_path(ev, name[6:])
    if name in FEATURES:
        return compute_feature(name, ev, t, history)
    if name in BUILTINS:
        return compute_builtin(name, ev, t, history, ctx)
    return MISSING
