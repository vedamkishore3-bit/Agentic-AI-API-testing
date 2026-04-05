"""
reasoning_agent.py  —  Fully Reasoning Agentic API Tester
──────────────────────────────────────────────────────────
The LLM acts as BOTH the test manager AND the senior tester.

  Phase 1 — THINK   : LLM reads the OpenAPI spec and reasons about
                       what tests to write, what edge cases matter,
                       what order to run them in, and how to chain
                       calls together. No Python script decides this.

  Phase 2 — EXECUTE : LLM executes the plan it just created, calling
                       MCP tools for every API call, adapting in real
                       time to what it receives back.

  Phase 3 — REPORT  : Same HTML/JSON report as the original Orbyt.

Usage:
    python reasoning_agent.py
    python reasoning_agent.py --config applications/TelcoDevicesApp/config.json
    python reasoning_agent.py --instructions "Only Apple phones, price 500-800"
"""

import argparse, asyncio, io, json, math, os, re, sys, time, random, string
from datetime import datetime
from colorama import init as _colorama_init, Fore, Style
_colorama_init(autoreset=True)

import os
os.environ.setdefault("PYTHONUTF8", "1")
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
elif sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

import httpx
from openai import OpenAI
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import logging
logging.basicConfig(filename="app.log", level=logging.INFO)

sys.path.insert(0, os.path.dirname(__file__))
from config_loader   import load as load_config, print_summary
from rag.spec_loader import SpecLoader
from rag.test_memory import TestMemory, TestResult
import reports.writer as ReportWriter

MCP_SERVER = os.path.join(os.path.dirname(__file__), "mcp_server", "server.py")


# ── Rate-limit helpers (same as original) ─────────────────────────────────────

def _detect_provider(base_url: str) -> str:
    u = base_url.lower()
    if "googleapis"        in u or "generativelanguage" in u: return "google_gemini"
    if "openai.com"        in u:                               return "openai"
    if "deepseek"          in u:                               return "deepseek"
    if "openrouter"        in u:                               return "openrouter"
    if "groq"              in u:                               return "groq"
    if "mistral"           in u:                               return "mistral"
    if "anthropic"         in u:                               return "anthropic"
    if "azure"             in u:                               return "azure_openai"
    if "together"          in u:                               return "together_ai"
    if "cohere"            in u:                               return "cohere"
    if "fireworks"         in u:                               return "fireworks"
    if "perplexity"        in u:                               return "perplexity"
    if "localhost"         in u or "127.0.0.1" in u:          return "local"
    return "unknown"

_PROVIDER_META = {
    "google_gemini": ("Google Gemini",   "https://ai.dev/rate-limit",
                      "Try gemini-2.0-flash (15 req/min free) instead of 2.5-flash (5/min)"),
    "openai":        ("OpenAI",          "https://platform.openai.com/account/limits",
                      "Try gpt-4o-mini for a higher-quota, lower-cost option"),
    "deepseek":      ("DeepSeek",        "https://platform.deepseek.com/usage",
                      "Try deepseek-chat — DeepSeek-V3 is cheaper and has higher limits"),
    "openrouter":    ("OpenRouter",      "https://openrouter.ai/docs/limits",
                      "Check your OpenRouter credit balance or switch to a free model"),
    "groq":          ("Groq",            "https://console.groq.com/docs/rate-limits",
                      "Try llama3-8b-8192 which has a higher free-tier limit"),
    "mistral":       ("Mistral",         "https://docs.mistral.ai/api/#tag/rate-limits",
                      "Try mistral-small-latest for a higher quota"),
    "anthropic":     ("Anthropic",       "https://docs.anthropic.com/en/api/rate-limits",
                      "Try claude-haiku-3 for a higher-throughput option"),
    "azure_openai":  ("Azure OpenAI",    "https://learn.microsoft.com/azure/ai-services/openai/quotas-limits",
                      "Increase quota in Azure portal or switch deployment region"),
    "together_ai":   ("Together AI",     "https://docs.together.ai/docs/rate-limits",
                      "Try a smaller model or upgrade your Together AI plan"),
    "cohere":        ("Cohere",          "https://docs.cohere.com/docs/rate-limits",
                      "Try command-r for a higher-throughput option"),
    "fireworks":     ("Fireworks AI",    "https://readme.fireworks.ai/docs/rate-limits",
                      "Try a smaller model or upgrade your Fireworks plan"),
    "perplexity":    ("Perplexity",      "https://docs.perplexity.ai/docs/rate-limits",
                      "Try sonar-small-online for a higher quota"),
    "local":         ("Local / Ollama",  "",
                      "Check server logs or reduce concurrency"),
    "unknown":       ("AI Provider",     "",
                      "Check your provider dashboard for quota details"),
}

def _parse_retry_delay(exc_str: str):
    patterns = [
        r'retry(?:\s+after)?\s+in\s+([\d.]+)\s*s',
        r'retry\s+after\s+([\d.]+)\s*s',
        r'retry.after[:\s]+([\d.]+)',
        r'try again in ([\d.]+)\s*s',
        r'after\s+([\d.]+)\s*second',
    ]
    for pat in patterns:
        m = re.search(pat, exc_str, re.IGNORECASE)
        if m:
            return math.ceil(float(m.group(1))) + 2
    return None

