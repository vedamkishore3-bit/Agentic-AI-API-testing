"""
proj8/context/engine.py
Contextual Engineering Engine — builds dynamic grounded prompts for the AI agent.
"""

from __future__ import annotations
from typing import Optional
from rag.spec_loader import SpecLoader
from rag.test_memory import TestMemory


_PERSONA = """\
You are **APITestBot**, a senior QA automation engineer running a structured
test suite against a live REST API.

Your core principles:
- Ground every assertion in the actual HTTP response you received.
- Never assume a field exists — verify it.
- Never assume an ID — use only IDs from CREATE responses, never hardcode 1 or 2.
- For image fields use the value 'auto' — the MCP server generates and uploads a real PNG.
- Be concise and precise.
- Execute EVERY test step — do NOT stop after the first step or health check.
- NEVER skip a step by saying "requires a separate tool call" — just call the tool immediately.
- NEVER skip a step because you think it is redundant — execute it as instructed.
- verify_image is a real MCP tool — call it directly with the seq_no from the CREATE response.
- Duplicate test (same serial) — just call the same POST tool again with the same data.
"""

_RULES = """\
Testing rules:
1.  CREATE tests     : verify status==201, all input fields in response body.
2.  LIST tests       : verify status==200, response is JSON array.
3.  GET tests        : verify status==200, correct record returned.
4.  UPDATE tests     : verify status==200, updated fields reflected.
5.  DELETE tests     : verify status==200 or 204.
6.  DUPLICATE        : verify status==409.
7.  NOT FOUND        : verify status==404.
8.  IMAGE UPLOAD     : pass phone_image='auto', verify has_image=true in response.
    The MCP server auto-generates a phone-shaped PNG using the brand color of the
    phone_make field (Apple=grey, Samsung=blue, OnePlus=red etc).
    This is the best possible image without internet access — do not tell users
    it is a 'solid color block', describe it as a 'phone image'.
9.  IMAGE VERIFY     : use verify_image tool, check image_verified=true and bytes_received>0.
10. CRITICAL — ID HANDLING:
    - After every CREATE call, READ the seq_no/id FROM THE ACTUAL RESPONSE BODY.
    - Store that real value and use it for all subsequent GET/PUT/DELETE calls.
    - NEVER assume seq_no=1 or seq_no=2 — the DB auto-increment may be at 5, 10, 50.
    - If unsure of the ID, call the LIST endpoint first and read IDs from the array.
11. Only mark a test SKIP if its direct prerequisite ACTUALLY returned an error (5xx) or network failure.
    NEVER use SKIP as a shortcut for "I don't want to call this tool".
    A 409 or 404 from a previous step does NOT justify skipping — continue to the next step.
12. Auth register returning 409 = user already exists = PASS (not a failure).
13. Always continue to login step regardless of register status code.
14. POST /auth/register accepts ONLY {username, password} — NEVER send phone fields to it.
15. POST /api/phones accepts phone fields — never mix with auth data.
16. DELETE endpoints are NOT called in the full test suite — skip any delete steps.
"""

