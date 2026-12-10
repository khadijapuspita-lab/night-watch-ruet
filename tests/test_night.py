"""End-to-end tests with the P-03 rules (translations from Rule Language §1.7 seeded into the cache,
so no LLM key is needed). Run:  python -m pytest -q"""
import asyncio
import os
import sys

os.environ["COMPILE_CACHE"] = "/tmp/nw_test_cache.json"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx
import pytest

from app import compiler
from app.main import app

R1 = ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid "
      "before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or "
      "more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this "
      "one, then decline it as an account takeover, freeze the account, and don't check any further rules.")
R3 = ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was "
      "swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.")
ATO02 = {"when": {"all": [
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
    {"fact": "counterparty.is_new", "op": "eq", "value": True},
    {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
             {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True}
ATO03 = {"when": {"all": [
    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False}
compiler.seed(R1, ATO02)
compiler.seed(R3, ATO03)

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 1000,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}
CUST2 = {**CUST, "id": "C-2"}


def ts(m, h=23):
    return f"2026-12-10T{h:02d}:{m:02d}:00+06:00"


def start(sid, cap=1, rules=None):
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0, 22), "received_at": ts(0, 22),
            "config": {"night_start": ts(0, 22), "night_end": ts(59), "hold_capacity_per_hour": cap,
                       "gap_timeout_ms": 1500,
                       "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                                    {"account_id": "A-2", "customer_id": "C-2", "balance": 5000}],
                       "rules": rules or {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"},
                                          "rules": [{"id": "R-ATO-02", "priority": 10, "enabled": True, "text": R1}]}}}


def ev(sid, seq, typ, m, **kw):
    e = {"session_id": sid, "seq": seq, "type": typ, "ts": ts(m), "received_at": ts(m)}
    e.update(kw)
    return e


def transfer(sid, seq, m, amount, first_seen=None, rail="NPSB", to="X-9", acct="A-1", cust=CUST):
    return ev(sid, seq, "TRANSFER", m, customer=cust, account_id=acct, amount=amount, rail=rail,
              device_id="D-1", geo="Dhaka",
              counterparty={"account_id": to, "bank": "B", "name": "N", "first_seen": first_seen})


@pytest.fixture
def client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://t")


def run(coro):
    return asyncio.run(coro)


def test_p03_like_night(client):
    async def go():
        c = client
        s = "T-1"
        r = await c.post("/decide", json=start(s))
        assert r.status_code == 200 and r.json() == {"decision": "ACK", "reason_codes": ["NONE"],
                                                       "matched_rules": [], "actions": []}
        # seq 2 login fail, 3 login fail, 4 sim swap, 5 rules update, 6 transfer
        await c.post("/decide", json=ev(s, 2, "LOGIN", 0, customer=CUST, device_id="D-9", geo="Dhaka", success=False))
        # out of order: 4 before 3
        t4 = asyncio.create_task(c.post("/decide", json=ev(s, 4, "SIM_SWAP", 5, customer=CUST)))
        await asyncio.sleep(0.05)
        r3 = await c.post("/decide", json=ev(s, 3, "LOGIN", 2, customer=CUST, device_id="D-9", geo="Dhaka", success=False))
        r4 = await t4
        assert r3.json()["decision"] == "ACK" and r4.json()["decision"] == "ACK"
        upd = ev(s, 5, "RULES_UPDATE", 10, rules={"version": "R-2", "default": {"decision": "APPROVE", "reason": "NONE"},
                 "rules": [{"id": "R-ATO-02", "priority": 10, "enabled": True, "text": R1},
                           {"id": "R-ATO-03", "priority": 20, "enabled": True, "text": R3}]})
        assert (await c.post("/decide", json=upd)).status_code == 200
        # small transfer to new payee: ATO-02 no (amount<50000, no prior out), ATO-03 yes -> HOLD
        r = (await c.post("/decide", json=transfer(s, 6, 20, 15000))).json()
        assert r["decision"] == "HOLD", r
        assert r["matched_rules"] == ["R-ATO-03"]
        assert r["facts"] == {"f.mins_since_sim_swap": 15, "counterparty.is_new": True, "f.out_count_10m": 0,
                              "f.failed_logins_45m": 2}
        assert r["balance_after"] == 85000
        # second transfer within 10 min -> ATO-02 matches (out_count_10m=1) -> DECLINE + FREEZE, stop
        r = (await c.post("/decide", json=transfer(s, 7, 25, 1000))).json()
        assert r["decision"] == "DECLINE" and r["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert r["matched_rules"] == ["R-ATO-02"] and r["reason_codes"] == ["ACCOUNT_TAKEOVER"]
        # duplicate of 6 -> same answer
        r6 = (await c.post("/decide", json=transfer(s, 6, 20, 15000))).json()
        assert r6["decision"] == "HOLD"
        # payload mismatch
        r = await c.post("/decide", json=transfer(s, 6, 20, 15001))
        assert r.status_code == 409 and r.json() == {"error": "PAYLOAD_MISMATCH"}
        # frozen
        r = (await c.post("/decide", json=transfer(s, 8, 30, 10, first_seen="2025-01-01"))).json()
        assert r["reason_codes"] == ["ACCOUNT_FROZEN"] and r["balance_after"] == 85000
        # salary into frozen account still credited
        r = (await c.post("/decide", json=ev(s, 9, "SALARY_CREDIT", 31, customer=CUST, account_id="A-1",
                                             amount=500, source="ACME"))).json()
        assert r["decision"] == "APPROVE" and r["balance_after"] == 85500
        # FRAUD verdict on held seq 6 releases 15000 and marks payee
        await c.post("/decide", json=ev(s, 10, "ANALYST_VERDICT", 32, ref_seq=6, verdict="FRAUD"))
        r = (await c.post("/decide", json=ev(s, 11, "SALARY_CREDIT", 33, customer=CUST, account_id="A-1",
                                             amount=1, source="ACME"))).json()
        assert r["balance_after"] == 100501
        # insufficient funds on A-2
        r = (await c.post("/decide", json=transfer(s, 12, 34, 6000, first_seen="2025-01-01", acct="A-2",
                                                    cust=CUST2))).json()
        assert r["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    run(go())


def test_gap_timeout_and_stale(client):
    async def go():
        c, s = client, "T-2"
        await c.post("/decide", json=start(s))
        t0 = asyncio.get_running_loop().time()
        r = await c.post("/decide", json=ev(s, 3, "SIM_SWAP", 5, customer=CUST))   # seq 2 lost
        assert r.json()["decision"] == "ACK"
        assert asyncio.get_running_loop().time() - t0 >= 1.4
        r = await c.post("/decide", json=ev(s, 2, "SIM_SWAP", 4, customer=CUST))
        assert r.status_code == 409 and r.json() == {"error": "STALE_SEQ"}
    run(go())


def test_validation(client):
    async def go():
        c, s = client, "T-3"
        r = await c.post("/decide", content=b"{not json")
        assert r.status_code == 400 and r.json()["error"] == "MALFORMED_JSON"
        r = await c.post("/decide", content=b"[1]")
        assert r.json()["error"] == "MALFORMED_JSON"
        r = await c.post("/decide", json=ev("NOPE", 2, "SIM_SWAP", 1, customer=CUST))
        assert r.json()["error"] == "UNKNOWN_SESSION"
        await c.post("/decide", json=start(s))
        bad = transfer(s, 2, 1, 100); bad["amount"] = -5
        assert (await c.post("/decide", json=bad)).json()["error"] == "INVALID_FIELD"
        bad = transfer(s, 2, 1, 100); del bad["rail"]
        assert (await c.post("/decide", json=bad)).json()["error"] == "MISSING_FIELD"
        bad = transfer(s, 2, 1, 100); bad["device_id"] = None
        assert (await c.post("/decide", json=bad)).json()["error"] == "MISSING_FIELD"
        bad = transfer(s, 2, 1, 100); bad["type"] = "TELEPORT"
        assert (await c.post("/decide", json=bad)).json()["error"] == "UNKNOWN_TYPE"
        bad = transfer(s, 2, 1, 100); bad["ts"] = "2026-12-10 23:01:00"
        assert (await c.post("/decide", json=bad)).json()["error"] == "INVALID_FIELD"
        bad = transfer(s, 2, 1, 100, rail="INTERNAL", to="A-77")
        assert (await c.post("/decide", json=bad)).json()["error"] == "UNKNOWN_ACCOUNT"
        # the invalid deliveries did not take seq 2's turn
        r = await c.post("/decide", json=transfer(s, 2, 1, 100, rail="INTERNAL", to="A-2"))
        assert r.json()["decision"] == "APPROVE" and r.json()["balance_after"] == 99900
        r = await c.post("/decide", json=ev(s, 3, "SALARY_CREDIT", 2, customer=CUST2, account_id="A-2",
                                            amount=1, source="x"))
        assert r.json()["balance_after"] == 5101
    run(go())


def test_hold_capacity_and_concurrency(client):
    async def go():
        c, s = client, "T-4"
        hold_all = "Hold every one for the analysts with no fraud reason; all of an empty list of conditions is met. Keep checking the rest."
        compiler.seed(hold_all, {"when": {"all": []}, "then": {"decision": "HOLD", "reason": "NONE"}, "stop": False})
        rules = {"version": "H", "default": {"decision": "APPROVE", "reason": "NONE"},
                 "rules": [{"id": "H1", "priority": 1, "enabled": True, "text": hold_all}]}
        await c.post("/decide", json=start(s, cap=1, rules=rules))
        # burst: 30 transfers of 4000 from A-1 (100000), sent concurrently, shuffled
        import random
        seqs = list(range(2, 32)); random.shuffle(seqs)
        rs = await asyncio.gather(*(c.post("/decide", json=transfer(s, q, 1 + q // 2, 4000, first_seen="2025-01-01"))
                                    for q in seqs))
        by = {q: r.json() for q, r in zip(seqs, rs)}
        assert by[2]["decision"] == "HOLD"
        assert by[3]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"] and by[3]["decision"] == "APPROVE"
        assert by[27]["reason_codes"] == ["INSUFFICIENT_FUNDS"]   # seqs 2..26 use 25 * 4000
        assert by[26]["balance_after"] == 0
    run(go())
