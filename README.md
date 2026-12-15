# WikiVectors for Open WebUI

Give any model in [Open WebUI](https://openwebui.com/) (Ollama, vLLM, LM Studio, OpenAI, Claude, Gemini) current English Wikipedia search, cited answers, batch claim checking, full pages, infobox facts, and data tables — kept fresh within the hour via [WikiVectors](https://wikivectors.com).

## Option 1: Install the Python Tool (recommended, with clickable citations)

Zero extra pip dependencies — works in both standard Open WebUI and Open WebUI Tool Sandbox. Emits live status updates and clickable Wikipedia revision citations directly into chat messages.

1. In Open WebUI, open **Workspace > Tools**, click **+**, and choose **Import from URL**.
2. Paste:

   ```text
   https://wikivectors.com/files/wikivectors-open-webui.py
   ```

   (Or copy `wikivectors_wikipedia.py` from this repository and paste it in **Workspace > Tools > + > Create**.)
3. Click **Save**, open the tool's **Valves** (gear icon), and paste your `wv_live_...` API key into `api_key` (or set `WIKIVECTORS_KEY` / `WIKIVECTORS_API_KEY` on the server; individual chat users can also set a personal key under **Controls > Valves**). Get a free key (1,000 searches/month, no credit card) at [wikivectors.com](https://wikivectors.com).
4. In any chat, click **+** (Tools) and enable **WikiVectors Wikipedia**.

### Tools included

| Method | Endpoint | What it does |
| --- | --- | --- |
| `search_wikipedia` | `POST /v1/search` | Hybrid semantic + keyword search over current English Wikipedia paragraphs with links and revision IDs |
| `answer_from_wikipedia` | `POST /v1/answer` | Short factual answer citing its Wikipedia paragraphs, or `answered: false` instead of guessing |
| `check_wikipedia_claims` | `POST /v1/answer` (`checks`) | Batch fact-check 1–10 typed claims (`yes_no`, `choice`, `number`, `text`) in parallel |
| `get_wikipedia_page` | `POST /v1/pages` | Read a Wikipedia page summary, full sectioned text (`full=true`), or a historical revision (`as_of`) |
| `get_wikipedia_facts` | `GET /v1/pages/{title}/facts` | Structured infobox facts (birth date, founders, headquarters, population, dates) |
| `get_wikipedia_tables` | `GET /v1/pages/{title}/tables` | Structured data tables (columns and rows, optionally a single 1-based `table`) |

## Option 2: Connect via Streamable HTTP MCP (all 11 MCP tools)

In **Admin Settings > Integrations > Add Connection**:

- **Type:** `MCP (Streamable HTTP)`
- **URL:** `https://wikivectors.com/mcp` with **Auth: Bearer** and your `wv_live_...` key — or `https://wikivectors.com/mcp/connect` with **Auth: OAuth 2.1** for per-user sign-in.

## Option 3: Connect via OpenAPI Tool Server

In **Admin Settings > Integrations > Add Connection**:

- **Type:** `OpenAPI`
- **URL:** `https://wikivectors.com` (OpenAPI spec at `/openapi.json`) with **Auth: Bearer** and your `wv_live_...` key.

## Development and tests

```bash
python -m unittest discover -s tests -v
```

## Links

- Documentation: [https://wikivectors.com/docs/frameworks#open-webui](https://wikivectors.com/docs/frameworks#open-webui)
- MCP docs: [https://wikivectors.com/docs/mcp](https://wikivectors.com/docs/mcp)
- API reference: [https://wikivectors.com/docs](https://wikivectors.com/docs)
- License: MIT (Wikipedia content returned by the API is licensed under CC BY-SA 4.0)
