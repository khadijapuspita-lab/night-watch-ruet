import asyncio, httpx
from app.main import app

def test_idempotency_and_409():
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            ev = {
                "session_id": "S-IDEMP", "seq": 1, "type": "SESSION_START",
                "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
                "config": {
                    "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
                    "hold_capacity_per_hour": 1, "gap_timeout_ms": 1500,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                    "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}
                }
            }
            r1 = await c.post("/decide", json=ev)
            r2 = await c.post("/decide", json=ev)
            assert r1.status_code == 200 and r2.json() == r1.json()
            r3 = await c.post("/decide", json=dict(ev, ts="2026-12-10T22:01:00+06:00"))
            assert r3.status_code == 409 and r3.json()["error"] == "PAYLOAD_MISMATCH"
    asyncio.run(go())