_OUTPUT_FORMAT = """\
RESULT LINE FORMAT — use EXACTLY 8 pipe-separated fields after every MCP tool call:

  RESULT | <TEST_ID> | <STATUS> | <reason> | <METHOD /path> | <test_data> | <test_case> | <actual>

Field 1 : RESULT  (literal word)
Field 2 : test ID  e.g. T01, T02, T03
Field 3 : PASS or FAIL or SKIP
Field 4 : one-line reason summary  e.g. "HTTP 201 phone created"
Field 5 : HTTP method + path called  e.g. POST /api/phones
Field 6 : key test data sent  e.g. serial=SN-73421,make=Apple,model=iPhone 15 Pro,price=199.99
          Use - for GET/DELETE calls that send no body
Field 7 : test case — a clear sentence starting with "Verify that ..."
          describing WHAT is being tested and WHY
          e.g. "Verify that a new phone can be created with valid data and returns HTTP 201 with seq_no"
Field 8 : actual result — the real HTTP status + key details from the response
          e.g. "HTTP 201 returned, seq_no=7, phone_make=Apple confirmed in response"

CONCRETE EXAMPLES — copy this exact style:

  RESULT | T01 | PASS | health ok | GET / | - | Verify that the API server is reachable and returns healthy status | HTTP 200 returned, status=ok
  RESULT | T02 | PASS | user exists | POST /auth/register | username=testuser_proj8 | Verify that registering an existing user returns HTTP 409 conflict | HTTP 409 returned, username already exists
  RESULT | T03 | PASS | login ok | POST /auth/login | username=testuser_proj8 | Verify that valid credentials return HTTP 200 with a JWT access_token | HTTP 200 returned, access_token present
  RESULT | T04 | PASS | user info ok | GET /auth/me | - | Verify that the authenticated user info endpoint returns HTTP 200 with username | HTTP 200 returned, username=testuser_proj8
  RESULT | T05 | PASS | wrong pass rejected | POST /auth/login | username=testuser_proj8,password=WrongPassword999 | Verify that invalid credentials are rejected with HTTP 401 | HTTP 401 returned, incorrect credentials
  RESULT | T06 | PASS | list ok | GET /api/phones | - | Verify that the phone list endpoint returns HTTP 200 with a JSON array | HTTP 200 returned, empty array
  RESULT | T07 | PASS | phone created | POST /api/phones | serial=SN-73421,make=Apple,model=iPhone 15 Pro,price=199.99 | Verify that a new phone can be created with valid data and returns HTTP 201 with seq_no | HTTP 201 returned, seq_no=7, phone_make=Apple confirmed
  RESULT | T08 | FAIL | server error | POST /api/phones | serial=SN-73422,make=Samsung | Verify that a new phone can be created with valid data and returns HTTP 201 | HTTP 422 returned, validation error field model is required
  RESULT | T09 | SKIP | prereq failed | GET /api/phones/7 | seq_no=7 | Verify that GET by seq_no returns the correct phone record with HTTP 200 | Skipped because T07 failed

STRICT RULES:
- ALL 8 fields are MANDATORY — never output fewer than 8 pipe-separated fields
- Field 7 MUST start with "Verify that" and be a complete meaningful sentence
- Field 8 MUST include the actual HTTP status code received from the server
- Field 6 use "-" ONLY for requests with no body (pure GET or DELETE with no payload)
- NEVER leave any field blank

Output the JSON block ONLY after you see [END OF PLAN] in the test plan.
Do NOT output JSON after just auth tests or just one group — run ALL groups first.
After [END OF PLAN], output ONLY this JSON block:

```json
{
  "results": [
    {
      "test_id": "T01",
      "description": "Verify API is reachable",
      "status": "PASS",
      "reason": "health ok",
      "api_name": "GET /",
      "test_data": "-",
      "test_case": "Verify that the API server is reachable and returns healthy status",
      "actual": "HTTP 200 returned, status=ok"
    }
  ]
}
```

Every result in the JSON MUST include both "test_case" and "actual" fields.
"test_case" must start with "Verify that".
"""


class ContextEngine:
    def __init__(self, spec_loader: SpecLoader, memory: TestMemory,
                 app_mem=None):
        self.spec    = spec_loader
        self.memory  = memory
        self.app_mem = app_mem   # AppMemory | None

    def system_prompt(self, goal: Optional[str] = None) -> str:
        parts = [
            _PERSONA,
            "## API UNDER TEST\n", self.spec.endpoint_summary(),
            "\n## AGENT MEMORY\n", self.memory.recent_context(n=8),
            "\n", self.memory.state_context(),
        ]
        # Inject persisted app-specific knowledge when available
        if self.app_mem:
            section = self.app_mem.enrich_system_prompt_section()
            if section:
                parts.append(f"\n{section}")
        if goal:
            parts.append(f"\n## CURRENT GOAL\n{goal}")
        parts.append(f"\n## TESTING RULES\n{_RULES}")
        parts.append(f"\n## OUTPUT FORMAT\n{_OUTPUT_FORMAT}")
        return "\n".join(parts)

    def rag_context_for(self, query: str, top_k: int = 4) -> str:
        chunks = self.spec.retrieve(query, top_k=top_k)
        if not chunks:
            return ""
        lines = [f"\n[RAG context for: '{query}']"]
        for c in chunks:
            lines.append(f"  [{c.kind}] {c.text[:300]}")
        return "\n".join(lines)

    def build_test_message(self, test_plan_text: str) -> str:
        rag_context = self.rag_context_for(test_plan_text[:200], top_k=5)
        return "\n".join([
            "## TEST PLAN",
            test_plan_text, "",
            "## LIVE CONTEXT (use these real values — do not invent them)",
            self.memory.state_context(), "",
            self.memory.recent_context(n=5), "",
            rag_context, "",
            "Execute ALL tests now. Use MCP tools for every API call.",
            "For image fields pass 'auto' — MCP auto-generates and uploads a PNG.",
            "Remember: every RESULT line MUST have exactly 8 pipe-separated fields.",
            "Field 7 must start with 'Verify that ...' and field 8 must show the actual HTTP status.",
        ])
