"""
proj8/agent.py  —  Generic Agentic API Tester  v5.0
Group-by-group execution: Python controls the outer loop, AI handles one group at a time.
All settings read from config.json — no credentials on CLI.

Usage:
    python agent.py                            # full suite (group-by-group)
    python agent.py --test "POST /api/phones"  # single endpoint
    python agent.py --config /path/to/config.json
    python agent.py --instructions "Only Apple phones, price 500-800"
"""

import argparse, asyncio, base64, json, math, os, random, re, string, sys, time
from datetime import datetime
from colorama import init as _colorama_init, Fore, Style
_colorama_init(autoreset=True)  # works on Windows without ANSI hacks

# Force UTF-8 output on Windows (avoids CP1252 UnicodeEncodeError with box-drawing
# characters and emoji used in console output).
import io
os.environ.setdefault("PYTHONUTF8", "1")  # Hint for child processes
if hasattr(sys.stdout, "reconfigure"):
    # Python 3.7+ — cleanest approach, works even when stdout is a pipe/subprocess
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
logging.basicConfig(filename='app.log', level=logging.INFO)

sys.path.insert(0, os.path.dirname(__file__))
from config_loader        import load as load_config, print_summary
from rag.spec_loader      import SpecLoader
from rag.test_memory      import TestMemory, TestResult
from rag.app_memory       import AppMemory
from context.engine       import ContextEngine
from tests.plan_generator import TestPlanGenerator, _group_endpoints
import reports.writer      as ReportWriter

MCP_SERVER = os.path.join(os.path.dirname(__file__), "mcp_server", "server.py")



# ──────────────────────────────────────────────────────────────────────────────
# Console helpers
# ──────────────────────────────────────────────────────────────────────────────
def _detect_provider(base_url: str) -> str:
    """Infer a human-readable provider name from the base_url."""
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
    # provider_key : (friendly_name, docs_url, model_tip)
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
                      "Local server rate-limited — check server logs or reduce concurrency"),
    "unknown":       ("AI Provider",     "",
                      "Check your provider's dashboard for quota and billing details"),
}


def _parse_retry_delay(exc_str: str) -> int | None:
    """
    Extract the suggested retry delay (in whole seconds) from a rate-limit error
    string.  Handles formats from all major providers:
      - Gemini / Google : "Please retry in 10.5s"
      - OpenAI           : "Please try again in 10.5s"  or  Retry-After header value
      - Groq             : "retry after 10 seconds"
      - Generic          : any "retry.*in.*Ns" or "retry-after: N"
    Returns None if no hint found.
    """
    patterns = [
        r'retry(?:\s+after)?\s+in\s+([\d.]+)\s*s',   # Gemini / OpenAI style
        r'retry\s+after\s+([\d.]+)\s*s',              # Groq style
        r'retry.after[:\s]+([\d.]+)',                  # header-style
        r'try again in ([\d.]+)\s*s',                  # OpenAI prose
        r'after\s+([\d.]+)\s*second',                  # "after N seconds"
    ]
    for pat in patterns:
        m = re.search(pat, exc_str, re.IGNORECASE)
        if m:
            return math.ceil(float(m.group(1))) + 2   # round up + 2s safety buffer
    return None


def print_quota_exhausted(model: str, retries: int, base_url: str = "") -> None:
    """Print a prominent red banner when the AI API quota is fully exhausted."""
    provider_key  = _detect_provider(base_url)
    friendly, docs_url, model_tip = _PROVIDER_META[provider_key]

    border = Fore.RED + Style.BRIGHT + "\u2588" * 64
    blank  = Fore.RED + Style.BRIGHT + "\u2588" + " " * 62 + "\u2588"
    def row(text: str) -> str:
        # Truncate long lines to fit the box
        text = text[:60] if len(text) > 60 else text
        pad  = 62 - len(text)
        return (Fore.RED + Style.BRIGHT + "\u2588" +
                Fore.WHITE + Style.BRIGHT + f" {text}" + " " * (pad - 1) +
                Fore.RED + Style.BRIGHT + "\u2588")

    print("\n" + border)
    print(blank)
    print(row(f"\U0001f6ab  API QUOTA EXHAUSTED  [{friendly}]"))
    print(blank)
    print(row(f"   Model   : {model}"))
    print(row(f"   Retries : {retries} attempts — all hit rate limits"))
    print(blank)
    print(row("   Your API key quota is used up. Options:"))
    print(blank)
    print(row("   1. Wait ~1 min and re-run (most quotas reset per minute)"))
    print(row(f"   2. {model_tip[:58]}"))
    print(row("   3. Upgrade to a paid plan for higher limits"))
    if docs_url:
        print(row(f"      \u2192 {docs_url}"))
    print(blank)
    print(border + Style.RESET_ALL + "\n")


# \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
# AI client
# \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
def make_ai_client(cfg) -> OpenAI:
    return OpenAI(
        api_key     = cfg.ai.api_key,
        base_url    = cfg.ai.base_url,
        http_client = httpx.Client(verify=cfg.ai.verify_ssl),
    )

# ──────────────────────────────────────────────────────────────────────────────
# Auth
# ──────────────────────────────────────────────────────────────────────────────
def acquire_token(target: str, auth_cfg) -> str | None:
    atype  = auth_cfg.type
    client = httpx.Client(base_url=target, timeout=10, verify=False)

    if atype == "none":
        print("  [Auth] No authentication configured")
        return None

    elif atype == "oauth2_password":
        if auth_cfg.register_url:
            try:
                r = client.post(auth_cfg.register_url,
                                json={"username": auth_cfg.username,
                                      "password": auth_cfg.password})
                if r.status_code == 201:
                    print(f"  [Auth] Registered user '{auth_cfg.username}'")
                elif r.status_code == 409:
                    print(f"  [Auth] User '{auth_cfg.username}' already exists — skipping")
                else:
                    print(f"  [Auth] Register returned {r.status_code}")
            except Exception as e:
                print(f"  [Auth] Register failed: {e}")
        try:
            r = client.post(auth_cfg.login_url,
                            data={"username": auth_cfg.username,
                                  "password": auth_cfg.password},
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
            if r.status_code == 200:
                token = r.json().get("access_token")
                print(f"  [Auth] Login successful — token acquired")
                return token
            else:
                print(f"  [Auth] Login failed {r.status_code}: {r.text[:200]}")
                return None
        except Exception as e:
            print(f"  [Auth] Login error: {e}")
            return None

    elif atype == "bearer_token":
        if auth_cfg.token:
            print(f"  [Auth] Using pre-configured Bearer token")
            return auth_cfg.token
        print("  [Auth] bearer_token set but token is empty in config")
        return None

    elif atype == "api_key":
        if auth_cfg.key:
            print(f"  [Auth] Using API Key in header '{auth_cfg.header_name}'")
            return f"__apikey__{auth_cfg.header_name}::{auth_cfg.key}"
        print("  [Auth] api_key set but key is empty in config")
        return None

    elif atype == "basic":
        if auth_cfg.username and auth_cfg.password:
            creds = base64.b64encode(
                f"{auth_cfg.username}:{auth_cfg.password}".encode()
            ).decode()
            print(f"  [Auth] Using HTTP Basic Auth for '{auth_cfg.username}'")
            return f"__basic__{creds}"
        print("  [Auth] basic set but username/password empty in config")
        return None

    print(f"  [Auth] Unknown auth type: {atype}")
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Tool helpers
# ──────────────────────────────────────────────────────────────────────────────
def mcp_to_openai_tools(mcp_tools) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name":        t.name,
                "description": t.description,
                "parameters":  t.inputSchema,
            }
        }
        for t in mcp_tools
    ]


# ──────────────────────────────────────────────────────────────────────────────
# Result parsers
# ──────────────────────────────────────────────────────────────────────────────

def _parse_json_summary(text: str) -> list[dict] | None:
    """
    Extract the BEST (largest) set of test results from AI output text.

    The AI may emit multiple JSON blocks — tool-call args like {"seq_no":1},
    partial mid-run summaries, and a final complete summary.  We must:
      1. Find every object that contains a "results" key with a non-empty list.
      2. Return the one with the most entries (= the final complete summary).

    We use brace-matching rather than regex because the text often contains
    DeepSeek tool-call tokens (<｜tool▁call▁begin｜> etc.) whose embedded {}
    break all greedy regex approaches.
    """
    candidates: list[list[dict]] = []

    pos = 0
    while True:
        # Find next occurrence of "results" key anywhere in text
        idx = text.find('"results"', pos)
        if idx == -1:
            break
        # Walk backwards to find the enclosing opening brace
        start = text.rfind('{', 0, idx)
        if start == -1:
            pos = idx + 1
            continue
        # Brace-match forward from start to find the closing brace
        depth = 0; end = -1; in_str = False; esc = False
        for i, ch in enumerate(text[start:], start):
            if esc:             esc = False;          continue
            if ch == '\\' and in_str: esc = True;    continue
            if ch == '"':       in_str = not in_str;  continue
            if in_str:          continue
            if   ch == '{':     depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:  end = i; break
        if end == -1:
            pos = idx + 1
            continue
        snippet = text[start:end + 1]
        try:
            obj = json.loads(snippet)
            results = obj.get("results", [])
            if isinstance(results, list) and results:
                # Validate entries look like test results (have test_id + status)
                if any(isinstance(r, dict) and "test_id" in r and "status" in r
                       for r in results):
                    candidates.append(results)
        except Exception:
            pass
        pos = end + 1

    if not candidates:
        return None
    # Return the largest candidate — that is the final complete summary
    return max(candidates, key=len)