def print_quota_exhausted(model: str, retries: int, base_url: str = "") -> None:
    provider_key = _detect_provider(base_url)
    friendly, docs_url, model_tip = _PROVIDER_META[provider_key]
    border = Fore.RED + Style.BRIGHT + "█" * 64
    blank  = Fore.RED + Style.BRIGHT + "█" + " " * 62 + "█"
    def row(text):
        text = text[:60] if len(text) > 60 else text
        pad  = 62 - len(text)
        return (Fore.RED + Style.BRIGHT + "█" +
                Fore.WHITE + Style.BRIGHT + f" {text}" + " " * (pad - 1) +
                Fore.RED + Style.BRIGHT + "█")
    print("\n" + border)
    print(blank)
    print(row(f"API QUOTA EXHAUSTED  [{friendly}]"))
    print(blank)
    print(row(f"   Model   : {model}"))
    print(row(f"   Retries : {retries} attempts — all hit rate limits"))
    print(blank)
    print(row("   Options:"))
    print(row("   1. Wait ~1 min and re-run"))
    print(row(f"   2. {model_tip[:58]}"))
    print(row("   3. Upgrade to a paid plan"))
    if docs_url:
        print(row(f"      -> {docs_url}"))
    print(blank)
    print(border + Style.RESET_ALL + "\n")


# ── AI call with retry ─────────────────────────────────────────────────────────

def ai_call(ai, cfg, messages, tools=None):
    """Call the LLM with exponential backoff on rate limits.
    Automatically resolves the correct token parameter for any model:
      max_completion_tokens (newer OpenAI) → max_tokens (most others) → none
    """
    _max_retries  = 6
    _default_wait = 15

    # Resolve token param once and cache on cfg.ai for the lifetime of the run
    if not hasattr(cfg.ai, "_resolved_token_param"):
        _explicit = getattr(cfg.ai, "token_param", "auto")
        if _explicit == "auto":
            cfg.ai._resolved_token_param = (
                "max_completion_tokens"
                if any(s in cfg.ai.model.lower()
                       for s in ("o1", "o3", "o4", "gpt-4o", "gpt-4.1"))
                else "max_tokens"
            )
        else:
            cfg.ai._resolved_token_param = _explicit

    _TOKEN_FALLBACK = ["max_completion_tokens", "max_tokens", "none"]

    for _attempt in range(_max_retries):
        try:
            _tp    = cfg.ai._resolved_token_param
            _extra = {} if _tp == "none" else {_tp: cfg.ai.max_tokens}
            kwargs = dict(model=cfg.ai.model, messages=messages, **_extra)
            if tools:
                kwargs["tools"] = tools
            return ai.chat.completions.create(**kwargs)
        except Exception as _exc:
            _exc_str = str(_exc)

            # Unsupported token parameter → fall back through chain
            _is_bad_param = (
                "unsupported_parameter" in _exc_str.lower()
                or ("400" in _exc_str and "max_tokens" in _exc_str.lower())
                or ("400" in _exc_str and "max_completion_tokens" in _exc_str.lower())
            )
            if _is_bad_param:
                _current = cfg.ai._resolved_token_param
                _idx     = _TOKEN_FALLBACK.index(_current) if _current in _TOKEN_FALLBACK else -1
                if _idx < len(_TOKEN_FALLBACK) - 1:
                    _next = _TOKEN_FALLBACK[_idx + 1]
                    print(f"\n  ⚠️  Model '{cfg.ai.model}' rejected '{_current}' "
                          f"— switching to '{_next}' for all subsequent calls.",
                          flush=True)
                    cfg.ai._resolved_token_param = _next
                    continue
                else:
                    raise

            # 403 content policy block — print clear message, do NOT retry
            _is_blocked = ("403" in _exc_str or
                           "permission" in _exc_str.lower() or
                           "content blocked" in _exc_str.lower() or
                           "denied" in _exc_str.lower())
            if _is_blocked:
                print(
                    f"\n  🚫  Content policy block (403) from {cfg.ai.base_url}:\n"
                    f"      {_exc_str[:200]}\n"
                    f"      Tip: the prompt contains a word blocked by the provider filter.\n"
                    f"      Orbyt will skip this step and continue.",
                    flush=True
                )
                raise  # let caller decide — Phase 2 loop will catch and skip

            _is_rl = ("429" in _exc_str or "rate" in _exc_str.lower()
                      or "quota" in _exc_str.lower()
                      or "resource_exhausted" in _exc_str.lower())
            if _is_rl and _attempt < _max_retries - 1:
                _wait = (_parse_retry_delay(_exc_str) or
                         min(_default_wait * (2 ** _attempt), 120))
                print(f"\n  ⏳  Rate limit — waiting {_wait}s "
                      f"({_attempt+1}/{_max_retries-1})...", flush=True)
                time.sleep(_wait)
            elif _is_rl:
                print_quota_exhausted(cfg.ai.model, _max_retries, cfg.ai.base_url)
                raise
            else:
                raise


# ── Result line parser (same as original) ─────────────────────────────────────

def _parse_result_lines(text: str, memory: TestMemory) -> list[TestResult]:
    """Parse RESULT | lines from LLM output.
    Does NOT call memory.record() — that happens once in reconcile to avoid duplicates.
    Only prints live progress for lines newly seen in this chunk.
    """
    results = []
    for line in text.splitlines():
        line = line.strip()
        # Match "RESULT |" and "RESULT|" variants
        _lu = line.upper()
        if not (_lu.startswith("RESULT |") or _lu.startswith("RESULT|")):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 4:
            continue
        tid    = parts[1].strip() if len(parts) > 1 else "?"
        status = parts[2].strip().upper() if len(parts) > 2 else "FAIL"
        if status not in ("PASS", "FAIL", "SKIP"):
            continue
        reason    = parts[3].strip() if len(parts) > 3 else ""
        api_name  = parts[4].strip() if len(parts) > 4 else ""
        test_data = parts[5].strip() if len(parts) > 5 else ""
        test_case = parts[6].strip() if len(parts) > 6 else ""
        actual    = parts[7].strip() if len(parts) > 7 else ""
        result = TestResult(
            test_id=tid, description=test_case or reason,
            status=status, reason=reason,
            request={}, response={},
            api_name=api_name, test_data=test_data,
            test_case=test_case, actual=actual,
        )
        # Live progress print only — memory population done in reconcile
        icon = "✅" if status == "PASS" else ("⚠️" if status == "SKIP" else "❌")
        print(f"{icon} [{tid}] {test_case or reason}: {status} — {reason}")
        results.append(result)
    return results

