"""See what the LLM compiles a ruleset's English into, before the grader does.

  python compile_check.py Night_Watch_Night_0.json     # every ruleset in a Night file
  python compile_check.py "If the customer's SIM was swapped ..."   # one text

Translations are cached in data/compile_cache.json; commit that file so your deployed service
starts with them. Edit an entry by hand if a translation is wrong.
"""
import asyncio
import json
import sys

import httpx

from app import compiler


def texts_from_night(path):
    night = json.load(open(path, encoding="utf-8"))
    for d in night["deliveries"]:
        ev = d.get("event")
        if not isinstance(ev, dict):
            continue
        rs = ev.get("rules") or (ev.get("config") or {}).get("rules")
        if isinstance(rs, dict):
            for r in rs.get("rules", []):
                yield r.get("id"), r.get("text")


async def main(arg):
    items = list(texts_from_night(arg)) if arg.endswith(".json") else [("text", arg)]
    seen = set()
    async with httpx.AsyncClient(timeout=30) as client:
        for rid, text in items:
            if not text or text in seen:
                continue
            seen.add(text)
            print(f"\n=== {rid}\n{text}")
            try:
                print(json.dumps(await compiler.compile_text(client, text), indent=1, ensure_ascii=False))
            except Exception as e:
                print("FAILED:", repr(e))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
