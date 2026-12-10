import asyncio, httpx
from app.main import app

def test_health_and_400_errors():
    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            assert (await c.get("/health")).status_code == 200
            r1 = await c.post("/decide", content=b"{bad")
            assert r1.status_code == 400 and r1.json()["error"] == "MALFORMED_JSON"
            r2 = await c.post("/decide", json={"session_id": "S1"})
            assert r2.status_code == 400 and r2.json()["error"] == "MISSING_FIELD"
    asyncio.run(go())
