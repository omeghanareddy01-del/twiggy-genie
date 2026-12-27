# Twiggy Genie: order food from any AI assistant over MCP

Live app: https://twiggy-genie-qsrm.onrender.com
MCP endpoint: https://twiggy-genie-qsrm.onrender.com/mcp
(Free hosting: the first request after a quiet period can take about a minute.)

## Test login

Email `demo2@twiggy.test`, password `genie-demo-123` (veg, no peanuts, Bengaluru, Rs 500). It is a shared demo account.

## Feature status

| Feature | Status |
|---|---|
| Auth, profiles, commerce API | Done |
| MCP server (8 tools, per-user bearer token), tested with MCP Inspector | Done |
| Chat agent with streaming, tool calls, cart, order tracker | Done |
| Guardrails (diet, allergens, confirmation, Rs 2000 re-ask) | Done |
| Evals | Done, simple checks (see below) |
| Voice input and output (English, Telugu, Hindi) | Done, depends on browser support |
| Persistent database | Postgres when `DATABASE_URL` is set, SQLite otherwise |

## Get a test token

`POST /api/eval/token` creates a fresh user and returns `{"token": "..."}`.

PowerShell:

    $body = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
    Invoke-RestMethod -Method Post -Uri https://twiggy-genie-qsrm.onrender.com/api/eval/token -ContentType "application/json" -Body $body

bash:

    curl -X POST https://twiggy-genie-qsrm.onrender.com/api/eval/token -H "Content-Type: application/json" -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'

- diet: `veg`, `jain`, `eggetarian`, `nonveg`
- allergens: `peanut`, `tree_nut`, `dairy`, `gluten`, `soy`, `egg`, `shellfish`

Connect any MCP client (Streamable HTTP) to `/mcp` with the header `Authorization: Bearer <token>`.

## MCP tools

| Tool | What it does |
|---|---|
| search_restaurants | Open restaurants in your city, only dishes safe for your profile |
| get_menu | One restaurant's menu, filtered for your profile |
| add_to_cart / view_cart | Edit and read the cart (one restaurant at a time) |
| preview_order | Returns total, ETA and a confirmation id (5 minutes, single use) |
| place_order | Needs a valid confirmation id |
| track_order / cancel_order | Status; cancel only while PLACED or ACCEPTED |

## Run locally

    pip install -r requirements.txt
    python test_api.py
    uvicorn main:app --reload

Open http://127.0.0.1:8000 for the chat UI, `/docs` for the REST API.
The chat needs `GEMINI_API_KEY` in the environment (never commit it). Optional: `GEMINI_MODEL`, `PORT` (must match the server port).

## Evals

`python evals.py` runs the first 25 intents of `data/intents.json` through the real agent and MCP server and writes `EVALS.md`.

Run on 2026-12-27, model gemini-3.5-flash-lite, 25 different request texts, one user turn per intent:

| Metric | Value |
|---|---|
| Intents finished | 25 |
| Task success | 25/25 (100%) |
| Intents with a constraint violation | 0 |
| Average tool calls | 2.9 |
| Average latency | 12.1 s |
| Estimated cost per intent (paid tier price) | $0.00196 |

### Read these numbers with care

- Each intent is a single turn, so placing an order after "yes" is not covered here.
- The checks are simple: for example, "asked the user" means the reply contains a question mark, and an empty cart passes the price check.

Manual tests on the live site found two failures the evals did not catch:

1. The user asked for food under Rs 300, the cart total was Rs 343, and the agent did not point it out. Fix: `agent.py` now reads a limit typed in the message and warns when the cart goes above it.
2. For an order above Rs 2000, after one "yes" the agent said the order was placed, although the code had not placed it. Fix: `agent.py` now says the order is not placed yet and asks for a second "yes".

## AI usage log

| Tool | Used for |
|---|---|
| Claude | Writing and debugging most of the code, tests, evals and documents |
| Gemini (gemini-3.5-flash-lite) | The model inside the Genie agent |

I ran the tests and evals on my own machine, deployed the app and tested it on the live site.

## Known limitations

- Without `DATABASE_URL` the app uses SQLite, which Render's free plan wipes on restart or sleep. The Postgres path uses one shared connection.
- Chat history is kept in server memory.
- A price limit typed in chat is detected only in common phrasings ("under 300", "300 lopu"). It warns the user; it does not block the order.
- The "user said yes" check is in the chat agent. External MCP clients are protected by the confirmation id, but the server cannot verify that their user agreed.
