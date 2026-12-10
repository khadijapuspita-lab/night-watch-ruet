"""Replay a Night file (e.g. Night_Watch_Night_0.json) against a running service and diff every answer.

  python replay.py Night_Watch_Night_0.json                       # against http://localhost:8000
  python replay.py Night_Watch_Night_0.json https://your-app.onrender.com

Deliveries are sent in file order. Consecutive deliveries of the same non-"seq" wave are sent
concurrently with a small stagger (that is how an out-of-order wave arrives).
The session_id gets a random suffix so you can replay many times against the same server.
"""
import asyncio
import json
import sys
import uuid

import httpx

IGNORED = {"explanation"}


def diff(exp, got, path=""):
    out = []
    if isinstance(exp, dict) and isinstance(got, dict):
        for k, v in exp.items():
            if k in IGNORED:
                continue
            if k == "balance_after" and v is None and k not in got:
                continue
            if k not in got:
                out.append(f"{path}{k}: missing (expected {v!r})")
            else:
                out += diff(v, got[k], f"{path}{k}.")
        return out
    if exp != got or type(exp) is not type(got):
        out.append(f"{path.rstrip('.')}: expected {exp!r}, got {got!r}")
    return out


async def main(path, base):
    night = json.load(open(path, encoding="utf-8"))
    suffix = "-" + uuid.uuid4().hex[:6]
    dels = night["deliveries"]
    groups, cur = [], []
    for d in dels:
        w = d.get("wave", "seq")
        w = json.dumps(w, sort_keys=True) if not isinstance(w, str) else w
        if cur and (w == "seq" or w != cur[0][0]):
            groups.append(cur); cur = []
        cur.append((w, d))
    if cur:
        groups.append(cur)

    bad = total = 0
    async with httpx.AsyncClient(base_url=base, timeout=10) as c:
        async def send(d, delay):
            await asyncio.sleep(delay)
            ev = d["event"]
            if isinstance(ev, dict) and "session_id" in ev:
                ev = {**ev, "session_id": str(ev["session_id"]) + suffix}
            body = ev if isinstance(ev, (dict, list)) else None
            if body is None:
                r = await c.post("/decide", content=str(ev).encode(), headers={"content-type": "application/json"})
            else:
                r = await c.post("/decide", json=body)
            try:
                return r.status_code, r.json()
            except Exception:
                return r.status_code, r.text

        for g in groups:
            res = await asyncio.gather(*(send(d, i * 0.05) for i, (_, d) in enumerate(g)))
            for (_, d), (st, body) in zip(g, res):
                total += 1
                ev = d["event"]
                label = f"seq {ev.get('seq')} {ev.get('type')}" if isinstance(ev, dict) else "raw"
                problems = []
                if st != d["status"]:
                    problems.append(f"status: expected {d['status']}, got {st}")
                problems += diff(d["body"], body)
                if problems:
                    bad += 1
                    print(f"FAIL {label}:\n   " + "\n   ".join(problems))
                else:
                    print(f"ok   {label}")
    print(f"\n{total - bad}/{total} deliveries match")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8000"))
