# Twiggy Genie: commerce API + MCP server

    pip install -r requirements.txt
    python test_api.py
    uvicorn main:app --reload

- API docs: `/docs`
- MCP endpoint (Streamable HTTP): `/mcp` with `Authorization: Bearer <token>`
- Test token: `POST /api/eval/token` with `{"diet":"veg","allergens":[],"city":"Bengaluru","budget":500}`

## Genie web chat (`/`)
Set `GEMINI_API_KEY` in the environment (never commit it). Optional: `GEMINI_MODEL`, `PORT` (must match the server port).
`place_order` runs only when the user's message is a plain "yes" to a preview from an earlier turn (checked in `agent.py`).
