# Twiggy Genie: commerce API + MCP server

    pip install -r requirements.txt
    python test_api.py
    uvicorn main:app --reload

- API docs: `/docs`
- MCP endpoint (Streamable HTTP): `/mcp` with `Authorization: Bearer <token>`
- Test token: `POST /api/eval/token` with `{"diet":"veg","allergens":[],"city":"Bengaluru","budget":500}`