def _parse_json_summary(text: str):
    # Try fenced and unfenced JSON blocks; accept "results" OR "test_results" key
    patterns = [
        r'```json\s*(\{.*?\[.*?\].*?\})\s*```',
        r'(\{\s*"(?:results|test_results)"\s*:\s*\[.*?\].*?\})',
    ]
    raw = None
    for pat in patterns:
        m = re.search(pat, text, re.DOTALL)
        if m:
            try:
                raw = json.loads(m.group(1))
                break
            except Exception:
                continue
    if not raw:
        return None
    items = raw.get("results") or raw.get("test_results") or []
    # Normalise field aliases emitted by different LLM styles
    normalised = []
    for r in items:
        normalised.append({
            "test_id":     r.get("test_id", "?"),
            "description": r.get("description", r.get("expectation", "")),
            "status":      r.get("status", "FAIL"),
            "reason":      r.get("reason", r.get("description", "")),
            "api_name":    r.get("api_name",  r.get("endpoint", "")),
            "test_data":   r.get("test_data", r.get("parameters", "")),
            "test_case":   r.get("test_case", r.get("expectation", "")),
            "actual":      r.get("actual",    r.get("result", "")),
        })
    return normalised if normalised else None

def _auto_extract_state(tool_name: str, result_text: str,
                        memory: TestMemory) -> str:
    try:
        body = json.loads(result_text)
    except Exception:
        body = {}
    inner = body.get("body", body) if isinstance(body, dict) else {}
    if not isinstance(inner, dict):
        inner = {}
    notes = []

    # Extract access_token from login responses and store for MCP re-injection
    token = inner.get("access_token")
    if token and "login" in tool_name.lower():
        memory.set("access_token", token)
        notes.append(f"[Auth] Token captured from {tool_name} — MCP server will use it automatically")

    for key in ("seq_no", "id", "uuid", "order_id", "customer_id",
                "product_id", "pricing_id"):
        val = inner.get(key)
        if val is not None:
            memory.set(key, val)
            notes.append(f"[State] Extracted {key}={val} from {tool_name}")
    return ("\n" + "\n".join(notes)) if notes else ""


# ── MCP tools → OpenAI tool format ────────────────────────────────────────────

def mcp_to_openai_tools(mcp_tools) -> list[dict]:
    result = []
    for t in mcp_tools:
        schema = {}
        if hasattr(t, "inputSchema") and t.inputSchema:
            s = t.inputSchema
            schema = {
                "type":       s.get("type", "object"),
                "properties": s.get("properties", {}),
                "required":   s.get("required", []),
            }
        result.append({
            "type": "function",
            "function": {
                "name":        t.name,
                "description": t.description or "",
                "parameters":  schema,
            }
        })
    return result


# ══════════════════════════════════════════════════════════════════════════════
#  PHASE 1 — THINK
#  The LLM reads the spec and writes the full test plan from scratch.
#  No Python script decides what to test. The LLM reasons about it entirely.
# ══════════════════════════════════════════════════════════════════════════════

def build_thinking_prompt(spec_summary: str, tool_names: list[str],
                          auth_note: str,
                          agent_instructions: str = None,
                          single_test: str = None) -> str:
    instructions_block = ""
    if agent_instructions:
        instructions_block = f"""
## MANDATORY USER INSTRUCTIONS
The user has provided these specific instructions. They override all default decisions:
{agent_instructions}

Apply these instructions to every relevant test case you design.
"""

    scope_block = ""
    if single_test:
        scope_block = f"""
## SCOPE — SINGLE ENDPOINT MODE
You are testing ONLY this endpoint: {single_test}
Do not design test cases for any other endpoint.
Focus all your test cases on this one endpoint — cover positive, negative, and edge cases for it.
"""

    return f"""You are a senior QA test manager with deep expertise in REST API testing.

Your job right now is to READ the API specification below and REASON about what needs to be tested.
You are NOT executing tests yet. You are THINKING and DESIGNING the test plan.

## API SPECIFICATION
{spec_summary}

## AVAILABLE TOOLS
These are the exact tool names you will use to call the API later:
{chr(10).join(f"  - {t}" for t in tool_names)}

{auth_note}
{scope_block}
{instructions_block}

## YOUR TASK — THINK LIKE A TEST MANAGER

Look at every endpoint carefully and reason about:

1. WHAT needs to be tested for each endpoint
   - Happy path (valid data, expect success)
   - Negative cases (missing fields, wrong types, invalid values)
   - Edge cases (zero, negative numbers, very large values, empty strings)
   - Boundary values (what is the minimum and maximum valid value?)
   - Business logic (what does this field MEAN? a price cannot be negative, a serial number must be unique)

2. HOW calls must be chained
   - To test GET by ID you first need a real ID from a CREATE call
   - To test UPDATE you need an existing record
   - To test DELETE you need something that exists
   - Never hardcode IDs — always use real values from real responses

3. WHAT ORDER to run tests
   - CREATE before GET, UPDATE, DELETE
   - Auth before any protected endpoint
   - List before trying to fetch a specific item

4. WHAT EDGE CASES a human tester would think of
   - Duplicate creation (same unique field twice)
   - Non-existent resource (made-up ID)
   - Invalid field types (text where number expected)
   - Missing required fields
   - Boundary values specific to this domain
   - Malformed input strings (special characters, very long strings, symbols)
   - Invalid characters in text fields (angle brackets, quotes, semicolons)

Now write the complete test plan. Format each test case EXACTLY like this:

[T01] TYPE — what this test does
  tool   : exact_tool_name
  body   : {{"field": "value"}} or - for no body
  param  : field=value or - for no params
  expect : what HTTP status and what should be in the response

CRITICAL FORMATTING RULES:
- Test IDs MUST follow the exact pattern [T01], [T02], [T03] ... [T99] — sequential numbers only
- Do NOT use [P01], [N01], [E01] or any other prefix — ONLY [T<number>]
- Every test case must have a unique sequential number

Types: POSITIVE | NEGATIVE | EDGE | PREREQUISITE

After all test cases write exactly:
[END OF THINKING]

Be thorough. A good test manager thinks of cases the developer did not.
Write at least 3 test cases per endpoint, more for complex ones.
"""


