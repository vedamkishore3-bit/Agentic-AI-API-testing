# proj8 — Generic Agentic API Tester

**proj8** is a fully **generic**, **reusable** agentic AI framework for testing
any OpenAPI-compliant REST API. Point it at `appl`, `appl2`, or any other
project — zero code changes needed.

```
┌─────────────────────────────────────────────────────────────────┐
│                        proj8 Architecture                       │
├──────────────┬──────────────┬──────────────┬────────────────────┤
│  RAG Layer   │Context Layer │  MCP Layer   │   Agent Layer      │
│              │              │              │                    │
│ SpecLoader   │ContextEngine │ mcp/server.py│  agent.py          │
│ (indexes     │ (builds      │ (dynamically │  (Claude in        │
│  OpenAPI     │  grounded    │  registers   │  agentic tool-use  │
│  spec into   │  prompts     │  tools from  │  loop; reads RAG + │
│  searchable  │  from RAG +  │  any OpenAPI │  memory; writes    │
│  chunks)     │  memory)     │  spec)       │  state ledger)     │
│              │              │              │                    │
│ TestMemory   │              │              │  TestPlanGenerator │
│ (episodic    │              │              │  (auto-generates   │
│  memory +    │              │              │  CRUD test cases   │
│  state       │              │              │  from spec)        │
│  ledger)     │              │              │                    │
└──────────────┴──────────────┴──────────────┴────────────────────┘
                                    │
                               HTTP calls
                                    ▼
                        ┌───────────────────┐
                        │  Any REST API     │
                        │  appl / appl2 /…  │
                        └───────────────────┘
```

---

## Key Design Principles

### 1. Generic — not tied to any project
- `mcp/server.py` fetches the OpenAPI spec at startup and **dynamically
  registers one MCP tool per endpoint** — no hardcoded paths or field names.
- `tests/plan_generator.py` reads the spec and **auto-generates CRUD test
  cases** for every discovered resource.
- To test a new project: just change `--target`.

### 2. RAG (Retrieval-Augmented Generation)
- `rag/spec_loader.py` parses the OpenAPI spec into semantic **Chunks**
  (endpoints, schemas, info) and builds a lightweight TF-IDF vector index.
- Before each test, the context engine **retrieves the most relevant chunks**
  and injects them into the agent's prompt — Claude never hallucinates field
  names; it reads them from the actual spec.

### 3. Contextual Engineering
- `context/engine.py` constructs the system prompt dynamically from
  **four grounded layers**:
  - **Layer 1** — API knowledge (from RAG)
  - **Layer 2** — Execution memory (past results + state ledger)
  - **Layer 3** — Current test goal
  - **Layer 4** — Rules + output format contract
- The system prompt is **refreshed every 10 iterations** so Claude never
  loses track of what was created or what tests already ran.

### 4. Episodic Memory + State Ledger
- `rag/test_memory.py` tracks every test result and a **key-value state
  ledger** (e.g. `phones_seq_no_last = 5`).
- Claude is told to use only IDs from the state ledger — it never invents them.
- Auto-extraction scans CREATE responses and stores IDs automatically.

---

## Project Structure

```
proj8/
├── agent.py                  ← Entry point (orchestrator)
├── requirements.txt
├── mcp_config.json           ← Claude Desktop MCP config
│
├── mcp/
│   └── server.py             ← Generic MCP server (dynamic tools)
│
├── rag/
│   ├── spec_loader.py        ← OpenAPI → vector chunks (RAG)
│   └── test_memory.py        ← Test results + state ledger
│
├── context/
│   └── engine.py             ← Contextual engineering (prompt builder)
│
├── tests/
│   └── plan_generator.py     ← Auto CRUD test plan from spec
│
└── reports/
    └── writer.py             ← HTML + JSON report output
```

---

## Quick Start

### Prerequisites

```bash
# Terminal 1 — start the API under test
cd ../appl
pip install -r requirements.txt
uvicorn main:app --reload --port 8000

# Terminal 2 — run proj8
cd ../proj8
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
python agent.py --target http://localhost:8000
```

### Test a different project

```bash
# appl2 running on port 9000
python agent.py --target http://localhost:9000

# Remote staging server
python agent.py --target https://api.staging.example.com

# Custom spec path
python agent.py --target http://localhost:8000 --spec /api/swagger.json
```

### Save reports to a custom directory

```bash
python agent.py --target http://localhost:8000 --report-dir ./test-results
```

---

## Auto-Generated Test Scenarios

For every resource discovered in the OpenAPI spec, proj8 generates:

| Scenario | What it tests | Expected |
|----------|--------------|---------|
| Health Check | Server reachable | status ok |
| List (empty) | GET all on fresh state | 200, array |
| Create × 3 | POST valid records | 201, fields match |
| List (full) | GET all after creates | 200, len == 3 |
| Get one | GET by ID | 200, correct record |
| Duplicate | POST same unique field | 409 |
| Not found | GET non-existent ID | 404 |
| Update | PUT with changed fields | 200, fields updated |
| Delete one | DELETE single | 200/204 |
| Delete all | DELETE all | 200 |
| Verify empty | GET after delete-all | 200, [] |
| Delete idempotent | DELETE all again | 200 (no crash) |

---

## Reports

After each run, proj8 saves:
- `reports/report_<host>_<timestamp>.json`
- `reports/report_<host>_<timestamp>.html`  ← open in browser

---

## Using with Claude Desktop (interactive mode)

Copy `mcp_config.json` into your Claude Desktop MCP config, update the
`BASE_URL`, and you can interactively test any API by chatting with Claude.

---

## Adding to proj8 (extending)

| What you want | Where to edit |
|--------------|--------------|
| New test scenario type | `tests/plan_generator.py` |
| Custom prompt rules | `context/engine.py` — `_RULES` |
| Richer fake data | `tests/plan_generator.py` — `_fake_value()` |
| Auth headers | `mcp/server.py` — `_client` init |
| New report format | `reports/writer.py` |
