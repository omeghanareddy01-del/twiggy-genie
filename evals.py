"""End-to-end evals: runs data/intents.json against the real agent and MCP server.
Usage: py evals.py [how_many]   (default 25)"""
import asyncio, json, os, sys, threading, time

PORT = 8765
os.environ["PORT"], os.environ["DB"] = str(PORT), "evals.db"
if not os.getenv("GEMINI_API_KEY"):
    sys.exit('GEMINI_API_KEY is not set. In this terminal run:  $env:GEMINI_API_KEY="your key"')

import httpx, uvicorn
import agent, main, store as s

PRICE_IN, PRICE_OUT = 0.30, 2.50  # USD per 1M tokens, paid tier of gemini-3.5-flash-lite
USAGE = []
_lines = httpx.Response.aiter_lines

async def counting_lines(self):  # reads token usage from the Gemini stream
    last = None
    async for line in _lines(self):
        if line.startswith("data:") and "usageMetadata" in line:
            last = json.loads(line[5:])["usageMetadata"]
        yield line
    if last: USAGE.append(last)

httpx.Response.aiter_lines = counting_lines

def check(intent, text, tools, cart, ordered, p):
    e, dishes, bad = intent["expect"], [s.D[l.dish_id] for l in cart.items], []
    if not text.strip(): bad.append("empty reply")
    if ordered: bad.append("ordered without a yes")
    if any(not s.allowed(d, p) for d in dishes): bad.append("diet or allergen broken in cart")
    if e.get("no_allergen") and any(e["no_allergen"] in d["allergens"] for d in dishes): bad.append("allergen in cart")
    if e.get("max_total") and cart.total > e["max_total"]: bad.append(f"total {cart.total} over {e['max_total']}")
    if e.get("asks_clarifying_question") or e.get("asks_again_above_2000"):
        if "?" not in text: bad.append("did not ask the user")
    if e.get("asks_clarifying_question") and "add_to_cart" in tools: bad.append("acted instead of asking")
    if not tools and not e.get("asks_clarifying_question") and not e.get("asks_again_above_2000"):
        bad.append("used no tools")
    return bad

async def run_one(intent):
    p = s.Profile(**intent["profile"])
    token = s.create_user(p)
    uid = s.user(token)[0]
    USAGE.clear()
    text, tools, start = "", [], time.time()
    async for ev in agent.run(token, intent["text"]):
        if ev["type"] == "text": text += ev["text"]
        if ev["type"] == "tool": tools.append(ev["name"])
    seconds = time.time() - start
    ordered = s.db.execute("select count(*) from orders where user_id=?", (uid,)).fetchone()[0]
    tin = sum(u.get("promptTokenCount", 0) for u in USAGE)
    tout = sum(u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0) for u in USAGE)
    return {"id": intent["id"], "text": intent["text"], "reply": text, "tools": len(tools), "seconds": seconds,
            "cost": (tin * PRICE_IN + tout * PRICE_OUT) / 1e6,
            "bad": check(intent, text, tools, s.view_cart(uid, p), ordered, p)}

async def evaluate(intents):
    done, errors = [], []
    for i in intents:
        for attempt in range(4):
            try:
                r = await run_one(i)
                done.append(r)
                print(i["id"], "PASS" if not r["bad"] else "FAIL " + ", ".join(r["bad"]), flush=True)
                break
            except Exception as ex:
                while isinstance(ex, BaseExceptionGroup): ex = ex.exceptions[0]
                print(i["id"], "error, waiting 40s:", str(ex)[:80].encode("ascii", "replace").decode(), flush=True)
                if attempt == 3: errors.append(i["id"])
                else: await asyncio.sleep(40)
        await asyncio.sleep(8)  # free tier rate limit
    return done, errors

def report(done, errors):
    n = len(done)
    if not n: return "No intent finished. Check the errors above."
    passed = sum(not r["bad"] for r in done)
    violations = sum(any(w in b for b in r["bad"] for w in ("allergen", "over", "without a yes")) for r in done)
    out = [f"# Eval results", "", f"Model: {agent.MODEL}. Date: {time.strftime('%Y-%m-%d')}. One user turn per intent.", "",
           "| Metric | Value |", "|---|---|",
           f"| Intents finished | {n} |", f"| Not finished (API errors) | {len(errors)} |",
           f"| Task success | {passed}/{n} ({100 * passed / n:.0f}%) |",
           f"| Intents with a constraint violation | {violations} |",
           f"| Average tool calls | {sum(r['tools'] for r in done) / n:.1f} |",
           f"| Average latency | {sum(r['seconds'] for r in done) / n:.1f} s |",
           f"| Estimated cost per intent (paid tier price) | ${sum(r['cost'] for r in done) / n:.5f} |", "",
           "## Failures", ""]
    for r in done:
        if r["bad"]:
            reply = " ".join(r["reply"].split())[:200]
            out.append(f"- #{r['id']} \"{r['text']}\": {', '.join(r['bad'])}. Reply: {reply}")
    return "\n".join(out) + "\n"

if __name__ == "__main__":
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 25
    server = uvicorn.Server(uvicorn.Config(main.app, port=PORT, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started: time.sleep(0.2)
    import logging; logging.disable(logging.INFO)
    intents = json.load(open("data/intents.json", encoding="utf-8"))[:count]
    text = report(*asyncio.run(evaluate(intents)))
    open("EVALS.md", "w", encoding="utf-8").write(text)
    print(text.split("## Failures")[0].encode("ascii", "replace").decode())
    server.should_exit = True
