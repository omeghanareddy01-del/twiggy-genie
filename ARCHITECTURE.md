# Architecture

    Browser UI --> /api/chat (agent.py) --> Gemini
                         |
                         v  same token
    Any MCP client --> /mcp (main.py) --> store.py --> Postgres/SQLite + data/*.json
    REST clients   --> /api/*  (main.py) --^

## Files

| File | Job |
|---|---|
| store.py | All business rules: users, diet and allergen filter, cart, confirmation ids, orders |
| main.py | REST API and MCP tools; thin wrappers over store.py |
| agent.py | Chat agent: Gemini tool loop and the confirmation guard |
| static/index.html | Web UI: chat, cart, order tracker, voice |
| test_api.py | REST tests |
| evals.py | End-to-end agent evals |

REST and MCP call the same functions, so a rule cannot differ between them. The chat agent uses the same `/mcp` endpoint as outside clients.

## Data model

users (id, email, password hash, token, profile), carts (user_id, items), confirmations (id, user_id, cart snapshot, expiry), orders (id, user_id, data, placed time, cancelled).

Passwords are hashed with PBKDF2. Every query is scoped to the user found from the bearer token.

## Why the confirmation id lives in code

A prompt can be ignored or overridden by injected text. `preview_order` stores a random id together with a snapshot of the cart. `place_order` rejects it if it is unknown, expired (5 minutes), already used, belongs to another user, or the cart has changed.

In the chat agent there is a second guard: `place_order` runs only if the user's current message is a short "yes" (yes, ok, haan, avunu and similar) and the id came from a preview in an earlier turn. The id the model sends is ignored and replaced by the stored one.

## Ask or act

The system prompt tells the model to ask one clarifying question when a request is ambiguous, and otherwise to use tools. Ordering always stops at the preview to ask. Above Rs 2000 `preview_order` returns no id until the user says yes once more; the agent sets `high_value_ok` itself, not the model.

## Safety

- Diet and allergens are filtered in `allowed()` and checked again in `add_to_cart` and `place_order`.
- Restaurant descriptions (which contain prompt injections) are removed when the data is loaded.
- Closed restaurants are hidden from search and cannot take orders.

## Order lifecycle and ETA

PLACED > ACCEPTED > PREPARING > OUT_FOR_DELIVERY > DELIVERED. Status is computed from the time since the order was placed (60 s per step), so no background worker is needed. ETA is preparation time plus straight-line distance at 20 km/h.

## Trade-offs

Data lives in Postgres (Neon) when `DATABASE_URL` is set and in SQLite for local runs and tests; the same SQL runs on both. A single locked connection and in-memory chat history keep a solo build simple but do not scale past one server.