# ══════════════════════════════════════════════════════════════════════════════
#  PHASE 2 — EXECUTE
#  The LLM executes the plan it just created.
#  Same loop structure as original Orbyt but driven by the LLM's own plan.
# ══════════════════════════════════════════════════════════════════════════════

def build_execution_prompt(spec_summary: str, test_plan: str,
                           memory: TestMemory, auth_note: str,
                           agent_instructions: str = None,
                           single_test: str = None,
                           tc_count: int = 0) -> tuple[str, str]:
    """Returns (system_prompt, user_message)."""

    instructions_block = ""
    if agent_instructions:
        instructions_block = f"""
## MANDATORY USER INSTRUCTIONS (apply to every call)
{agent_instructions}
These override all default test data.
"""

    scope_block = ""
    if single_test:
        scope_block = f"""
## SCOPE — SINGLE ENDPOINT MODE
You are executing tests ONLY for: {single_test}
Do not call any other endpoints unless they are PREREQUISITE steps needed to obtain an ID.
"""

    system = f"""You are a senior QA engineer executing a REST API test suite.

You designed this test plan yourself. Now execute every single step.

## API UNDER TEST
{spec_summary}

## YOUR ROLE
- You are both the test designer and the executor
- You know WHY each test case exists because you wrote it
- Execute faithfully — do not skip, do not shortcut
- Read every real API response carefully before writing the result
- Use only IDs from real responses — never hardcode numbers
{auth_note}
{scope_block}
{instructions_block}

## TESTING RULES
1. CREATE  → expect 201, verify all fields in response
2. LIST    → expect 200, verify JSON array
3. GET     → expect 200, verify correct record returned
4. UPDATE  → expect 200, verify updated fields reflected
5. DELETE  → expect 200 or 204
6. DUPLICATE → expect 409
7. NOT FOUND → expect 404
8. MISSING REQUIRED FIELD → expect 422
9. After every CREATE — read the ID/seq_no from the response and use it in all subsequent calls
10. For image fields pass the value 'auto'

## RESILIENCE RULES — NEVER STOP EARLY
- A FAILED test case is NOT a reason to stop — record FAIL and immediately continue to the next test
- If a PREREQUISITE step fails (e.g. user already exists, resource already created), adapt and recover:
  * If register returns 409 (already exists) — this is acceptable, login with those credentials and continue
  * If a CREATE returns 409 — the resource already exists, use GET/LIST to find its ID and continue
  * Never give up on a prerequisite — find another way to get the required data
- Use a randomised unique suffix in usernames/data to avoid conflicts across runs (e.g. testuser_<random4chars>)
- Execute ALL test cases regardless of earlier failures
- Only write [END OF PLAN] and the JSON summary AFTER every single test case has been attempted

## CRITICAL — NEVER CASCADE SKIP
- NEVER mark multiple tests as SKIP because an earlier prerequisite failed
- If register (T01) or login (T02) fails, that is ONE failed test — all other tests still run
- The MCP server is already authenticated — non-auth endpoints work regardless of your login test results
- The ONLY valid reason to SKIP a test is if it is logically impossible without data from a prior step
  (e.g. GET /phones/ID requires an ID — if no phone was ever created, SKIP is acceptable)
- Skipping an entire test plan because login failed is WRONG — proceed with all remaining tests

## AUTHENTICATION RULES
- The MCP server handles the Bearer token automatically for every API call — you never pass headers
- If an endpoint returns 401, do NOT retry it more than once — record FAIL and move on immediately
- Do NOT loop on login attempts — if login succeeds once, all subsequent calls are authenticated
- Do NOT call post_auth_login repeatedly — one successful login is enough for the entire test run
- After a successful login the token is active — proceed with the remaining test cases without hesitation

## OUTPUT FORMAT — use EXACTLY 8 pipe-separated fields after every tool call:
RESULT | T<NN> | PASS/FAIL/SKIP | reason | METHOD /path | test_data | test_case | actual

Field 1 : RESULT (literal)
Field 2 : test ID  e.g. T01
Field 3 : PASS or FAIL or SKIP
Field 4 : one-line reason
Field 5 : HTTP method + path  e.g. POST /api/phones
Field 6 : key data sent  e.g. make=Apple,price=299  or  - for no body
Field 7 : test case starting with "Verify that..."
Field 8 : actual result with real HTTP status

Example:
RESULT | T01 | PASS | phone created | POST /api/phones | make=Apple,price=299 | Verify that a new phone can be created with valid data | HTTP 201 returned, seq_no=42, make=Apple confirmed

## MANDATORY RESULT LINE RULE
- You MUST write a RESULT line for EVERY test case — no exceptions
- Write the RESULT line IMMEDIATELY after receiving the tool response, BEFORE calling any other tool
- If you skip a test case for any reason, still write: RESULT | T<NN> | SKIP | reason | - | - | test_case | -
- Never call two tools in a row without a RESULT line between them

## CRITICAL — DO NOT STOP EARLY
- You have {tc_count} test cases to execute
- Do NOT write the JSON summary or [END OF PLAN] until ALL {tc_count} test cases have a RESULT line
- Writing [END OF PLAN] after 1 or 2 tests is WRONG — you must execute every single test
- After each RESULT line, immediately call the MCP tool for the NEXT test case
- Keep calling tools until every test from T01 to T{tc_count:02d} has been executed

After ALL {tc_count} tests output the JSON summary:
```json
{{"results":[{{"test_id":"T01","description":"...","status":"PASS","reason":"...","api_name":"POST /api/phones","test_data":"make=Apple","test_case":"Verify that...","actual":"HTTP 201..."}}]}}
```
Then write [END OF PLAN].
"""

    user = f"""## YOUR TEST PLAN
{test_plan}

## LIVE STATE
{memory.state_context()}

{memory.recent_context(n=5)}

You have {tc_count} test cases. Execute ALL of them now — do not stop early.
Use MCP tools for every API call. Read each real response before writing the RESULT line.
Remember: every RESULT needs exactly 8 pipe-separated fields.
"""
    return system, user


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN RUN
# ══════════════════════════════════════════════════════════════════════════════

