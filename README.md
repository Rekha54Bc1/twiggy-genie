# Twiggy Genie

Order food from any AI assistant over MCP, or from Genie, the built-in web chat.

**Live link:** _add after deploying_

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
SEED_DEMO=true uvicorn app.main:app --reload      # http://localhost:8000
python -m pytest -q
python -m evals.run
```

The database is created and seeded from `data/` on first start (SQLite by default, Postgres through `DATABASE_URL`).
Settings are listed in [.env.example](.env.example). The app reads real environment variables, so to use a
`.env` file add `--env-file .env` to the `uvicorn` command and install `python-dotenv`.

## Test logins

With `SEED_DEMO=true`: `demo@twiggy.test` / `twiggy-demo-123` (Bengaluru, vegetarian, peanut allergy).
You can also create your own account on the sign-up screen.

## Get a test token

```bash
curl -s http://localhost:8000/api/eval/token -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Returns `{"token":"tg_..."}`, a fresh user with that profile. Use it as the MCP bearer token.

## Connect an MCP client

Endpoint: `POST /mcp` (Streamable HTTP, stateless), header `Authorization: Bearer <token>`.

MCP Inspector:

```bash
npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http \
  --header "Authorization: Bearer $TOKEN" --method tools/list
```

Cursor (`~/.cursor/mcp.json`):

```json
{"mcpServers": {"twiggy": {"url": "http://localhost:8000/mcp", "headers": {"Authorization": "Bearer tg_..."}}}}
```

Claude Desktop, through the `mcp-remote` bridge:

```json
{"mcpServers": {"twiggy": {"command": "npx", "args": ["-y", "mcp-remote", "https://YOUR-HOST/mcp",
  "--header", "Authorization: Bearer tg_..."]}}}
```

| Tool | Does |
|---|---|
| `search_restaurants` | Filters: query, cuisine, veg, price, rating, ETA, spice, category, extra allergens |
| `get_menu` | Safe dishes for one restaurant (`include_blocked` shows the rest with the reason) |
| `add_to_cart` | Adds or, with a negative quantity, reduces |
| `view_cart` | Items, total, ETA, warnings |
| `preview_order` | Returns a `confirmation_id` (single use, 5 minutes) |
| `place_order` | Needs that id. Above ₹2,000 the first call is refused |
| `track_order` / `cancel_order` | Status; cancel while PLACED or ACCEPTED |

## Deploy (Render and Neon)

1. Create a Postgres database on Neon and copy its connection string.
2. On Render choose New, Blueprint, and pick this repo (`render.yaml`).
3. Set `DATABASE_URL` and the three `LLM_*` values.
4. After the first deploy, set `ALLOWED_HOSTS` to your host name (for example `twiggy-genie.onrender.com`).

Render's free plan sleeps when idle, so the first request after a pause is slow.

## Feature status

| Item | Status | Notes |
|---|---|---|
| M1 Auth and profile | Done | scrypt passwords, hashed expiring tokens, HttpOnly cookie |
| M2 Commerce API | Done | ETA = prep + straight-line travel at 20 km/h |
| M3 MCP server | Done | Checked with MCP Inspector and the Python SDK client; Claude Desktop and Cursor not yet tried |
| M4 Genie agent | Done, with a caveat | LLM path tested with a scripted model only, not yet a real provider |
| M5 Guardrails | Done | Enforced in code, see ARCHITECTURE.md |
| M6 Evals | Rule-based run only | LLM run pending an API key |
| G1 Streaming and tool trace | Done | |
| G2 Preference memory | Basic | "my usual" repeats your most frequent order; the LLM also sees recent orders |
| G3 Live tracking | Done | SSE into the chat |
| Voice (bonus) | Built, untested with a microphone | Browser speech APIs; works best in Chrome |
| Hinglish (bonus) | Partial | A few phrases in rule mode |
| Time-of-day suggestions (bonus) | Done | Suggestion chips |
| Group orders, weather | Not built | |

## Eval results

Rule-based mode, all 40 sample intents, run through `/api/chat` and the MCP tools:

| Metric | Value |
|---|---|
| Task success | 40 / 40 |
| Constraint violations | 0 |
| Average tool calls | 2.62 |
| Latency (mean, in process, no network) | about 0.04 s |
| Cost | $0 (no model) |

**Read this before trusting 40/40.** The rule parser was written with these intents in view, so the score shows
the flows work, not that Genie understands new phrasings. A probe with 11 unseen sentences found real gaps (see
below). The sample set also repeats about ten request types across cities.

How it scores: the script checks cart contents against the raw dataset for allergen, diet and budget breaks, and
checks that nothing is ordered before "yes". When Genie offers numbered alternatives to an order request, the
script's "user" picks the first one. Results are in [evals/results](evals/results).

To run with a model:

```bash
LLM_BASE_URL=... LLM_API_KEY=... LLM_MODEL=... python -m evals.run --delay 5
```

### Failures found and what changed

- **Dishes missing from a city.** Pune has no biryani in the dataset. Genie first said "within your limits" and
  offered unrelated dishes. It now says no open restaurant in the city has it, and tries the same kind of dish first.
- **Unrecognised allergy phrasings.** "Peanuts make me sick" and "can't have gluten" were ignored. Now any sentence
  that signals someone cannot eat something excludes every allergen it names. This errs on the side of blocking.
- **"No more than 400"** was read as a quantity of 400. It is now a budget.

## Known limitations

- Over MCP the server cannot prove a human said yes. It can only require the preview id, and a second call above
  ₹2,000. In Genie, the "yes" is checked by code.
- The profile budget is a warning over MCP, not a block. A budget stated in Genie's chat is a hard cap.
- Allergen safety depends on the dataset's tags.
- `open_hours` is ignored unless `ENFORCE_HOURS=true`; `is_open: false` is always enforced.
- Rule mode handles common ordering phrases only.
- A restaurant in another city than the user's profile cannot take the order, so use a token whose `city`
  matches (for example Bengaluru for R001).
- Rate limits are in memory, per instance. No email verification or password reset.

## AI usage log

| Date | Tool | What it did |
|---|---|---|
| 2026-12-27 | Claude (Anthropic) | Wrote the initial code, tests, eval script and documents from the problem statement |

_Add your own entries for what you reviewed, changed and tested._
