"""Night Watch: real-time rule engine API (GET /health, POST /decide)."""
import asyncio
import json
import logging
import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import compiler
from .engine import evaluate
from .features import ts_epoch
from .validate import MONEY_IN, MONEY_OUT, VErr, validate_accounts, validate_shape

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("nightwatch")

app = FastAPI(title="Night Watch")

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def fingerprint(ev):
    """Identity of a delivery's payload. received_at is network metadata, so it is ignored."""
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"}, sort_keys=True, ensure_ascii=False)


class Night:
    def __init__(self, sid, start_ev):
        cfg = start_ev["config"]
        self.sid = sid
        self.cfg = cfg
        self.gap_s = cfg["gap_timeout_ms"] / 1000.0
        self.capacity = cfg["hold_capacity_per_hour"]
        self.accounts = {a["account_id"]: a for a in cfg["accounts"]}
        self.avail = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
        self.frozen = set()
        self.holds = {}            # seq -> {"account", "amount", "open", "credit_to"}
        self.hold_used = {}        # "YYYY-MM-DDTHH" -> count
        self.confirmed_fraud = set()
        self.ruleset = {"default": cfg["rules"].get("default", {"decision": "APPROVE", "reason": "NONE"}),
                        "rules": []}
        self.history = []          # processed valid events in seq order: {"ev", "t"}
        self.events = {}           # seq -> processed event
        self.responses = {}        # seq -> (status, body, fingerprint)
        self.pending = {}          # seq -> (ev, fingerprint, future)
        self.given_up = set()
        self.next_seq = 1
        self.lock = asyncio.Lock()
        self.timer = None
        self.timer_for = None

    # ---------------- ordering ----------------
    async def submit(self, ev):
        seq, fp = ev["seq"], fingerprint(ev)
        if seq in self.responses:
            st, body, f0 = self.responses[seq]
            return (st, body) if f0 == fp else (409, {"error": "PAYLOAD_MISMATCH"})
        if seq in self.pending:
            _, f0, fut = self.pending[seq]
            if f0 != fp:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await asyncio.shield(fut)
        if seq < self.next_seq or seq in self.given_up:
            return 409, {"error": "STALE_SEQ"}
        fut = asyncio.get_running_loop().create_future()
        self.pending[seq] = (ev, fp, fut)
        await self.pump()
        return await asyncio.shield(fut)

    async def pump(self):
        async with self.lock:
            while self.next_seq in self.pending:
                ev, fp, fut = self.pending[self.next_seq]
                try:
                    st, body = await self.process(ev)
                except Exception:  # never let one event kill the night
                    log.exception("processing failed %s/%s", self.sid, ev.get("seq"))
                    st, body = 200, dict(ACK)
                self.responses[ev["seq"]] = (st, body, fp)
                del self.pending[self.next_seq]
                self.next_seq += 1
                if not fut.done():
                    fut.set_result((st, body))
            if self.pending and (self.timer is None or self.timer_for != self.next_seq):
                if self.timer:
                    self.timer.cancel()
                self.timer_for = self.next_seq
                self.timer = asyncio.create_task(self._gap_timer(self.next_seq))
            elif not self.pending and self.timer:
                self.timer.cancel()
                self.timer = None
                self.timer_for = None

    async def _gap_timer(self, waiting_for):
        try:
            await asyncio.sleep(self.gap_s)
        except asyncio.CancelledError:
            return
        async with self.lock:
            if self.next_seq != waiting_for or not self.pending:
                return
            first = min(self.pending)
            for s in range(self.next_seq, first):
                self.given_up.add(s)
            log.info("%s: gave up seq %s..%s", self.sid, self.next_seq, first - 1)
            self.next_seq = first
            self.timer = None
            self.timer_for = None
        await self.pump()

    # ---------------- processing ----------------
    async def process(self, ev):
        typ = ev["type"]
        t = ts_epoch(ev["ts"])
        if typ == "SESSION_START":
            ruleset, ok = await compiler.compile_ruleset(ev["config"]["rules"])
            self.ruleset = ruleset if ok else self.ruleset
            self._remember(ev, t)
            return (200, dict(ACK)) if ok else (422, {"error": "COMPILATION_FAILED"})
        if typ == "RULES_UPDATE":
            ruleset, ok = await compiler.compile_ruleset(ev["rules"])
            if ok:
                self.ruleset = ruleset
            self._remember(ev, t)
            return (200, dict(ACK)) if ok else (422, {"error": "COMPILATION_FAILED"})
        if typ == "ANALYST_VERDICT":
            self._verdict(ev)
            self._remember(ev, t)
            return 200, dict(ACK)
        if typ in MONEY_IN:
            acc = ev["account_id"]
            self.avail[acc] += ev["amount"]
            self._remember(ev, t)
            return 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                         "balance_after": self.avail[acc], "facts": {},
                         "explanation": f"Incoming {typ} of {ev['amount']} Taka credited; money in is never checked by rules."}
        if typ in MONEY_OUT:
            body = self._money_out(ev, t)
            self._remember(ev, t)
            return 200, body
        self._remember(ev, t)
        return 200, dict(ACK)

    def _remember(self, ev, t):
        self.history.append({"ev": ev, "t": t})
        self.events[ev["seq"]] = ev

    def _money_out(self, ev, t):
        acc, amt = ev["account_id"], ev["amount"]
        base = {"matched_rules": [], "actions": [], "facts": {}}
        if acc in self.frozen:
            return {**base, "decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"],
                    "balance_after": self.avail[acc],
                    "explanation": f"Account {acc} is frozen, so every money-out event is declined."}
        if self.avail[acc] < amt:
            return {**base, "decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"],
                    "balance_after": self.avail[acc],
                    "explanation": f"Available balance {self.avail[acc]} Taka is lower than the amount {amt} Taka."}

        ctx = {"balance": self.avail[acc], "confirmed_fraud": self.confirmed_fraud}
        decision, reasons, matched, freeze, facts = evaluate(self.ruleset, ev, t, self.history, ctx)
        expl = (f"Rules matched: {', '.join(matched)} -> {decision} ({', '.join(reasons)})."
                if matched else f"No rule matched; ruleset default {decision} ({reasons[0]}).")

        if decision == "HOLD":
            hour = ev["ts"][:13]
            if self.hold_used.get(hour, 0) >= self.capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                expl += f" Analyst capacity for hour {hour[11:13]}:00 is used up, so the hold becomes APPROVE."
            else:
                self.hold_used[hour] = self.hold_used.get(hour, 0) + 1

        actions = []
        if decision == "DECLINE" and freeze:
            actions = [{"type": "FREEZE", "account_id": acc}]
            self.frozen.add(acc)
            expl += f" A matched DECLINE rule freezes account {acc}."

        internal_to = ev["counterparty"]["account_id"] if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL" else None
        if decision == "APPROVE":
            self.avail[acc] -= amt
            if internal_to:
                self.avail[internal_to] += amt
        elif decision == "HOLD":
            self.avail[acc] -= amt
            self.holds[ev["seq"]] = {"account": acc, "amount": amt, "open": True, "credit_to": internal_to}

        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched, "actions": actions,
                "balance_after": self.avail[acc], "facts": facts, "explanation": expl}

    def _verdict(self, ev):
        ref, verdict = ev["ref_seq"], ev["verdict"]
        h = self.holds.get(ref)
        if h and h["open"]:
            h["open"] = False
            if verdict == "FRAUD":
                self.avail[h["account"]] += h["amount"]
            elif h["credit_to"]:
                self.avail[h["credit_to"]] += h["amount"]
        target = self.events.get(ref)
        if verdict == "FRAUD" and target and target["type"] == "TRANSFER":
            self.confirmed_fraud.add(target["counterparty"]["account_id"])


