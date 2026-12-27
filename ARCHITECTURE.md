# Architecture

```mermaid
flowchart LR
  B[Browser: chat, cart, tracking] -- REST + SSE --> A[FastAPI]
  A --> G[Genie orchestrator: confirmation gate, chat limits]
  G --> L[LLM brain] & R[Rule brain]
  L & R -- tool calls --> T[Toolbox]
  T -- MCP over in-process HTTP --> M[MCP server /mcp]
  X[Claude, Cursor, Inspector] -- MCP over HTTPS + bearer --> M
  M --> C[Commerce service: all rules]
  A --> C
  C --> D[(Postgres / SQLite)]
```

One Python service. Genie reaches commerce through the same MCP tools as external assistants; it also reads the
cart and order history directly for display and context.

## Data model

```mermaid
erDiagram
  users ||--o{ tokens : has
  users ||--o{ cart_items : has
  users ||--o{ confirmations : has
  users ||--o{ orders : places
  users ||--o| chat_state : has
  restaurants ||--o{ dishes : serves
  dishes ||--o{ cart_items : in
  restaurants ||--o{ orders : receives
```

Orders keep a price snapshot of their items. Tokens are stored as SHA-256 hashes.

## Where each guardrail lives

| Rule | Enforced in |
|---|---|
| Allergen and diet | `guardrails.block_reason`, called at search, menu, add, preview and place |
| Closed restaurant, delivery city | `commerce.add_to_cart`, `preview_order`, `place_order` |
| Order needs a preview | `place_order` consumes a confirmation id bound to user, items, prices, address and food profile |
| Above ₹2,000 | First `place_order` is always refused; a second call must set `confirm_high_value` |
| Wait for "yes" (Genie) | The model is not given `place_order`. Code calls it when the whole message is a yes |
| Limits said in chat | `agent/toolbox.py` adds them to searches and checks every add and preview |
| Injected restaurant text | Descriptions are never returned to any agent, and no tool can change an address |

## Why the confirmation id lives in code

A prompt is a request; a model can ignore it or be talked out of it. The server checks the id itself: it exists,
belongs to this user, is unexpired and unused, and the cart is unchanged since the preview. Single use is an atomic
database update, so two simultaneous calls cannot both succeed.

## How Genie decides to ask or act

It acts when the message gives something to search on: a dish, cuisine, meal type, taste, budget, diet or allergy.
It asks one question when there is none ("something nice") or when "make it two" has nothing to refer to. In LLM
mode the same policy is in the system prompt; the limits above hold either way.

## Trade-offs

- **Deny by omission for injections.** Dropping descriptions entirely is stronger than filtering suspicious
  phrases, at the cost of less colourful answers.
- **Order simulator computed on read.** Status follows from the time since placing, so there is no worker to run or
  restart. SSE polls once a second per watched order.
- **Rule-based fallback.** Gives reproducible evals and keeps the app usable if the LLM is down, but its language
  coverage is narrow.
- **In-process MCP for Genie.** Same protocol and schemas as external clients without a network hop.
- **No migrations.** `create_all` is enough for one version of the schema.