def _auto_extract_state(tool_name: str, result_text: str, memory: TestMemory) -> str:
    """Extract seq_no/id from POST/PUT responses and annotate so AI can see them."""
    annotation = ""
    try:
        data   = json.loads(result_text)
        body   = data.get("body", {})
        status = data.get("status_code", 0)
        if not isinstance(body, dict):
            return annotation
        if status in (200, 201):
            for key, val in body.items():
                if isinstance(val, int) and any(x in key.lower()
                                                for x in ("id", "no", "seq")):
                    resource = (tool_name.replace("post_api_", "")
                                         .replace("put_api_", "").rstrip("s"))
                    memory.set(f"{resource}_{key}_last", val)
                    memory.append_list(f"{resource}_{key}_all", val)
                    all_ids = memory.get(f"{resource}_{key}_all", [])
                    annotation = (
                        f"\n\n*** EXTRACTED {key.upper()} = {val} ***"
                        f"\nUSE {key} = {val} FOR ALL SUBSEQUENT GET/PUT/DELETE."
                        f"\nAll {key} values so far: {all_ids}"
                        f"\nDO NOT use {key}=1 — always use {val}."
                    )
                    print(f"  [State] Extracted {key}={val} from {tool_name}")
                    break
    except Exception:
        pass
    return annotation


# ──────────────────────────────────────────────────────────────────────────────
# Targeted-operation helpers
# ──────────────────────────────────────────────────────────────────────────────

# Keywords that suggest a field is used as a natural identifier.
# Defined at module level so both _detect_targeted_operation and
# _build_targeted_plan share exactly the same set.
_ID_LIKE_KWS = {
    "id", "no", "num", "number", "code", "ref", "key",
    "serial", "msisdn", "iccid", "imsi", "imei",
    "bpn", "sub", "conn", "order", "seq",
    "sku", "barcode", "uuid", "token", "handle", "slug",
}


def _detect_targeted_operation(txt: str, loader) -> dict | None:
    """
    Detects instructions that target a SPECIFIC existing record by its
    identifier value — completely spec-driven, no hardcoded field names.

    Works for any application: phones, telco orders, customers, products, etc.

    Returns a dict with keys:
        operation     — "update" | "delete" | "get"
        id_field      — the path parameter name from the spec  (e.g. "seq_no")
        id_value      — the literal value from the instruction (e.g. "SN-888878-34")
        field_updates — dict of field → value to apply (update only)
        endpoint      — "METHOD /path" resolved from the spec
    Returns None if this does not look like a targeted single-record operation.
    """
    if not loader:
        return None

    # ── Step 1: detect operation verb ────────────────────────────────────────
    op = None
    if re.search(r'\b(update|change|modify|edit|set)\b', txt, re.IGNORECASE):
        op = "update"
    elif re.search(r'\b(delete|remove|drop)\b', txt, re.IGNORECASE):
        op = "delete"
    elif re.search(r'\b(get|fetch|retrieve|show|find)\b', txt, re.IGNORECASE):
        op = "get"

    if not op:
        return None

    # ── Step 2: collect ALL path parameter names from the spec ───────────────
    # These are the only names we care about as identifier keywords.
    # e.g. {"seq_no", "phone_id", "order_id", "customer_id", "msisdn", ...}
    _spec_id_params: set[str] = set()
    for ep in loader.all_endpoints():
        for param in (ep.raw.get("parameters") or []):
            _spec_id_params.add(param.lower())

    # Also collect all spec field names that look like identifiers
    # (contain keywords from _ID_LIKE_KWS — defined at module level)
    _spec_id_fields: set[str] = set()
    for ep in loader.all_endpoints():
        rb = ep.raw.get("request_body") or {}
        for f in rb.get("fields", []):
            if any(kw in f.lower() for kw in _ID_LIKE_KWS):
                _spec_id_fields.add(f.lower())

    # Union of all known ID-like names for this specific API
    _all_id_names = _spec_id_params | _spec_id_fields

    # ── Step 3: look for a literal identifier value in the instruction ────────
    #
    # Strategy: build patterns dynamically from spec parameter names so we
    # match "msisdn +35840123456" or "bpn_number BPN123456" just as well as
    # "serial number SN-888878-34" — without any hardcoding.
    #
    # We try four pattern families in order (most → least specific):

    raw_id_value = None

    # Family A: spec param name used literally in the instruction
    #   e.g. "seq_no 42"  /  "order_id = ORD-001"  /  "msisdn is +35840..."
    for param in sorted(_all_id_names, key=len, reverse=True):   # longest first
        # build a flexible pattern: <param_name> [=:is]? <value>
        param_pat = re.escape(param).replace(r'\_', r'[_\s]?')
        _m = re.search(
            param_pat + r'\s*(?:=|:|\bis\b)?\s*([A-Za-z0-9+][\w.\-+/]*)',
            txt, re.IGNORECASE
        )
        if _m:
            raw_id_value = _m.group(1).strip()
            break

    # Family B: human label + value — includes ALL spec id-like field names as labels
    #   "serial number SN-888878-34"  /  "sku SKU-ABC-001"  /  "order ref ORD-7"
    if not raw_id_value:
        _label_alts = '|'.join(
            re.escape(n).replace(r'\_', r'[_\s]?')
            for n in sorted(_all_id_names, key=len, reverse=True)
            if len(n) > 1
        )
        _extra_labels = (
            r'serial\s*(?:number|no\.?)?'
            r'|order\s*(?:ref(?:erence)?|no\.?|id)?'
            r'|customer\s*(?:id|no\.?)?'
            r'|record\s*(?:id|no\.?)?'
        )
        _full_label = (
            r'(?:' + _extra_labels
            + (r'|' + _label_alts if _label_alts else '')
            + r')\s+([A-Za-z0-9+][\w.\-+/]*)'
        )
        label_pat = re.compile(_full_label, re.IGNORECASE)
        _m = label_pat.search(txt)
        if _m:
            raw_id_value = _m.group(1).strip()

    # Family C: relational form using a spec-known ID keyword
    #   "with id 7"  /  "having bpn_number BPN123456"  /  "where order_id is ORD-1"
    if not raw_id_value:
        _kw_alt = '|'.join(
            re.escape(n).replace(r'\_', r'[_\s]?')
            for n in sorted(_all_id_names, key=len, reverse=True)
            if len(n) > 1
        )
        if _kw_alt:
            rel_pat = re.compile(
                r'(?:with|having|where|whose)\s+(?:' + _kw_alt + r')'
                r'\s*(?:=|:|\bis\b|of)?\s*([A-Za-z0-9+][\w.\-+/]*)',
                re.IGNORECASE
            )
            _m = rel_pat.search(txt)
            if _m:
                raw_id_value = _m.group(1).strip()

    # Family D: bare numeric or structured code right after a verb phrase
    #   "update record 42"  /  "delete item 7"
    if not raw_id_value:
        _m = re.search(
            r'(?:update|delete|remove|get|fetch|retrieve|find|show|edit|modify)'
            r'(?:\s+(?:the|a|an|this|that))?\s+(?:record|item|entry|row|object)?'
            r'\s+(\d[\w.\-/]*)',
            txt, re.IGNORECASE
        )
        if _m:
            raw_id_value = _m.group(1).strip()

    if not raw_id_value:
        return None

    # ── Step 4: resolve the best matching endpoint from the spec ─────────────
    http_method_map = {
        "update": ["PUT", "PATCH"],
        "delete": ["DELETE"],
        "get":    ["GET"],
    }
    candidates = [
        ep for ep in loader.all_endpoints()
        if ep.raw["method"].upper() in http_method_map[op]
        and "{" in ep.raw["path"]
    ]
    if not candidates:
        return None

    # Score by how many path words appear in the instruction
    def _score(ep):
        path_words = set(re.findall(r'[a-z]+', ep.raw["path"].lower()))
        txt_words  = set(re.findall(r'[a-z]+', txt.lower()))
        return len(path_words & txt_words)

    best     = max(candidates, key=_score)
    id_param = (best.raw.get("parameters") or list(_spec_id_params)[:1] or ["id"])[0]
    detected_endpoint = f"{best.raw['method'].upper()} {best.raw['path']}"

    print(f"      Targeted operation detected: {op.upper()} record "
          f"where {id_param}={raw_id_value!r}")
    print(f"      Resolved endpoint: {detected_endpoint}")

    # ── Step 5: extract field updates (update ops only) ───────────────────────
    # Completely spec-driven: we only recognise field names that actually exist
    # in the spec's request body. No hardcoded "make", "model", "price" etc.
    field_updates: dict[str, str] = {}

    if op == "update":
        # Get the writable fields for this endpoint from the spec
        _writable_fields: list[str] = []
        for ep in loader.all_endpoints():
            if (ep.raw["method"].upper() in ("PUT", "PATCH")
                    and "{" in ep.raw["path"]
                    and ep.raw["path"] == best.raw["path"].replace(
                        best.raw["method"].upper(), ep.raw["method"].upper())):
                _writable_fields = (ep.raw.get("request_body") or {}).get("fields", [])
                break
        # Fallback: use fields from the matched endpoint itself
        if not _writable_fields:
            _writable_fields = (best.raw.get("request_body") or {}).get("fields", [])

        _writable_lower = {f.lower(): f for f in _writable_fields}

        # Pass A: explicit "set/change/update <field> to <value>"
        for fm in re.finditer(
            r'(?:set|change|update|make)\s+([\w\s,]+?)\s+(?:to|=|as)\s+'
            r'([A-Za-z0-9+][\w.\-+]*)(?:\s+and\b|\s*,|\s*$)',
            txt, re.IGNORECASE
        ):
            raw_fields = fm.group(1).strip()
            value      = fm.group(2).strip()
            for word in re.split(r',|\band\b', raw_fields):
                word = re.sub(r'\b(the|a|an)\b', '', word,
                              flags=re.IGNORECASE).strip().lower()
                if not word:
                    continue
                # Match against actual spec field names (fuzzy: word in field OR field in word)
                matched_field = next(
                    (orig for fl, orig in _writable_lower.items()
                     if word in fl or fl in word),
                    None
                )
                if matched_field:
                    field_updates[matched_field] = value
                    print(f"      Field update: {matched_field} = {value!r}")

        # Pass B: "to <Value> <field_name>" — value precedes the field keyword
        #   "to Apple Model and Make"  →  value=Apple, fields=[model, make]
        #   "to 99.99 price"           →  value=99.99, fields=[price]
        if _writable_lower:
            field_alts = '|'.join(
                re.escape(fl) for fl in sorted(_writable_lower, key=len, reverse=True)
                if len(fl) > 2
            )
            if field_alts:
                m_to = re.search(
                    r'\bto\s+([A-Za-z0-9+][\w .\-+]*?)\s+'
                    r'((?:' + field_alts + r')(?:\s+and\s+(?:' + field_alts + r'))*)',
                    txt, re.IGNORECASE
                )
                if m_to:
                    value      = m_to.group(1).strip()
                    fields_str = m_to.group(2).strip()
                    for fld_word in re.split(r'\s+and\s+', fields_str,
                                            flags=re.IGNORECASE):
                        fld_word = fld_word.strip().lower()
                        matched_field = next(
                            (orig for fl, orig in _writable_lower.items()
                             if fld_word in fl or fl in fld_word),
                            None
                        )
                        if matched_field and matched_field not in field_updates:
                            field_updates[matched_field] = value
                            print(f"      Field update (inferred): "
                                  f"{matched_field} = {value!r}")

    return {
        "operation":     op,
        "id_field":      id_param,
        "id_value":      raw_id_value,
        "field_updates": field_updates,
        "endpoint":      detected_endpoint,
    }