NIGHTS = {}
STARTING = {}   # sid -> future while SESSION_START is being compiled


def err(status, code):
    return JSONResponse({"error": code}, status_code=status)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {"service": "Night Watch", "endpoints": ["GET /health", "POST /decide"]}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except Exception:
        return err(400, "MALFORMED_JSON")
    try:
        validate_shape(ev)
    except VErr as e:
        return err(e.status, e.code)

    sid = ev["session_id"]
    if ev["type"] == "SESSION_START":
        night = NIGHTS.get(sid)
        if night is None:
            if sid in STARTING:               # duplicate while the first copy is compiling
                await asyncio.shield(STARTING[sid])
                night = NIGHTS[sid]
            else:
                night = Night(sid, ev)
                fut = asyncio.get_running_loop().create_future()
                STARTING[sid] = fut
                try:
                    st, body = await night.submit(ev)
                finally:
                    NIGHTS[sid] = night
                    fut.set_result(True)
                    STARTING.pop(sid, None)
                return JSONResponse(body, status_code=st)
    else:
        if sid in STARTING:
            await asyncio.shield(STARTING[sid])
        night = NIGHTS.get(sid)
        if night is None:
            return err(400, "UNKNOWN_SESSION")
        try:
            validate_accounts(ev, night.accounts)
        except VErr as e:
            return err(e.status, e.code)

    st, body = await night.submit(ev)
    return JSONResponse(body, status_code=st)