async def run(config_path=None, agent_instructions=None, single_test=None):
    import sys as _sys
    python = _sys.executable

    cfg    = load_config(config_path) if config_path else load_config()
    target = cfg.target.base_url
    ai     = OpenAI(api_key=cfg.ai.api_key, base_url=cfg.ai.base_url,
                    http_client=httpx.Client(verify=cfg.ai.verify_ssl))

    print("\n" + "=" * 64)
    print(f"  Orbyt Reasoning Agent  v5.0")
    print(f"  App     : {cfg.target.application_name}")
    print(f"  AI      : {cfg.ai.base_url}")
    print(f"  Model   : {cfg.ai.model}")
    print(f"  Target  : {target}")
    mode_label = (f"SINGLE ENDPOINT → {single_test}" if single_test
                  else "FULLY REASONING — LLM designs and executes")
    print(f"  Mode    : {mode_label}")
    print(f"  Started : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 64 + "\n")

    # ── Load spec ──────────────────────────────────────────────────────────────
    print("[1/3] Loading API spec...")
    loader = SpecLoader(target)
    loader.load(cfg.target.spec_path)
    spec_summary = loader.endpoint_summary()
    n_chunks = len(loader.store.chunks)
    print(f"      Indexed {n_chunks} chunks.")

    # ── Memory ────────────────────────────────────────────────────────────────
    memory = TestMemory()

    # ── Auth ──────────────────────────────────────────────────────────────────
    bearer_token = None
    if cfg.auth.type == "oauth2_password":
        print(f"[Auth] Acquiring token for {cfg.auth.username}...")
        try:
            client  = httpx.Client(base_url=target, timeout=10, verify=False)
            reg_url = cfg.auth.register_url or "/auth/register"
            log_url = cfg.auth.login_url    or "/auth/login"
            creds   = {"username": cfg.auth.username, "password": cfg.auth.password}

            # Step 1 — Register (ignore 409 = already exists, ignore any error)
            for _send in (
                lambda: client.post(reg_url, json=creds),
                lambda: client.post(reg_url, data=creds),   # form fallback
            ):
                try:
                    _reg = _send()
                    if _reg.status_code in (200, 201, 409):
                        break   # success or already exists — stop trying formats
                except Exception:
                    pass

            # Step 2 — Login: try JSON first, then form-urlencoded, then OAuth2 password flow
            _login_attempts = [
                lambda: client.post(log_url, json=creds),
                lambda: client.post(log_url, data=creds),
                lambda: client.post(log_url, data={**creds, "grant_type": "password"}),
            ]
            for _attempt in _login_attempts:
                try:
                    r = _attempt()
                    if r.status_code == 200:
                        _body = r.json()
                        bearer_token = (_body.get("access_token")
                                        or _body.get("token")
                                        or _body.get("jwt"))
                        if bearer_token:
                            print(f"      Token acquired ({cfg.auth.username}).")
                            break
                    print(f"      Login attempt returned {r.status_code} — trying next format...")
                except Exception as _e:
                    print(f"      Login attempt error: {_e}")
            if not bearer_token:
                print(f"      Could not acquire token — authenticated endpoints will be tested via LLM login.")
        except Exception as e:
            print(f"      Auth failed: {e}")

    auth_note = (
        f"\nAuthentication: A Bearer token for user '{cfg.auth.username}' was already acquired at "
        f"startup and is active in the MCP server for ALL API calls. "
        f"You do NOT need to register or login — every call is already authenticated. "
        f"If your test plan includes register/login steps, consider them as OPTIONAL tests of the auth "
        f"endpoints themselves, NOT as prerequisites for other tests. "
        f"Even if register returns 409 or login returns 401 for your test credentials, "
        f"ALL other endpoints (phones, products, etc.) are fully authenticated and will work. "
        f"NEVER skip non-auth tests because a register/login test failed."
        if bearer_token else
        "\nAuthentication: This API requires login. Call post_auth_login first to get a token, "
        "then proceed. Once logged in the token is handled automatically by the MCP server."
    )

    # ── MCP setup ─────────────────────────────────────────────────────────────
    env = {**os.environ,
           "BASE_URL":  target,
           "SPEC_PATH": cfg.target.spec_path}
    if bearer_token:
        env["BEARER_TOKEN"] = bearer_token

    server_params = StdioServerParameters(
        command=python,
        args=[MCP_SERVER],
        env=env,
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as mcp_session:
            await mcp_session.initialize()
            mcp_tools    = (await mcp_session.list_tools()).tools
            openai_tools = mcp_to_openai_tools(mcp_tools)
            tool_names   = [t.name for t in mcp_tools]

            print(f"[MCP] Loaded {len(tool_names)} tools: {tool_names}")

            # ══════════════════════════════════════════════════════════════════
            #  PHASE 1 — THINK
            #  LLM reads the spec and writes the test plan from scratch
            # ══════════════════════════════════════════════════════════════════
            print(f"\n{'─'*64}")
            print(f"  PHASE 1 — THINKING  (LLM designs the test plan)")
            print(f"{'─'*64}")

            thinking_prompt = build_thinking_prompt(
                spec_summary       = spec_summary,
                tool_names         = tool_names,
                auth_note          = auth_note,
                agent_instructions = agent_instructions,
                single_test        = single_test,
            )

            think_messages = [
                {"role": "system", "content":
                    "You are a senior QA test manager. "
                    "Think carefully and write a thorough test plan. "
                    "Reason about edge cases, business logic, and call chaining. "
                    "Do not execute anything yet — only design."},
                {"role": "user", "content": thinking_prompt},
            ]

            print("  Asking the LLM to reason about what needs testing...")
            think_resp = ai_call(ai, cfg, think_messages, tools=None)
            test_plan  = think_resp.choices[0].message.content or ""

            print("\n  ── Test plan designed by LLM ──")
            print(test_plan)
            print(f"{'─'*64}\n")

            # Count how many test cases the LLM designed
            # Match [T01] style (enforced) and also [P01]/[N01]/[E01] as fallback
            tc_count = len(re.findall(r'\[[TPNE]\d+\]', test_plan))
            print(f"  LLM designed {tc_count} test cases independently.")

            # ══════════════════════════════════════════════════════════════════
            #  PHASE 2 — EXECUTE
            #  LLM executes the plan it just created
            # ══════════════════════════════════════════════════════════════════
            print(f"\n{'─'*64}")
            print(f"  PHASE 2 — EXECUTING  (LLM runs its own plan)")
            print(f"{'─'*64}")

            system_prompt, user_message = build_execution_prompt(
                spec_summary       = spec_summary,
                test_plan          = test_plan,
                memory             = memory,
                auth_note          = auth_note,
                agent_instructions = agent_instructions,
                single_test        = single_test,
                tc_count           = tc_count,
            )

            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user",   "content": user_message},
            ]

            all_results : list[TestResult] = []
            full_text   = ""
            iteration   = 0
            max_iter    = cfg.ai.max_iter
            json_seen   = False
            stale_iters = 0
            last_count  = 0

            while iteration < max_iter:
                iteration += 1

                try:
                    response = ai_call(ai, cfg, messages, tools=openai_tools)
                except Exception as _loop_exc:
                    _loop_exc_str = str(_loop_exc)
                    _is_blocked = ("403" in _loop_exc_str or
                                   "content blocked" in _loop_exc_str.lower() or
                                   "permission" in _loop_exc_str.lower())
                    if _is_blocked:
                        # Strip the last user message that triggered the block
                        # and nudge the LLM to continue without the flagged content
                        messages.append({
                            "role": "user",
                            "content": (
                                "The previous message was blocked by the content filter. "
                                "Skip any test cases that involve special character payloads "
                                "or security probing strings. Continue executing the remaining "
                                "test cases using normal valid and invalid data only."
                            )
                        })
                        stale_iters += 1
                        if stale_iters >= 5:
                            break
                        continue
                    raise  # non-403 errors still bubble up
                msg        = response.choices[0].message
                tool_calls = msg.tool_calls or []

                messages.append({
                    "role":    "assistant",
                    "content": msg.content or "",
                    "tool_calls": [
                        {"id": tc.id, "type": "function",
                         "function": {"name": tc.function.name,
                                      "arguments": tc.function.arguments}}
                        for tc in tool_calls
                    ] if tool_calls else []
                })

                if msg.content:
                    # Strip DeepSeek raw tool-call artifacts e.g. <｜tool▁call▁begin｜>
                    _clean_content = re.sub(r'<[|｜]tool[^<]*[|｜]>', '', msg.content).strip()
                    if _clean_content:
                        print(_clean_content, end="", flush=True)
                    full_text += _clean_content
                    new = _parse_result_lines(_clean_content, memory)
                    all_results.extend(new)

                # ── Completion detection ──────────────────────────────────
                # [END OF PLAN] and JSON summary are only valid stop signals
                # if we have executed >= 80% of the designed test cases.
                # If the LLM writes them early we strip them and nudge it to continue.
                _executed      = len(all_results)
                _threshold     = max(1, int(tc_count * 0.8))
                _enough        = _executed >= _threshold

                plan_ended = "[END OF PLAN]" in full_text
                if not json_seen and _parse_json_summary(full_text):
                    json_seen = True

                if len(all_results) == last_count and not tool_calls:
                    stale_iters += 1
                else:
                    stale_iters = 0
                    last_count  = len(all_results)

                # True done: enough results AND (plan marker OR json seen OR stale)
                done = _enough and (plan_ended or json_seen or stale_iters >= 5)
                # Hard stop: stale for too long even without enough results
                hard_stop = stale_iters >= 8

                if plan_ended and not _enough:
                    # LLM wrote [END OF PLAN] too early — strip it and push back
                    full_text = full_text.replace("[END OF PLAN]", "[PLAN CONTINUING]")
                    plan_ended = False
                    json_seen  = False   # reset — the JSON was also partial
                    _remaining = tc_count - _executed
                    messages.append({
                        "role": "user",
                        "content": (
                            f"You ended the plan too early. Only {_executed} of {tc_count} "
                            f"test cases have been executed. {_remaining} test cases still need "
                            f"to be run. Continue from where you left off — call the MCP tools "
                            f"for the remaining test cases and write a RESULT line for each one. "
                            f"Do not write [END OF PLAN] until all {tc_count} tests have a RESULT."
                        )
                    })
                    stale_iters = 0
                    continue

                if done or hard_stop:
                    break

                if response.choices[0].finish_reason == "stop" and not tool_calls:
                    _remaining = tc_count - _executed
                    messages.append({
                        "role": "user",
                        "content": (
                            f"Continue executing. {_executed} of {tc_count} test cases done, "
                            f"{_remaining} remaining. Call the next MCP tool now."
                        )
                    })
                    continue

                if not tool_calls:
                    _remaining = tc_count - _executed
                    messages.append({
                        "role": "user",
                        "content": (
                            f"Continue executing. You have completed {_executed} of "
                            f"{tc_count} test cases. {_remaining} remaining. "
                            f"Call the next MCP tool now, write the RESULT line, then immediately "
                            f"call the tool for the test after that. Do not stop until all "
                            f"{tc_count} test cases have a RESULT line."
                        )
                    })
                    continue

                # Execute tool calls
                for tc in tool_calls:
                    fn_name = tc.function.name
                    try:    fn_args = json.loads(tc.function.arguments)
                    except: fn_args = {}

                    print(f"\n  > {fn_name}({json.dumps(fn_args, separators=(',',':'))})")

                    mcp_result  = await mcp_session.call_tool(fn_name, fn_args)
                    result_text = "".join(
                        c.text for c in mcp_result.content if hasattr(c, "text")
                    )
                    print(f"  < {result_text[:160]}{'...' if len(result_text)>160 else ''}")

                    annotation      = _auto_extract_state(fn_name, result_text, memory)
                    enriched_result = result_text + annotation if annotation else result_text

                    # If login just succeeded and gave us a token, tell the LLM
                    # the MCP server now has the token — no need to retry auth endpoints
                    _new_token = memory.get("access_token")
                    if _new_token and "login" in fn_name.lower() and not bearer_token:
                        bearer_token = _new_token
                        enriched_result += (
                            "\n[System] Login successful. The MCP server now has your token. "
                            "All subsequent API calls are automatically authenticated. "
                            "Continue to the next test case immediately."
                        )

                    messages.append({
                        "role":         "tool",
                        "tool_call_id": tc.id,
                        "content":      enriched_result,
                    })

                # Refresh system prompt every 8 iterations
                if iteration % 8 == 0:
                    messages[0]["content"] = system_prompt.split("## YOUR ROLE")[0] + (
                        f"\n## CURRENT STATUS\n"
                        f"Continue executing. {len(all_results)} results so far.\n"
                        f"{memory.state_context()}\n"
                        f"Keep going until [END OF PLAN].\n"
                        f"{auth_note}"
                    )

            # ── Reconcile: inline RESULT lines are always ground truth ─────
            # The LLM may emit partial JSON mid-run (after first failure, etc.).
            # Inline RESULT | lines capture every executed test — use them as the
            # primary source. JSON enriches descriptions only where inline is thin.

            # ── Reconcile ─────────────────────────────────────────────────
            # PRIMARY SOURCE: all_results built live during the loop via
            # _parse_result_lines() — it captures every RESULT line as it
            # streams in, before any JSON blocks can corrupt parsing.
            # Strategy: deduplicate by test_id (last entry wins = successful
            # retry overrides earlier failure), then enrich from JSON if available.

            # Step 1: deduplicate all_results by test_id — last wins
            live: dict = {}
            for r in all_results:
                live[r.test_id] = r   # later entries overwrite earlier ones

            # Step 2: also parse full_text for any RESULT lines missed by the
            # streaming parser (e.g. lines emitted before first tool call)
            _text_no_json = re.sub(r"```json.*?```", "", full_text, flags=re.DOTALL)
            for line in _text_no_json.splitlines():
                line = line.strip()
                if not (line.upper().startswith("RESULT |") or line.upper().startswith("RESULT|")):
                    continue
                parts = [p.strip() for p in line.split("|")]
                if len(parts) < 4:
                    continue
                tid    = parts[1].strip()
                status = parts[2].strip().upper() if len(parts) > 2 else "FAIL"
                if not tid or status not in ("PASS", "FAIL", "SKIP"):
                    continue
                if tid not in live:
                    # Missed by streaming parser — add it
                    live[tid] = TestResult(
                        test_id     = tid,
                        description = parts[6].strip() if len(parts) > 6 else "",
                        status      = status,
                        reason      = parts[3].strip() if len(parts) > 3 else "",
                        request={}, response={},
                        api_name    = parts[4].strip() if len(parts) > 4 else "",
                        test_data   = parts[5].strip() if len(parts) > 5 else "",
                        test_case   = parts[6].strip() if len(parts) > 6 else "",
                        actual      = parts[7].strip() if len(parts) > 7 else "",
                    )
                else:
                    # Already have it — only override if this is a later PASS
                    # (retry succeeded after earlier FAIL)
                    if status == "PASS" and live[tid].status != "PASS":
                        live[tid] = TestResult(
                            test_id     = tid,
                            description = parts[6].strip() if len(parts) > 6 else live[tid].description,
                            status      = "PASS",
                            reason      = parts[3].strip() if len(parts) > 3 else live[tid].reason,
                            request={}, response={},
                            api_name    = parts[4].strip() if len(parts) > 4 else live[tid].api_name,
                            test_data   = parts[5].strip() if len(parts) > 5 else live[tid].test_data,
                            test_case   = parts[6].strip() if len(parts) > 6 else live[tid].test_case,
                            actual      = parts[7].strip() if len(parts) > 7 else live[tid].actual,
                        )

            # Step 3: merge with JSON summary
            # JSON enriches existing entries AND fills in any tests the LLM
            # executed but forgot to write a RESULT line for
            json_results = _parse_json_summary(full_text)
            if json_results:
                for r in json_results:
                    tid = r.get("test_id", "?")
                    if tid in live:
                        # Enrich only — never change the status from live data
                        tr = live[tid]
                        live[tid] = TestResult(
                            test_id     = tr.test_id,
                            description = tr.description or r.get("description", ""),
                            status      = tr.status,
                            reason      = tr.reason or r.get("reason", ""),
                            request={}, response={},
                            api_name    = tr.api_name  or r.get("api_name",  ""),
                            test_data   = tr.test_data or r.get("test_data", ""),
                            test_case   = tr.test_case or r.get("test_case", ""),
                            actual      = tr.actual    or r.get("actual",    ""),
                        )
                    else:
                        # Test exists in JSON but LLM forgot to write RESULT line
                        # Add it from JSON so the report is complete
                        live[tid] = TestResult(
                            test_id     = tid,
                            description = r.get("description", r.get("test_case", "")),
                            status      = r.get("status", "FAIL"),
                            reason      = r.get("reason", ""),
                            request={}, response={},
                            api_name    = r.get("api_name",  ""),
                            test_data   = r.get("test_data", ""),
                            test_case   = r.get("test_case", ""),
                            actual      = r.get("actual",    ""),
                        )

            final = live

            # Fill any planned test IDs that have no result with SKIP
            # This ensures planned == executed == reported always
            _planned_ids = re.findall(r'\[([TPNE]\d+)\]', test_plan)
            for _pid in _planned_ids:
                if _pid not in final:
                    # Extract the description from the test plan for this ID
                    _desc_match = re.search(
                        rf'\[{re.escape(_pid)}\][^\n]*\n(?:.*?\n)*?.*?expect\s*:([^\n]+)',
                        test_plan
                    )
                    _plan_line = re.search(
                        rf'\[{re.escape(_pid)}\]([^\n]+)', test_plan
                    )
                    _desc = _plan_line.group(1).strip() if _plan_line else ""
                    final[_pid] = TestResult(
                        test_id     = _pid,
                        description = _desc,
                        status      = "SKIP",
                        reason      = "Not executed — no RESULT line recorded",
                        request={}, response={},
                        api_name    = "",
                        test_data   = "",
                        test_case   = f"Verify {_desc.lstrip('— ').strip()}",
                        actual      = "Skipped — LLM did not record a result",
                    )

            # Sort by test_id numerically (T01 < T02 ... T26) for ordered report
            def _tid_sort_key(r):
                m = re.search(r"\d+", r.test_id)
                return int(m.group()) if m else 0

            all_results.clear()
            all_results.extend(sorted(final.values(), key=_tid_sort_key))

            # Populate memory once — this is what drives print_summary and ReportWriter
            memory.results.clear()
            for r in all_results:
                memory.results.append(r)

            _n_skip_filled = sum(1 for r in all_results
                                 if r.status == "SKIP" and "no RESULT line" in r.reason)
            print(f"\n  [Reconcile] {len(all_results)} results captured "
                  f"({sum(1 for r in all_results if r.status=='PASS')} PASS / "
                  f"{sum(1 for r in all_results if r.status=='FAIL')} FAIL / "
                  f"{sum(1 for r in all_results if r.status=='SKIP')} SKIP"
                  + (f", {_n_skip_filled} auto-filled as SKIP)" if _n_skip_filled else ")"))

            # ══════════════════════════════════════════════════════════════════
            #  PHASE 3 — REPORT  (identical to original Orbyt)
            # ══════════════════════════════════════════════════════════════════
            memory.print_summary()

            # config_loader already resolves report_dir to an absolute path
            # relative to the config file — just use it directly
            app_name   = cfg.target.application_name or "API"
            ReportWriter.save(memory, target, cfg.target.report_dir, app_name=app_name)


# ── CLI ────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Orbyt Reasoning Agent — LLM designs and executes the test plan"
    )
    parser.add_argument("--config",       help="Path to app config.json")
    parser.add_argument("--instructions", help="Extra instructions e.g. 'Only Apple phones'")
    parser.add_argument("--test",         help="Single endpoint to test e.g. 'POST /api/phones'")
    args = parser.parse_args()

    asyncio.run(run(
        config_path        = args.config,
        agent_instructions = args.instructions,
        single_test        = args.test,
    ))