def _build_targeted_plan(op_info: dict, loader, agent_instructions: str) -> str:
    """
    Build a focused plan for a targeted single-record operation.
    Completely spec-driven — no hardcoded field names, values, or defaults.

    Steps generated:
      T01  PREREQUISITE  — confirm record exists via list endpoint
      T02  OPERATION     — PUT/PATCH/DELETE/GET the exact record
      T03  VERIFY        — re-fetch to confirm result (update/delete only)
    """
    from tests.plan_generator import _slugify as _sl, _fake_value

    op          = op_info["operation"]
    id_field    = op_info["id_field"]
    id_value    = op_info["id_value"]
    updates     = op_info["field_updates"]
    endpoint    = op_info["endpoint"]
    method, path = endpoint.split(" ", 1)
    tool        = _sl(method, path)
    ts          = int(time.time())

    list_path = path.split("/{")[0] if "/{" in path else path

    # List endpoint for existence check
    list_ep = next(
        (c for c in loader.all_endpoints()
         if c.raw["method"].upper() == "GET"
         and c.raw["path"].lower() == list_path.lower()
         and "{" not in c.raw["path"]),
        None,
    )
    list_tool = _sl("get", list_path) if list_ep else None

    # Single-record GET for post-operation verification
    get_ep = next(
        (c for c in loader.all_endpoints()
         if c.raw["method"].upper() == "GET"
         and "{" in c.raw["path"]
         and c.raw["path"].lower().split("/{")[0] == list_path.lower()),
        None,
    )
    get_tool = _sl("get", get_ep.raw["path"]) if get_ep else None

    lines = [
        f"# TARGETED OPERATION: {op.upper()} record where {id_field}={id_value}",
        f"# Instruction: {agent_instructions}",
        f"# run_ts={ts}",
        "",
        "MANDATORY: Use the EXACT identifier value given — do NOT substitute another record.",
        f"  Target: {id_field} = {id_value!r}",
        "",
        "Use MCP tools for every API call — never call URLs directly.",
        "Report RESULT lines after EVERY tool call:",
        "  RESULT | T<NN> | PASS/FAIL/SKIP | reason | METHOD /path"
        " | key=val,... | test_case | actual",
        "",
    ]

    tc = 1

    # T01 — confirm the record exists
    if list_tool:
        lines += [
            f"[T{tc:02d}] PREREQUISITE — confirm record exists",
            f"  tool   : {list_tool}",
            f"  expect : HTTP 200 — find the record where {id_field}={id_value!r}",
            f"  note   : If not found, mark subsequent steps SKIP and report NOT FOUND.",
            "",
        ]; tc += 1

    # T02 — main operation
    if op == "update":
        # Build body purely from spec fields + instruction updates + _fake_value defaults
        rb     = next(
            (c.raw.get("request_body") or {}
             for c in loader.all_endpoints()
             if c.raw["method"].upper() in ("PUT", "PATCH")
             and "{" in c.raw["path"]
             and c.raw["path"].lower().split("/{")[0] == list_path.lower()),
            {},
        )
        fields = rb.get("fields", [])

        body = {}
        for f in fields:
            # 1. Explicit update from instruction — match loosely against field name
            matched = next(
                (v for k, v in updates.items()
                 if k.lower() in f.lower() or f.lower() in k.lower()),
                None
            )
            if matched is not None:
                body[f] = matched
            # 2. Image/media fields — always "auto" (spec-convention for binary uploads)
            elif any(kw in f.lower() for kw in ("image", "photo", "media",
                                                  "thumbnail", "avatar", "logo")):
                body[f] = "auto"
            # 3. ID field — preserve the exact identifier value when:
            #    a) field name matches the path parameter name directly, OR
            #    b) field name is semantically an identifier field AND the id_value
            #       looks like it could have come from this field (e.g. serial_number
            #       when id_param=seq_no but value is SN-888878-34)
            elif (f.lower() == id_field.lower()
                  or id_field.lower() in f.lower()
                  or f.lower() in id_field.lower()
                  or any(kw in f.lower() for kw in _ID_LIKE_KWS)):
                body[f] = id_value
            # 4. Everything else — use _fake_value with field_overrides from updates
            else:
                body[f] = _fake_value(
                    f, index=1, ts=ts,
                    instruction_vars={"field_overrides": updates} if updates else {}
                )

        update_note = (
            ', '.join(f'{k}={v!r}' for k, v in updates.items())
            if updates else "see instruction — apply all mentioned field values"
        )
        lines += [
            f"[T{tc:02d}] UPDATE — apply changes to {id_field}={id_value!r}",
            f"  tool   : {tool}",
            f"  param  : {id_field} = {id_value}",
            f"  body   : {json.dumps(body)}",
            f"  note   : These fields MUST reflect the instruction: {update_note}",
            f"  expect : HTTP 200, updated fields confirmed in response",
            "",
        ]; tc += 1

        if get_tool:
            lines += [
                f"[T{tc:02d}] VERIFY — re-fetch record after update",
                f"  tool   : {get_tool}",
                f"  param  : {id_field} = {id_value}",
                f"  expect : HTTP 200, confirm updated values are persisted",
                "",
            ]; tc += 1

    elif op == "delete":
        lines += [
            f"[T{tc:02d}] DELETE — remove record where {id_field}={id_value!r}",
            f"  tool   : {tool}",
            f"  param  : {id_field} = {id_value}",
            f"  expect : HTTP 200 or 204",
            "",
        ]; tc += 1

        if get_tool:
            lines += [
                f"[T{tc:02d}] VERIFY — confirm record is gone",
                f"  tool   : {get_tool}",
                f"  param  : {id_field} = {id_value}",
                f"  expect : HTTP 404 — record must no longer exist",
                "",
            ]; tc += 1

    elif op == "get":
        lines += [
            f"[T{tc:02d}] GET — fetch record where {id_field}={id_value!r}",
            f"  tool   : {tool}",
            f"  param  : {id_field} = {id_value}",
            f"  expect : HTTP 200, correct record returned",
            "",
        ]; tc += 1

    lines += [
        "=" * 56,
        "ALL STEPS ABOVE ARE NOW COMPLETE.",
        "Output ONLY a VALID ```json fenced block like this:",
        '{"results":[{"test_id":"T01","description":"...","status":"PASS",',
        ' "reason":"...","api_name":"METHOD /path","test_data":"key=val",',
        ' "test_case":"Verify that ...","actual":"HTTP 2xx ..."},...]}',
        "",
        "[END OF PLAN]",
    ]
    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────────────────────
