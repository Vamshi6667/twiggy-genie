# Twiggy Genie

Twiggy Commerce API, a remote MCP server, and Genie, a web agent that orders through those same MCP tools.

```
Claude / Cursor / Inspector ──┐
                              ├─ /mcp (Streamable HTTP, bearer token) ─┐
Genie (web chat ─ /api/chat) ─┘                                        ├─ Commerce service ─ SQLite
REST /api/* ───────────────────────────────────────────────────────────┘        └─ order simulator
```

## Run

```bash
pip install -r requirements.txt
mkdir -p data/twiggy           # unzip twiggy_genie_v1.zip here, then delete twiggy.db if it exists
export LLM_API_KEY=... LLM_MODEL=...   # any OpenAI-compatible, tool-calling model
python main.py                 # http://127.0.0.1:8000
```

`.env.example` lists all settings (export them; the file is not read automatically).
Base URLs: Groq `https://api.groq.com/openai/v1`, Gemini `https://generativelanguage.googleapis.com/v1beta/openai`,
OpenRouter `https://openrouter.ai/api/v1`. MCP and the REST API work without an LLM key.

Without a dataset the app seeds **generated stand-in data** and prints a warning.

Check how your dataset is read with `python check_data.py`.

## Deploy to Vercel

```bash
npm i -g vercel
vercel          # first deploy, answers the setup questions
vercel --prod
```

Set `LLM_API_KEY`, `LLM_MODEL` (and `LLM_BASE_URL`) in the project's environment variables, then redeploy.

**Demo use only.** SQLite lives in `/tmp`, which is per instance and temporary: accounts, carts, orders and
tokens can disappear, or be missing on another instance. The automated test contract needs tokens that last,
so for grading use a host with a persistent disk, or move the database to Postgres first.

## Get a test token

```bash
curl -s http://127.0.0.1:8000/api/eval/token -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":500}'
```

MCP Inspector: `npx @modelcontextprotocol/inspector`, transport *Streamable HTTP*, URL
`http://127.0.0.1:8000/mcp`, header `Authorization: Bearer <token>`.

Cursor (`~/.cursor/mcp.json`):

```json
{"mcpServers": {"twiggy": {"url": "http://127.0.0.1:8000/mcp", "headers": {"Authorization": "Bearer <token>"}}}}
```

Claude Desktop, through the `mcp-remote` bridge:

```json
{"mcpServers": {"twiggy": {"command": "npx",
  "args": ["mcp-remote", "http://127.0.0.1:8000/mcp", "--header", "Authorization: Bearer <token>"]}}}
```

The eval endpoint is open, as the test contract requires. Set `ENABLE_EVAL_TOKEN=0` on a real deployment.

## Tools

`search_restaurants`, `get_menu`, `add_to_cart` (also sets quantity; 0 removes), `view_cart`,
`preview_order`, `place_order`, `track_order`, `cancel_order`. All have typed input and output schemas.

## Guardrails (in code)

| Rule | Where |
|---|---|
| Allergens and diet, checked at search, menu, add, preview and place; missing allergen data blocks the dish | `twiggy/guardrails.py`, `service.py` |
| `place_order` needs a confirmation id: per user, 5 minutes, single use, void if cart or address changes | `service.py` |
| Above ₹2,000 needs a second acknowledgement | `service.py`, `genie/agent.py` |
| Genie's model has no `place_order`; code places the order only after a whole-message "yes" to a shown preview | `genie/agent.py` |
| Limits said in chat ("no peanuts", "under ₹300") are extracted by code and forced into tool calls | `genie/limits.py` |
| Restaurant descriptions never reach a model; names are cleaned | `guardrails.clean_text` |

Limits of these guarantees:
- An external MCP client's model can call `preview_order` then `place_order` on its own, or set
  `acknowledge_high_value`. The server cannot prove a human said yes; only Genie enforces that.
- Phrase extraction covers common English and Hinglish wording, not every phrasing. Profile allergens and diet
  are always enforced regardless.
- ETA is the slowest dish's prep time plus 4 minutes per straight-line km. No fees or taxes are modelled.
- Chat sessions are held in memory, so run one server process.

## Extras
Streaming with tool trace, "your usual" from past orders, live order status over SSE, browser voice input
and spoken reply (where the browser supports it), Hinglish.

## Tests and evals

```bash
python -m pytest -q      # no LLM needed; includes a scripted hostile model
python -m evals.run      # needs LLM_API_KEY and LLM_MODEL; writes evals/results.md
```

### Eval results

**Not yet run.** No numbers are reported until `python -m evals.run` has been run with a real model.
`evals/cases.json` holds 28 cases written for the stand-in data, not the 40 provided sample intents;
those still need converting to this format.
