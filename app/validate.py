"""Request validation (Problem Statement §7, §8.4)."""
import re
from datetime import datetime

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT

RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}


class VErr(Exception):
    def __init__(self, code, status=400):
        self.code, self.status = code, status


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def valid_ts(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def valid_date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


# field kinds
STR, INT, POSINT, NNINT, TS, BOOL, OBJ, ARR = "str", "int", "posint", "nnint", "ts", "bool", "obj", "arr"


def check(obj, key, kind, enum=None, nullable=False, optional=False):
    if not isinstance(obj, dict):
        raise VErr("INVALID_FIELD")
    if key not in obj:
        if optional:
            return
        raise VErr("MISSING_FIELD")
    v = obj[key]
    if v is None:
        if nullable or optional:
            return
        raise VErr("MISSING_FIELD")
    ok = {
        STR: lambda x: isinstance(x, str),
        INT: is_int,
        POSINT: lambda x: is_int(x) and x > 0,
        NNINT: lambda x: is_int(x) and x >= 0,
        TS: valid_ts,
        BOOL: lambda x: isinstance(x, bool),
        OBJ: lambda x: isinstance(x, dict),
        ARR: lambda x: isinstance(x, list),
    }[kind](v)
    if not ok or (enum is not None and v not in enum):
        raise VErr("INVALID_FIELD")


def check_customer(ev):
    check(ev, "customer", OBJ)
    c = ev["customer"]
    check(c, "id", STR)
    check(c, "segment", STR, SEGMENTS)
    check(c, "age_band", STR, AGE_BANDS)
    check(c, "account_age_days", NNINT)
    check(c, "last_active_days", NNINT)
    check(c, "avg_monthly_out", NNINT)
    check(c, "home_geo", STR)


def check_money(ev):
    check(ev, "account_id", STR)
    check(ev, "amount", POSINT)


def validate_shape(ev):
    """Everything that does not need session state. Raises VErr."""
    if not isinstance(ev, dict):
        raise VErr("MALFORMED_JSON")
    check(ev, "session_id", STR)
    check(ev, "seq", POSINT)
    check(ev, "type", STR)
    if ev["type"] not in EVENT_TYPES:
        raise VErr("UNKNOWN_TYPE")
    check(ev, "ts", TS)
    check(ev, "received_at", TS)
    t = ev["type"]
    if t == "ANALYST_VERDICT":
        check(ev, "ref_seq", POSINT)
        check(ev, "verdict", STR, VERDICTS)
    elif t == "BENEFICIARY_ADD":
        check_customer(ev)
        check(ev, "beneficiary", OBJ)
        for k in ("account_id", "bank", "name"):
            check(ev["beneficiary"], k, STR)
    elif t == "BILL_PAY":
        check_customer(ev); check_money(ev)
        check(ev, "biller_category", STR)
    elif t == "CARD_TXN":
        check_customer(ev); check_money(ev)
        check(ev, "card_id", STR)
        check(ev, "merchant", OBJ)
        for k in ("id", "category", "country"):
            check(ev["merchant"], k, STR)
        check(ev, "entry_mode", STR, ENTRY_MODES)
    elif t == "DEVICE_CHANGE":
        check_customer(ev)
        check(ev, "old_device_id", STR)
        check(ev, "new_device_id", STR)
    elif t == "LOGIN":
        check_customer(ev)
        check(ev, "device_id", STR)
        check(ev, "geo", STR)
        check(ev, "success", BOOL)
    elif t == "MFS_CASHOUT":
        check_customer(ev); check_money(ev)
        check(ev, "agent_id", STR)
        check(ev, "geo", STR)
        check(ev, "memo", STR, optional=True)
    elif t == "PASSWORD_RESET":
        check_customer(ev)
        check(ev, "device_id", STR)
        check(ev, "method", STR)
    elif t == "REMITTANCE_IN":
        check_customer(ev); check_money(ev)
        check(ev, "source_country", STR)
    elif t == "RULES_UPDATE":
        check(ev, "rules", OBJ)
    elif t == "SALARY_CREDIT":
        check_customer(ev); check_money(ev)
        check(ev, "source", STR)
    elif t == "SESSION_START":
        check(ev, "config", OBJ)
        c = ev["config"]
        check(c, "night_start", TS)
        check(c, "night_end", TS)
        check(c, "hold_capacity_per_hour", NNINT)
        check(c, "gap_timeout_ms", NNINT)
        check(c, "accounts", ARR)
        for a in c["accounts"]:
            if not isinstance(a, dict):
                raise VErr("INVALID_FIELD")
            check(a, "account_id", STR)
            check(a, "customer_id", STR)
            check(a, "balance", INT)
        check(c, "rules", OBJ)
    elif t == "SIM_SWAP":
        check_customer(ev)
    elif t == "TRANSFER":
        check_customer(ev); check_money(ev)
        check(ev, "rail", STR, RAILS)
        check(ev, "device_id", STR)
        check(ev, "geo", STR)
        check(ev, "counterparty", OBJ)
        cp = ev["counterparty"]
        check(cp, "account_id", STR)
        check(cp, "bank", STR)
        check(cp, "name", STR)
        if "first_seen" not in cp:
            raise VErr("MISSING_FIELD")
        if cp["first_seen"] is not None and not valid_date(cp["first_seen"]):
            raise VErr("INVALID_FIELD")
        check(ev, "memo", STR, optional=True)


def validate_accounts(ev, accounts):
    """UNKNOWN_ACCOUNT check (needs the night's config)."""
    if ev["type"] in MONEY and ev["account_id"] not in accounts:
        raise VErr("UNKNOWN_ACCOUNT")
    if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
        if ev["counterparty"]["account_id"] not in accounts:
            raise VErr("UNKNOWN_ACCOUNT")