# Instruction parser  (all user instructions parsed once, applied to every group)
# ──────────────────────────────────────────────────────────────────────────────
def parse_instructions(agent_instructions: str,
                       loader=None,
                       app_mem=None) -> tuple:
    """
    Returns (requested_count, instruction_vars, detected_endpoint)
    requested_count   — int | None  — how many test cases per group
    instruction_vars  — dict        — data constraints for plan generator
    detected_endpoint — str | None  — 'METHOD /path' if user specified one

    When a SpecLoader is provided, instruction_vars are derived from the
    actual fields in the spec so the parser works for any application.

    When app_mem (AppMemory) is provided, field alias resolutions are
    recorded for use in future runs, and known aliases from previous runs
    are used to improve field matching.

    If the instruction targets a specific existing record (e.g. "update the
    device with serial SN-888878-34"), detected_endpoint is set so run() routes
    to single-endpoint mode, and instruction_vars carries the targeted operation
    details so build_single_test can build the right plan.
    """
    if not agent_instructions:
        return None, {}, None

    txt               = agent_instructions
    requested_count   = None
    instruction_vars  = {}
    detected_endpoint = None

    # ── Targeted single-record operation — check FIRST ────────────────────────
    # If the instruction names a specific record (by its ID value), treat it as
    # a targeted operation rather than a test-generation instruction.
    # This must be checked before the generic field-override parser which would
    # otherwise produce garbled matches on the identifier clause.
    if loader:
        op_info = _detect_targeted_operation(txt, loader)
        if op_info:
            instruction_vars["_targeted_op"] = op_info
            detected_endpoint = op_info["endpoint"]
            return requested_count, instruction_vars, detected_endpoint

    # Count directive
    m = re.search(r'(\d+)\s*(?:different\s*)?(?:test\s*)?cases?'
                  r'|(?:test|run|execute|generate)\s+(\d+)',
                  txt, re.IGNORECASE)
    if m:
        requested_count = int(m.group(1) or m.group(2))
        scope = "per group" if re.search(
            r'each\s*api|per\s*api|every\s*api|all\s*api',
            txt, re.IGNORECASE) else "total"
        print(f"      Count directive: {requested_count} ({scope})")

    # Endpoint detection
    m_ep = re.search(r'\b(GET|POST|PUT|PATCH|DELETE)\b\s+([/\w{}_-]+)',
                     txt, re.IGNORECASE)
    if m_ep:
        ep_method = m_ep.group(1).upper()
        ep_path   = m_ep.group(2)
        if not ep_path.startswith('/'):
            ep_path = '/' + ep_path
        detected_endpoint = f"{ep_method} {ep_path}"
        print(f"      Endpoint from instruction: {detected_endpoint}")

    # Numeric ranges
    range_pat = re.compile(
        r'([\w\s]*)\s*(?:between|range|from)?\s*'
        r'(\d+(?:\.\d+)?)\s*(?:to|and|-)\s*(\d+(?:\.\d+)?)',
        re.IGNORECASE)
    for rm in range_pat.finditer(txt):
        hint = rm.group(1).strip().lower()
        lo, hi = float(rm.group(2)), float(rm.group(3))
        if any(w in hint for w in ["case", "test", "execute", "run"]):
            continue
        if any(w in hint for w in ["serial", "sim", "msisdn", "id", "num", "code", "no"]):
            instruction_vars["range_id_fields"] = (int(lo), int(hi))
            print(f"      ID range: {int(lo)}-{int(hi)}")
        elif any(w in hint for w in ["price", "amount", "fee", "cost", "charge",
                                      "rate", "speed", "mbps", "tariff"]):
            instruction_vars["range_numeric_fields"] = (lo, hi)
            print(f"      Numeric range: {lo}-{hi}")
        elif any(w in hint for w in ["day", "duration", "validity", "period",
                                      "month", "year", "qty", "count"]):
            instruction_vars["range_duration_fields"] = (int(lo), int(hi))
            print(f"      Duration range: {int(lo)}-{int(hi)}")
        else:
            instruction_vars[f"range_{hint.replace(' ', '_')}"] = (lo, hi)

    # Field overrides  ("set price to 99", "change make to Apple")
    field_overrides = {}
    for fm in re.finditer(
        r'(?:update|set|change|make)\s+([\w\s,]+?)\s+(?:to|=|as)\s+'
        r'([A-Za-z0-9][\w ]*?)(?:\s+and\b|\s*$|,)',
        txt, re.IGNORECASE
    ):
        fields_raw = fm.group(1).strip()
        value      = fm.group(2).strip()
        for field in re.split(r',|\band\b', fields_raw):
            field = re.sub(r'\bthe\b', '', field.strip().lower()).strip()
            if not field:
                continue
            # Resolve through app_mem aliases (e.g. "brand" → "make")
            canonical = app_mem.resolve_field_alias(field) if app_mem else field
            field_overrides[canonical] = value
            if app_mem and canonical != field:
                print(f"      Field override: {field} → {canonical} = {value!r}")
            else:
                print(f"      Field override: {field} = {value!r}")
    if field_overrides:
        instruction_vars["field_overrides"] = field_overrides

    # Brand filter — use app_mem to find which spec field is the categorical filter
    # field for this application (could be "make", "brand", "category", "plan", etc.)
    _makes = ["apple", "samsung", "google", "oneplus", "sony",
              "nokia", "motorola", "huawei", "xiaomi", "realme"]
    for mk in _makes:
        if re.search(r'\b' + mk + r'\b', txt, re.IGNORECASE):
            instruction_vars["filter_string"] = mk.capitalize()
            # Use app_mem alias to find the right field name (not hardcoded "make")
            _filter_field = "make"
            if app_mem:
                _filter_field = app_mem.resolve_field_alias("make")
            instruction_vars.setdefault("field_overrides", {})[_filter_field] = mk.capitalize()
            print(f"      Brand filter: {mk.capitalize()} (field: {_filter_field!r})")
            break

    # Generic string filter
    if "filter_string" not in instruction_vars:
        m_str = re.search(r'(?:only|use|with|for)\s+([A-Z][a-zA-Z]+)\b', txt)
        if m_str:
            word = m_str.group(1)
            skip = {"the", "a", "an", "and", "or", "but", "this", "that", "each",
                    "every", "all", "api", "test", "case", "cases", "different",
                    "execute", "run", "generate"}
            if word.lower() not in skip:
                instruction_vars["filter_string"] = word
                print(f"      String filter: {word}")

    return requested_count, instruction_vars, detected_endpoint


# ──────────────────────────────────────────────────────────────────────────────
# Single-endpoint plan builder  (used when --test is given)
# ──────────────────────────────────────────────────────────────────────────────
def build_single_test(test_arg: str, loader: SpecLoader,
                      requested_count: int = None,
                      instruction_vars: dict = None,
                      agent_instructions=None) -> str:
    instruction_vars = instruction_vars or {}

    # ── Targeted single-record operation ──────────────────────────────────────
    # If parse_instructions detected a specific-record operation (e.g. "update
    # the device with serial SN-888878-34"), delegate entirely to the targeted
    # plan builder — no generic test case generation needed.
    if "_targeted_op" in instruction_vars:
        return _build_targeted_plan(
            instruction_vars["_targeted_op"], loader, agent_instructions or ""
        )
    parts = test_arg.strip().split(None, 1)
    if len(parts) != 2:
        return (f"Test this endpoint: {test_arg}\n"
                f"Use the most appropriate MCP tool.\n\n[END OF PLAN]")

    method = parts[0].upper()
    path   = parts[1].strip()

    endpoint = next(
        (c for c in loader.all_endpoints()
         if c.raw["method"].upper() == method
         and c.raw["path"].lower() == path.lower()),
        None,
    )
    if not endpoint:
        return (f"Test {method} {path}.\nUse the most appropriate MCP tool.\n"
                f"Make one realistic call and report PASS or FAIL.\n\n[END OF PLAN]")

    rb     = endpoint.raw.get("request_body") or {}
    fields = rb.get("fields", [])
    multi  = rb.get("multipart", False)
    ts     = int(time.time())
    rand6  = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
    unique = f"{ts}-{rand6}"
    makes  = ["Apple", "Samsung", "Google", "OnePlus", "Sony"]
    models = ["iPhone 15 Pro", "Galaxy S24", "Pixel 8", "Nord 3", "Xperia 1"]
    idx    = ts % 5

    list_path  = path.split("/{")[0] if "/{" in path else path
    list_chunk = next(
        (c for c in loader.all_endpoints()
         if c.raw["method"].upper() == "GET"
         and c.raw["path"].lower() == list_path.lower()
         and "{" not in c.raw["path"]),
        None,
    )

    from tests.plan_generator import _slugify as _sl
    id_param  = (endpoint.raw.get("parameters") or ["seq_no"])[0]
    list_tool = _sl("get", list_path) if list_chunk else "get_api_phones"
    tool      = _sl(method, path)

    _isr = instruction_vars.get("range_id_fields")
    _ipr = instruction_vars.get("range_numeric_fields")
    _imk = (instruction_vars.get("filter_string") or
            (instruction_vars.get("field_overrides") or {}).get("make"))

    # Build base body
    body = {}
    for f in fields:
        fl = f.lower()
        if   "serial" in fl:
            if _isr:
                rnd = "".join(random.choices(string.ascii_uppercase + string.digits, k=4))
                body[f] = f"SN-{_isr[0]:04d}-{rnd}"
            else:
                body[f] = f"SN-{unique}"
        elif "make"  in fl: body[f] = _imk or makes[idx]
        elif "model" in fl:
            mk_lower  = (_imk or makes[idx]).lower()
            mmap      = {"apple": "iPhone 15 Pro", "samsung": "Galaxy S24",
                         "google": "Pixel 8", "oneplus": "Nord 3", "sony": "Xperia 1"}
            body[f] = mmap.get(mk_lower, models[idx])
        elif "price" in fl:
            if _ipr: body[f] = round((_ipr[0] + _ipr[1]) / 2, 2)
            else:    body[f] = round(299.99 + idx * 100, 2)
        elif "image" in fl: body[f] = "auto"

    req_fields = [f for f in fields
                  if "serial" not in f.lower()
                  and "image"  not in f.lower()
                  and "clear"  not in f.lower()]

    lines = [
        f"# FOCUSED TEST: {method} {path}",
        f"# {endpoint.raw.get('summary', '')}",
        f"# run_ts={ts}", "",
    ]

    if agent_instructions and agent_instructions.strip():
        lines += [
            "",
            "MANDATORY USER INSTRUCTIONS (STRICTLY ENFORCE):",
        ]

        for l in agent_instructions.strip().splitlines():
            if l.strip():
                lines.append(f"- {l.strip()}")

        lines += [
            "",
            "CRITICAL:",
            "- Apply these instructions to EVERY test case.",
            "- DO NOT generate random/default values that violate these rules.",
            "- If instructions specify filters (e.g., Apple, price range), ALL requests MUST follow them.",
            "- If you violate this, the test is INVALID.",
            ""
        ]

    import string as _str
    all_cases = []
    tc = 1

    if method == "POST":
        all_cases.append({"id": f"T{tc:02d}", "type": "POSITIVE",
                          "label": "create with valid data", "tool": tool, "body": body,
                          "expect": "HTTP 201, id/seq_no in response"}); tc += 1

        if multi and any("image" in f.lower() for f in fields):
            all_cases.append({"id": f"T{tc:02d}", "type": "POSITIVE",
                               "label": "verify image stored", "tool": "verify_image",
                               "param": "seq_no = <from CREATE response>",
                               "expect": "image_verified=true"}); tc += 1

        for ei, (mk, mo, pr) in enumerate([
            ("Samsung", "Galaxy S25", 899.99),
            ("Apple",   "iPhone 16", 1099.99),
            ("Google",  "Pixel 9",    799.99),
        ], 1):
            re6 = "".join(random.choices(_str.ascii_uppercase + _str.digits, k=6))
            be  = dict(body)
            for f in be:
                if "serial" in f.lower():
                    if _isr:
                        sn = min(_isr[0] + ei * max(1, (_isr[1]-_isr[0])//5), _isr[1])
                        be[f] = f"SN-{sn:04d}-{re6[:4]}"
                    else:
                        be[f] = f"SN-{ts}-EX{ei}-{re6}"
                elif "make"  in f.lower(): be[f] = _imk or mk
                elif "model" in f.lower(): be[f] = mo
                elif "price" in f.lower():
                    if _ipr: be[f] = round(_ipr[0]+ei*(_ipr[1]-_ipr[0])/4, 2)
                    else:    be[f] = pr
            all_cases.append({"id": f"T{tc:02d}", "type": "POSITIVE",
                               "label": f"create {mk}", "tool": tool, "body": be,
                               "expect": "HTTP 201"}); tc += 1

        all_cases.append({"id": f"T{tc:02d}", "type": "NEGATIVE",
                          "label": "duplicate serial → 409", "tool": tool, "body": body,
                          "expect": "HTTP 409"}); tc += 1

        for rf in req_fields[:4]:
            bm = {k: v for k, v in body.items() if k != rf}
            all_cases.append({"id": f"T{tc:02d}", "type": "NEGATIVE",
                               "label": f"missing {rf!r} → 422",
                               "tool": tool, "body": bm,
                               "expect": "HTTP 422"}); tc += 1

        pf = next((f for f in fields if "price" in f.lower()), None)
        if pf:
            bb = dict(body)
            for f in bb:
                if "serial" in f.lower():
                    bb[f] = f"SN-{ts}-BADPRICE"
            bb[pf] = "not-a-number"
            all_cases.append({"id": f"T{tc:02d}", "type": "NEGATIVE",
                               "label": "invalid price → 422",
                               "tool": tool, "body": bb,
                               "expect": "HTTP 422"}); tc += 1

        has_img = 1 if (multi and any("image" in f.lower() for f in fields)) else 0
        dynamic_default = 1 + has_img + min(3, len(req_fields)) + 1 + min(len(req_fields), 4) + 1
        target   = requested_count if requested_count else dynamic_default
        selected = all_cases[:min(target, len(all_cases))]
        print(f"      POST cases: {len(selected)} (pool={len(all_cases)})")

    elif method == "GET" and "{" not in path:
        selected = [
            {"id": "T01", "type": "POSITIVE", "label": "retrieve full list",
             "tool": tool, "expect": "HTTP 200, JSON array"},
            {"id": "T02", "type": "POSITIVE", "label": "list has expected fields",
             "tool": tool, "expect": f"each item has {id_param}"},
            {"id": "T03", "type": "POSITIVE", "label": "consistent second call",
             "tool": tool, "expect": "HTTP 200"},
        ]

    elif method == "GET" and "{" in path:
        selected = [
            {"id": "T01", "type": "PREREQUISITE",
             "label": f"GET {list_path} to find real {id_param}",
             "tool": list_tool, "expect": f"HTTP 200 — store first {id_param} as ID_A"},
            {"id": "T02", "type": "POSITIVE", "label": f"retrieve by ID_A",
             "tool": tool, "p": f"{id_param}=ID_A", "expect": "HTTP 200"},
            {"id": "T03", "type": "NEGATIVE", "label": "non-existent → 404",
             "tool": tool, "p": f"{id_param}=999999", "expect": "HTTP 404"},
        ]

    elif method == "DELETE" and "{" in path:
        selected = [
            {"id": "T01", "type": "PREREQUISITE",
             "label": f"GET {list_path} to find real {id_param}",
             "tool": list_tool, "expect": f"HTTP 200 — store LAST {id_param} as ID_DEL"},
            {"id": "T02", "type": "NEGATIVE", "label": "non-existent → 404",
             "tool": tool, "p": f"{id_param}=999999", "expect": "HTTP 404"},
            {"id": "T03", "type": "POSITIVE", "label": "delete real record",
             "tool": tool, "p": f"{id_param}=ID_DEL", "expect": "HTTP 200 or 204"},
            {"id": "T04", "type": "NEGATIVE", "label": "delete again → 404",
             "tool": tool, "p": f"{id_param}=ID_DEL", "expect": "HTTP 404"},
        ]

    else:
        selected = all_cases

    if not selected:
        return (f"Test {method} {path}.\nUse the most appropriate MCP tool.\n"
                f"Make one realistic call and report PASS or FAIL.\n\n[END OF PLAN]")

    for case in selected:
        lines.append(f"[{case['id']}] {case['type']} — {case['label']}")
        lines.append(f"  tool   : {case['tool']}")
        if case.get("param"):  lines.append(f"  param  : {case['param']}")
        elif case.get("p"):    lines.append(f"  param  : {case['p']}")
        elif case.get("body"): lines.append(f"  body   : {json.dumps(case['body'])}")
        lines.append(f"  expect : {case['expect']}")
        lines.append("")

    lines += ["", "Report: RESULT | T<NN> | PASS/FAIL/SKIP | reason | METHOD /path | data | test_case | actual",
              "", "[END OF PLAN]"]
    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────────────────────
# Group plan builder  — produces a focused plan for one endpoint group
# ──────────────────────────────────────────────────────────────────────────────
def build_group_plan(group_name: str, eps, loader: SpecLoader, ts: int,
                     counter_start: int,
                     run_auth_tests: bool,
                     requested_count: int | None,
                     instruction_vars: dict,
                     shared_state: dict,
                     agent_instructions=None) -> tuple[str, int]:
    """
    Build a focused test plan for a single endpoint group.
    Returns (plan_text, next_counter_value).
    shared_state carries IDs discovered in previous groups (e.g. product_id).
    """
    gen     = TestPlanGenerator(loader, run_auth_tests=run_auth_tests)
    counter = [counter_start]
    lines   = [
        f"# GROUP PLAN: {group_name.upper()}",
        f"# run_ts={ts}  starting at T{counter_start:02d}",
        "#",
        "# CRITICAL RULES:",
        "# 1. Use ONLY IDs from actual API responses — never hardcode 1 or 2.",
        "# 2. After every CREATE read the id/seq_no FROM THE RESPONSE and use it.",
        "# 3. For image fields always pass value 'auto'.",
    ]

    # Inject shared state so AI can reference IDs from previous groups
    if shared_state:
        lines += ["#", "# STATE FROM PREVIOUS GROUPS — use these real values:"]
        for k, v in shared_state.items():
            lines.append(f"#   {k} = {json.dumps(v)}")

    lines += [
        "",
        "Use MCP tools for every API call — never call URLs directly.",
        "Report RESULT lines after EVERY tool call:",
        "  RESULT | T<NN> | PASS/FAIL/SKIP | reason | METHOD /path | key=val,... | test_case | actual",
        "",
    ]

    if agent_instructions and agent_instructions.strip():
        lines += [
            "",
            "MANDATORY USER INSTRUCTIONS (STRICTLY ENFORCE):",
        ]

        for l in agent_instructions.strip().splitlines():
            if l.strip():
                lines.append(f"- {l.strip()}")

        lines += [
            "",
            "CRITICAL:",
            "- Apply these instructions to EVERY test case.",
            "- DO NOT generate random/default values that violate these rules.",
            "- If instructions specify filters (e.g., Apple, price range), ALL requests MUST follow them.",
            "- If you violate this, the test is INVALID.",
            ""
        ]

    gen._write_group(
        group_name, eps, lines, counter, ts,
        requested_count=requested_count,
        instruction_vars=instruction_vars,
    )

    lines += [
        "",
        "=" * 56,
        "ALL STEPS ABOVE ARE NOW COMPLETE.",
        "Output ONLY a VALID ```json fenced block like this:",
        '{"results":[{"test_id":"T01","description":"...","status":"PASS",',
        ' "reason":"...","api_name":"METHOD /path","test_data":"key=val",',
        ' "test_case":"Verify that ...","actual":"HTTP 2xx ..."},...]}',
        "",
        "[END OF PLAN]",
    ]
    return "\n".join(lines), counter[0]


# ──────────────────────────────────────────────────────────────────────────────
# Auth group detector
# ──────────────────────────────────────────────────────────────────────────────
def _is_auth_group(group_name: str, eps) -> bool:
    gn = group_name.lower()
    if any(k in gn for k in ("auth", "login", "register", "token", "user", "account")):
        return True
    for ep in eps:
        if any(k in ep.raw["path"].lower()
               for k in ("/auth/", "/login", "/register", "/token")):
            return True
    return False


# ──────────────────────────────────────────────────────────────────────────────
# Single group AI executor
# ──────────────────────────────────────────────────────────────────────────────
async def run_group(
    group_name: str,
    plan_text: str,
    mcp_session,
    openai_tools: list,
    ai: OpenAI,
    cfg,
    context: ContextEngine,
    memory: TestMemory,
    bearer_token: str | None,
    agent_instructions: str | None,
    group_index: int,
    total_groups: int,
) -> list[TestResult]:
    """
    Drive the AI to execute one group's test plan.
    Returns list[TestResult] collected from this group.
    """
    auth_note = (
        "\nAuthentication: Bearer token injected automatically into every API call."
        if bearer_token else
        "\nAuthentication: None — API is open."
    )

    goal = (
        f"Execute ALL test steps for group '{group_name}' "
        f"(group {group_index} of {total_groups}). "
        f"Run every single step. Do NOT stop until you see [END OF PLAN]."
        + auth_note
    )

    if agent_instructions:
        nl    = "\n"
        items = nl.join(
            "  * " + l.strip()
            for l in agent_instructions.strip().splitlines()
            if l.strip()
        )
        goal += (f"\n\nMANDATORY USER INSTRUCTIONS (apply to every test call):\n"
                 f"{items}\nThese override all default test data.")

    system_prompt = context.system_prompt(goal=goal)
    user_message  = context.build_test_message(plan_text)

    messages  = [
        {"role": "system", "content": system_prompt},
        {"role": "user",   "content": user_message},
    ]

    group_results: list[TestResult] = []
    full_text      = ""
    iteration      = 0
    max_iter       = cfg.ai.max_iter     # honoured per group
    json_seen         = False            # True once AI outputs a stable final JSON block
    last_result_count = 0                # track when results stop growing
    stale_iterations  = 0               # iterations with no new results
    _prev_json_count  = 0               # JSON result count from previous iteration
    _json_stable_iters = 0              # how many iters the JSON count has been unchanged
    # Minimum iterations before stale-guard or json_seen can trigger an exit.
    # Gives the AI time to call tools for every step before we consider it "done".
    # We don't have the endpoint count here, so use a safe floor of 8 iterations
    # (enough for a full CRUD group: list + 3 creates + get + update + 2 deletes).
    _min_iter_before_exit = 8

    print(f"\n{'─'*64}")
    print(f"  ▶  GROUP {group_index}/{total_groups}: {group_name.upper()}")
    print(f"{'─'*64}")

    while iteration < max_iter:
        iteration += 1

        # Retry loop — handles 429 rate-limit errors with exponential backoff.
        # Reads the API-suggested "retry in Xs" delay when available.
        _max_retries  = 6
        _default_wait = 15         # fallback wait in seconds

        # ── Token parameter — resolved once per group, cached in the outer scope ──
        # Some models (OpenAI o1/o3/o4, gpt-4o etc.) require 'max_completion_tokens'.
        # Others (Claude, Gemini, DeepSeek, older GPT-3.5/4 etc.) use 'max_tokens'.
        # Some models accept neither and must be called with no token limit at all.
        # Strategy:
        #   1. First call uses whatever cfg.ai.token_param says (default: auto-detect).
        #   2. If the model rejects the param with a 400 unsupported_parameter error,
        #      we automatically fall back through the chain:
        #        max_completion_tokens → max_tokens → no token param
        #   3. The resolved param is remembered for the rest of this group so we
        #      never waste a retry on a known-bad param again.
        if not hasattr(cfg.ai, "_resolved_token_param"):
            # Seed from config if explicitly set, otherwise start with auto-detect
            _explicit = getattr(cfg.ai, "token_param", "auto")
            if _explicit == "auto":
                # Prefer max_completion_tokens for known newer OpenAI model families;
                # everything else starts with max_tokens and falls back if needed.
                cfg.ai._resolved_token_param = (
                    "max_completion_tokens"
                    if any(s in cfg.ai.model.lower()
                           for s in ("o1", "o3", "o4", "gpt-4o", "gpt-4.1"))
                    else "max_tokens"
                )
            else:
                cfg.ai._resolved_token_param = _explicit  # honour explicit override

        # Fallback chain: max_completion_tokens → max_tokens → none
        _TOKEN_FALLBACK = ["max_completion_tokens", "max_tokens", "none"]

        for _attempt in range(_max_retries):
            try:
                _tp = cfg.ai._resolved_token_param
                _extra = {} if _tp == "none" else {_tp: cfg.ai.max_tokens}
                response = ai.chat.completions.create(
                    model    = cfg.ai.model,
                    messages = messages,
                    tools    = openai_tools,
                    **_extra,
                )
                break  # success — exit retry loop
            except Exception as _exc:
                _exc_str = str(_exc)

                # ── Unsupported token parameter → try next in chain ──────────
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
                        continue   # retry immediately with new param (no sleep needed)
                    else:
                        # Exhausted all options — propagate
                        raise

                # ── Rate limit → exponential backoff ────────────────────────
                _is_rate_limit = (
                    "429" in _exc_str
                    or "rate"               in _exc_str.lower()
                    or "quota"              in _exc_str.lower()
                    or "resource_exhausted" in _exc_str.lower()
                )
                if _is_rate_limit and _attempt < _max_retries - 1:
                    _wait = (_parse_retry_delay(_exc_str) or
                             min(_default_wait * (2 ** _attempt), 120))
                    print(f"\n  ⏳  Rate limit hit — waiting {_wait}s before retry "
                          f"({_attempt + 1}/{_max_retries - 1})...", flush=True)
                    time.sleep(_wait)
                elif _is_rate_limit:
                    print_quota_exhausted(cfg.ai.model, _max_retries, cfg.ai.base_url)
                    raise
                else:
                    raise  # any other error → propagate immediately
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
            print(msg.content, end="", flush=True)
            full_text += msg.content

            # ✅ Extract RESULT lines in real-time (handles plain and **bold** markdown)
            for line in (msg.content or "").splitlines():
                # Normalise: strip markdown bold (**RESULT** → RESULT)
                stripped = line.strip().lstrip('*').lstrip()
                if stripped.startswith("RESULT"):
                    # Remove any remaining ** wrapping around the word RESULT
                    clean_line = re.sub(r'\*+RESULT\*+', 'RESULT', line)
                    try:
                        parts = [p.strip() for p in clean_line.split("|")]
                        tid = parts[1]

                        new_result = TestResult(
                            test_id     = tid,
                            description = parts[6] if len(parts) > 6 else "",
                            status      = parts[2],
                            reason      = parts[3],
                            request     = {},
                            response    = {},
                            api_name    = parts[4],
                            test_data   = parts[5],
                            test_case   = parts[6] if len(parts) > 6 else "",
                            actual      = parts[7] if len(parts) > 7 else "",
                        )

                        # 🔁 REPLACE if already exists
                        # 🔁 REPLACE if already exists
                        existing = next((r for r in group_results if r.test_id == tid), None)

                        if existing:
                            group_results[group_results.index(existing)] = new_result
                        else:
                            group_results.append(new_result)

                    except Exception:
                        pass


        # Detect completion signals:
        #   1. explicit [END OF PLAN] marker in AI output
        #   2. AI produced a JSON summary that matches collected results
        plan_ended = ("[END OF PLAN]" in full_text or
                      "end of plan"   in full_text.lower())

        # Track the best JSON block seen so far.
        # Trigger json_seen as soon as we have a solid JSON summary — we use
        # multiple signals to avoid waiting an extra iteration (which causes
        # models like DeepSeek to re-run tool calls):
        #   a) plan explicitly ended in AI output
        #   b) JSON count matches collected RESULT lines (complete summary)
        #   c) finish_reason is "stop" with no tool calls (AI is done)
        #   d) JSON count stable for 2+ iterations (fallback for all models)
        _latest_json = _parse_json_summary(full_text)
        _latest_json_count = len(_latest_json) if _latest_json else 0
        if _latest_json_count > 0:
            _finish_is_stop = (response.choices[0].finish_reason == "stop"
                               and not tool_calls)
            _json_matches_results = (len(group_results) > 0
                                     and _latest_json_count >= len(group_results))
            if _latest_json_count == _prev_json_count:
                _json_stable_iters += 1
            else:
                _json_stable_iters = 0
            _prev_json_count = _latest_json_count
            if (plan_ended
                    or _finish_is_stop
                    or _json_matches_results
                    or _json_stable_iters >= 2):
                json_seen = True

        # Track stale iterations (no new RESULT lines) to detect runaway loops
        if len(group_results) == last_result_count:
            stale_iterations += 1
        else:
            stale_iterations  = 0
            last_result_count = len(group_results)

        # Stop conditions:
        #   A) JSON summary seen (any of the triggers above)
        #   B) Plan ended + have results (belt-and-suspenders)
        #   C) No progress for 6 iterations after min warmup
        _early = iteration < _min_iter_before_exit
        _have_results = len(group_results) > 0
        done = (
            json_seen
            or (plan_ended and _have_results)
            or (not _early and stale_iterations >= 6)
        )

        if response.choices[0].finish_reason == "stop" and not tool_calls:
            if done:
                break
            # Only nudge if we genuinely haven't started yet (very early iterations)
            if iteration < 3:
                messages.append({
                    "role": "user",
                    "content": (
                        f"Execute ALL test steps for group '{group_name}'. "
                        f"Use MCP tools for every step. Do NOT stop until [END OF PLAN]."
                    )
                })
                continue
            break  # avoid re-running completed tests

        if not tool_calls:
            if done:
                break
            if iteration < 3:
                messages.append({
                    "role": "user",
                    "content": (
                        f"You haven't started the test steps for '{group_name}' yet. "
                        f"Begin executing all steps now using MCP tools."
                    )
                })
                continue
            break  # stop rather than re-trigger completed work

        # If we're already done (JSON summary confirmed), don't execute
        # any more tool calls — this prevents double-execution on models
        # like DeepSeek that speculatively batch tool calls.
        if done:
            break

        # Execute each tool call
        for tc in tool_calls:
            fn_name = tc.function.name
            try:    fn_args = json.loads(tc.function.arguments)
            except: fn_args = {}

            print(f"\n  > {fn_name}({json.dumps(fn_args, separators=(',', ':'))})")

            mcp_result  = await mcp_session.call_tool(fn_name, fn_args)
            result_text = "".join(
                c.text for c in mcp_result.content if hasattr(c, "text")
            )
            print(f"  < {result_text[:160]}{'...' if len(result_text)>160 else ''}")

            annotation      = _auto_extract_state(fn_name, result_text, memory)
            enriched_result = result_text + annotation if annotation else result_text

            messages.append({
                "role":         "tool",
                "tool_call_id": tc.id,
                "content":      enriched_result,
            })

        # Refresh system prompt every 8 iterations to keep context manageable
        if iteration % 8 == 0:
            messages[0]["content"] = context.system_prompt(
                goal=(f"Continue '{group_name}' — check state ledger for IDs. "
                      f"Keep going until [END OF PLAN]." + auth_note)
            )

    if iteration >= max_iter:
        print(f"\n⚠️ Max iterations reached for group '{group_name}' — forcing exit")
    # ── Reconcile: JSON summary is always authoritative when available ──────────
    # The AI emits RESULT lines AND a final JSON block. The JSON block is the
    # definitive record — it includes tests the AI may have reported before
    # emitting a RESULT line (e.g. T01 from an early partial summary).
    # We always prefer the LARGEST JSON block seen; fall back to RESULT lines only
    # if no JSON block was produced at all.
    json_results = _parse_json_summary(full_text)

    def _make_result(r: dict) -> TestResult:
        return TestResult(
            test_id     = r.get("test_id", "?"),
            description = r.get("description", ""),
            status      = r.get("status", "FAIL"),
            reason      = r.get("reason", ""),
            request     = {},
            response    = {},
            api_name    = r.get("api_name", "").strip(),
            test_data   = r.get("test_data", "").strip(),
            test_case   = r.get("test_case", "").strip(),
            actual      = r.get("actual", "").strip(),
        )

    if json_results:
        # JSON summary wins — it is the complete, deduplicated final record
        if len(json_results) >= len(group_results):
            print("ℹ️ Using JSON summary (authoritative)")
            group_results = [_make_result(r) for r in json_results]
        else:
            # JSON is smaller than RESULT lines — merge: keep JSON entries but
            # fill in any RESULT-line entries the JSON missed
            json_ids = {r.get("test_id") for r in json_results}
            merged   = [_make_result(r) for r in json_results]
            for r in group_results:
                if r.test_id not in json_ids:
                    merged.append(r)
            merged.sort(key=lambda r: r.test_id)
            group_results = merged
            print(f"ℹ️ Merged JSON ({len(json_results)}) + RESULT lines → {len(group_results)} total")
    elif group_results:
        print("⚠️ No JSON summary — using collected RESULT lines")
    else:
        print("❌ No results found — but NOT failing run")
    

    g_pass = sum(1 for r in group_results if r.status == "PASS")
    g_fail = sum(1 for r in group_results if r.status == "FAIL")
    g_skip = sum(1 for r in group_results if r.status == "SKIP")
    print(f"\n  ✔ '{group_name}' complete  "
          f"✅ {g_pass}  ❌ {g_fail}  ⚠️ {g_skip}  "
          f"({iteration} iterations used / {max_iter} max)")

    return group_results


# ──────────────────────────────────────────────────────────────────────────────
# Main entry point
# ──────────────────────────────────────────────────────────────────────────────
async def run(single_test: str = None, config_path: str = None,
              agent_instructions: str = None):
    cfg = load_config(config_path) if config_path else load_config()

    target     = cfg.target.base_url
    spec_path  = cfg.target.spec_path
    report_dir = cfg.target.report_dir

    # Resolve display name
    import os as _os, re as _re
    _n = cfg.target.application_name.strip()
    if not _n:
        _m = _re.search(r'https?://([^/:]+)', target)
        _n = _m.group(1) if _m else ""
    if not _n:
        _n = _os.path.basename(_os.path.dirname(_os.path.abspath(__file__)))
    app_name = _n

    print("\n" + "=" * 64)
    print("  proj8 — Generic Agentic API Tester  v5.0")
    print_summary(cfg)
    mode_label = (f"SINGLE → {single_test}" if single_test
                  else "FULL SUITE (group-by-group — Python-controlled)")
    print(f"  Mode    : {mode_label}")
    print(f"  Started : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 64 + "\n")

    # ── Connectivity ──────────────────────────────────────────────────────────
    print(f"[0/4] Checking connectivity to {target}...")
    try:
        _r = httpx.get(f"{target}/docs", timeout=5, follow_redirects=True,
                       verify=cfg.ai.verify_ssl)
        print(f"      Target reachable (HTTP {_r.status_code})\n")
    except Exception as e:
        print(f"\n  ERROR: Cannot reach target: {target}\n  {e}\n")
        return

    # ── Auth ──────────────────────────────────────────────────────────────────
    bearer_token = None
    if cfg.auth.type != "none":
        print("[Auth] Acquiring credentials...")
        bearer_token = acquire_token(target, cfg.auth)
        if not bearer_token:
            print("[Auth] WARNING: no credentials — protected routes may return 401")
        print()

    # ── RAG ───────────────────────────────────────────────────────────────────
    print("[1/4] Loading API spec...")
    loader = SpecLoader(target)
    try:
        loader.load(spec_path)
        print(f"      Indexed {len(loader.store.chunks)} chunks.")
    except Exception as e:
        print(f"      WARNING: {e}")

    print("[2/4] Initialising context + memory...")
    memory  = TestMemory()

    # ── Per-application persistent memory ────────────────────────────────────
    # Load (or create) the application memory from disk.  This gives us
    # enum values, ID formats, field aliases etc. learned from previous runs.
    app_mem = AppMemory.load(
        config_dir = cfg.config_dir,
        app_name   = app_name,
        loader     = loader,
    )

    context = ContextEngine(loader, memory, app_mem)

    # ── Parse user instructions ───────────────────────────────────────────────
    requested_count, instruction_vars, detected_endpoint = parse_instructions(
        agent_instructions, loader=loader, app_mem=app_mem
    )
    if not single_test and detected_endpoint:
        single_test = detected_endpoint
        print(f"      Auto-routing to single test: {single_test}")

    # Enrich instruction_vars with persisted app knowledge
    # (enum hints, ID formats, field aliases, server-generated fields etc.)
    instruction_vars = app_mem.enrich_instruction_vars(instruction_vars)

    ts = int(time.time())

    # ── MCP server setup ──────────────────────────────────────────────────────
    mcp_env = {**os.environ, "BASE_URL": target, "SPEC_PATH": spec_path}
    if bearer_token:
        mcp_env["BEARER_TOKEN"] = bearer_token

    server_params = StdioServerParameters(
        command=sys.executable, args=[MCP_SERVER], env=mcp_env,
    )

    print("[3/4] Building test plan(s)...")

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as mcp_session:
            await mcp_session.initialize()
            tools_result = await mcp_session.list_tools()
            mcp_tools    = tools_result.tools
            print(f"[4/4] MCP ready — {len(mcp_tools)} tools: "
                  f"{[t.name for t in mcp_tools]}\n")
            openai_tools = mcp_to_openai_tools(mcp_tools)
            ai           = make_ai_client(cfg)

            # ── SINGLE ENDPOINT ───────────────────────────────────────────────
            if single_test:
                plan_text = build_single_test(
                    single_test, loader,
                    requested_count=requested_count,
                    instruction_vars=instruction_vars,
                    agent_instructions=agent_instructions   # ✅ REQUIRED
                )
                if agent_instructions:
                    nl    = "\n"
                    items = nl.join("  * " + l.strip()
                                    for l in agent_instructions.strip().splitlines()
                                    if l.strip())
                    plan_text = (
                        "=" * 56 + nl
                        + "MANDATORY INSTRUCTIONS:\n" + items + nl
                        + "=" * 56 + nl + nl
                        + plan_text
                    )
                print(f"      Plan: {len(plan_text.splitlines())} lines\n")

                results = await run_group(
                    group_name        = single_test,
                    plan_text         = plan_text,
                    mcp_session       = mcp_session,
                    openai_tools      = openai_tools,
                    ai                = ai,
                    cfg               = cfg,
                    context           = context,
                    memory            = memory,
                    bearer_token      = bearer_token,
                    agent_instructions= agent_instructions,
                    group_index       = 1,
                    total_groups      = 1,
                )
                # Learn from results
                app_mem.observe_results(results, loader)
                memory.results = results

            # ── FULL SUITE — group by group ───────────────────────────────────
            else:
                endpoints = loader.all_endpoints()
                if not endpoints:
                    print("      ERROR: No endpoints found in spec.")
                    return

                groups    = _group_endpoints(endpoints)
                auth_keys = [k for k in groups if _is_auth_group(k, groups[k])]
                rest_keys = [k for k in groups if k not in auth_keys]

                # Execution order: auth first (if enabled), then everything else
                run_order = []
                if auth_keys:
                    if cfg.auth.run_auth_tests:
                        run_order.extend(auth_keys)
                    else:
                        print(f"      Auth SKIPPED (run_auth_tests=false): {auth_keys}")
                run_order.extend(rest_keys)

                total_groups = len(run_order)
                print(f"      Groups to execute : {total_groups}")
                for i, gn in enumerate(run_order, 1):
                    ep_count = len(groups[gn])
                    print(f"        {i}. {gn}  ({ep_count} endpoint{'s' if ep_count>1 else ''})")
                print(f"      Max iterations/group : {cfg.ai.max_iter}")
                print(f"      Max tokens/call      : {cfg.ai.max_tokens}\n")

                all_results:  list[TestResult] = []
                shared_state: dict             = {}
                counter_start = 1

                for idx, gname in enumerate(run_order, 1):
                    plan_text, next_counter = build_group_plan(
                        group_name      = gname,
                        eps             = groups[gname],
                        loader          = loader,
                        ts              = ts,
                        counter_start   = counter_start,
                        run_auth_tests  = cfg.auth.run_auth_tests,
                        requested_count = requested_count,
                        instruction_vars= instruction_vars,
                        shared_state    = shared_state,
                        agent_instructions = agent_instructions
                    )

                    group_results = await run_group(
                        group_name        = gname,
                        plan_text         = plan_text,
                        mcp_session       = mcp_session,
                        openai_tools      = openai_tools,
                        ai                = ai,
                        cfg               = cfg,
                        context           = context,
                        memory            = memory,
                        bearer_token      = bearer_token,
                        agent_instructions= agent_instructions,
                        group_index       = idx,
                        total_groups      = total_groups,
                    )
                    all_results.extend(group_results)

                    # ── Advance counter_start from actual results, not planned steps ──
                    # If the AI executed fewer steps than planned, using next_counter
                    # (the planned end) would create gaps like T11 → T17.
                    # Instead, derive the next counter from the highest test ID
                    # actually returned — so the next group continues sequentially.
                    if group_results:
                        def _tid_num(r):
                            try: return int(r.test_id.lstrip('T'))
                            except: return 0
                        actual_max = max(_tid_num(r) for r in group_results)
                        # Use whichever is higher: actual max + 1, or next_counter
                        # (next_counter ensures we never go backwards if AI ran more
                        # steps than expected)
                        counter_start = max(actual_max + 1, next_counter)
                    else:
                        counter_start = next_counter

                    # Learn from this group's results
                    app_mem.observe_results(group_results, loader)

                    # Pass discovered IDs to the next group
                    shared_state.update(memory.state)

                    # Running progress banner
                    done_p = sum(1 for r in all_results if r.status == "PASS")
                    done_f = sum(1 for r in all_results if r.status == "FAIL")
                    done_s = sum(1 for r in all_results if r.status == "SKIP")
                    print(f"\n  📊  {idx}/{total_groups} groups done  |  "
                          f"{len(all_results)} tests total  "
                          f"✅ {done_p}  ❌ {done_f}  ⚠️ {done_s}")

                memory.results = all_results

    # ── Save application memory ───────────────────────────────────────────────
    app_mem.save()
    app_mem.close()

    # ── Final report ──────────────────────────────────────────────────────────
    memory.print_summary()
    if memory.results:
        ReportWriter.save(memory, target, report_dir, app_name=app_name)


# ── CLI ────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    p = argparse.ArgumentParser(
        description="proj8 — Generic Agentic API Tester v5.0",
        epilog="All settings read from config.json.",
    )
    p.add_argument("--test",         default=None,
                   help='Single endpoint e.g. "POST /api/phones"')
    p.add_argument("--config",       default=None,
                   help="Path to config.json")
    p.add_argument("--instructions", default=None,
                   help='Extra instructions e.g. "Only Apple, price 500-800"')
    args = p.parse_args()

    asyncio.run(run(
        single_test        = args.test,
        config_path        = args.config,
        agent_instructions = args.instructions,
    ))
