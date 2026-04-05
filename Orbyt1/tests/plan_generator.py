"""
proj8/tests/plan_generator.py
Generates a complete, explicit, ordered test plan from the OpenAPI spec.
Groups endpoints by top-level path prefix (/auth, /api/phones etc).
DELETE SINGLE and DELETE ALL are excluded from the full suite —
test data stays visible in the app after a run.
"""

from __future__ import annotations
import json, random, string, time, re as _re
from typing import Any
from rag.spec_loader import SpecLoader, Chunk


# ── Fake data factory ─────────────────────────────────────────────────────────

def _fake_value(field_name: str, index: int = 1, ts: int = None,
                instruction_vars: dict = None) -> Any:
    """
    Generate a fake value for a field.
    Applies instruction_vars constraints generically — works for ANY application.
    Uses semantic field name matching to apply the right constraint.
    """
    ts    = ts or int(time.time())
    fn    = field_name.lower()
    ivars = instruction_vars or {}

    # ── field_overrides: explicit "update X to Y" from instruction ──────────
    field_overrides = ivars.get("field_overrides", {})
    for override_key, override_val in field_overrides.items():
        if override_key in fn or fn in override_key:
            return override_val

    def matches(*keywords):
        return any(kw in fn for kw in keywords)

    def _rand(k=4):
        return "".join(random.choices(string.ascii_uppercase + string.digits, k=k))

    # ── Telecom-specific fields ───────────────────────────────────────────────
    if matches("product_id"):
        return "fibre-1g"

    if matches("bpn_number", "bpn"):
        return f"BPN{100000 + index:06d}"

    if matches("ssn"):
        return "150390-1234"

    if matches("effective_from"):
        import datetime
        return datetime.date.today().isoformat()

    if matches("effective_to"):
        return None

    if matches("config") and not matches("config_type"):
        return {
            "ont": "Nokia XS-010X-Q",
            "mml": f"MML-FI-{100000 + index:06d}",
            "static_ip": False,
            "ipv6": True
        }

    if matches("customer") and not matches("customer_id", "customer_name"):
        return {
            "ssn": "150390-1234",
            "name": f"Test Customer {index}",
            "bpn_number": f"BPN{100000 + index:06d}",
            "address": f"Mannerheimintie {index}, 00100 Helsinki",
            "email": f"customer{index}@test.fi",
            "phone": f"+35840{1000000 + index}"
        }

    if matches("ont", "cpe", "router"):
        return "Nokia XS-010X-Q"

    if matches("mml"):
        return f"MML-FI-{100000 + index:06d}"

    if matches("msisdn"):
        return f"+35840{1000000 + index}"

    if matches("icc_id", "iccid"):
        return f"8935801{1000000000 + index:010d}"

    if matches("imsi"):
        return f"24402{1000000000 + index:010d}"

    if matches("vlan"):
        return f"{100 + index}"

    if matches("olt_port"):
        return f"HKI-OLT-01-PON-{index:02d}"

    if matches("node_id"):
        return f"HKI-N-{index:03d}"

    if matches("apn"):
        return "internet"

    if matches("account_email"):
        return f"customer{index}@test.fi"

    # ── ID / Serial / Code / Number fields ────────────────────────────────────
    if matches("serial","sim","msisdn","imei","iccid","ref_no","ref_num",
               "conn_id","sub_id","subs_id","cust_id","service_code",
               "subscription_id","connection_id","customer_id") or \
       (matches("code","number","num","id","no") and
        not matches("phone","postal","zip","pin","otp","speed","amount","fee")):
        rnd = _rand(4)
        if "range_id_fields" in ivars:
            lo, hi = ivars["range_id_fields"]
            num = min(lo + (index - 1) * max(1, (hi - lo) // 10), hi)
            return f"{num:04d}-{rnd}"
        return f"SN-{ts % 100000}-{index:02d}-{rnd}"

    # ── Numeric / Amount / Price / Fee fields ─────────────────────────────────
    if matches("price","amount","fee","cost","charge","rate","tariff",
               "spend","value","speed","mbps","bandwidth"):
        if "range_numeric_fields" in ivars:
            lo, hi = ivars["range_numeric_fields"]
            step = max(0.01, (hi - lo) / max(9, 1))
            return round(lo + (index - 1) * step, 2)
        for k, v in ivars.items():
            if k.startswith("fixed_") and any(
                    w in k for w in ["price","amount","fee","cost","charge","rate"]):
                return v
        return round(9.99 + index * 10, 2)

    # ── Duration / Days / Period fields ───────────────────────────────────────
    if matches("day","days","duration","validity","period","month","year",
               "qty","count","quantity","age","limit"):
        if "range_duration_fields" in ivars:
            lo, hi = ivars["range_duration_fields"]
            return min(lo + (index - 1) * max(1, (hi - lo) // 10), hi)
        return [7, 14, 30, 60, 90, 180, 365][index % 7]

    # ── Name / Make / Brand / Type / Category / Plan fields ──────────────────
    if matches("make","brand"):
        if "filter_string" in ivars:
            return ivars["filter_string"]
        return ["Apple","Samsung","Google","OnePlus","Sony"][(index-1) % 5]

    if matches("plan","service_name","category","type","product","tier","class","level"):
        if "filter_string" in ivars:
            return ivars["filter_string"]
        return ["Basic","Standard","Premium","Enterprise","Starter"][(index-1) % 5]

    # ── Model / Variant / Version fields ─────────────────────────────────────
    if matches("model","variant","edition","spec"):
        filter_val = ivars.get("filter_string","")
        if filter_val:
            return f"{filter_val} Model {index}"
        return ["iPhone 15 Pro","Galaxy S24","Pixel 8","Nord 3","Xperia 1"][(index-1) % 5]

    if matches("version"):
        return f"v{index}.0"

    # ── Status fields ─────────────────────────────────────────────────────────
    if fn == "status":
        return "active"

    # ── Image / Photo / Media fields ─────────────────────────────────────────
    if matches("image","photo","media","thumbnail","avatar","logo","icon"):
        return "auto"

    # ── Boolean / Flag fields ─────────────────────────────────────────────────
    if matches("clear","enabled","flag","is_","has_"):
        return False

    # ── Auth / User fields ────────────────────────────────────────────────────
    if matches("username","user_name","login","user"):
        return f"qabot_user_{index}"
    if matches("password","pass","secret","pin","otp"):
        return "QABot_Pass_123!"
    if matches("email","mail"):
        return f"qabot{index}@test.example"

    # ── Address / Location fields ─────────────────────────────────────────────
    if matches("address","street","city","location","region","zone"):
        return f"Mannerheimintie {index}, 00100 Helsinki"

    # ── Date / Time fields ────────────────────────────────────────────────────
    if matches("date","time","start","end","expir","activat"):
        import datetime
        d = datetime.date.today()
        return (d + datetime.timedelta(days=index * 30)).isoformat()

    # ── Notes / Description / Comment fields ─────────────────────────────────
    if matches("description","note","comment","remark","detail","info"):
        return f"Test {field_name} value {index}"

    # ── Default — generic string ──────────────────────────────────────────────
    return f"test_{field_name}_{index}"


def _slugify(method: str, path: str) -> str:
    slug = _re.sub(r"[{}]", "", path)
    slug = _re.sub(r"[^a-z0-9]+", "_", slug.lower()).strip("_")
    return f"{method.lower()}_{slug}"


# ── Group endpoints by top-level path prefix ──────────────────────────────────

def _group_endpoints(endpoints: list[Chunk]) -> dict[str, list[Chunk]]:
    groups: dict[str, list[Chunk]] = {}
    for ep in endpoints:
        path  = ep.raw["path"]
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and not parts[1].startswith("{"):
            key = f"{parts[0]}/{parts[1]}"
        else:
            key = parts[0] if parts else "root"
        groups.setdefault(key, []).append(ep)
    for key in groups:
        groups[key].sort(key=lambda e: (
            {"post": 0, "get": 1, "put": 2, "patch": 3, "delete": 4}.get(e.raw["method"], 5),
            "{" in e.raw["path"]
        ))
    return groups


# ── Plan generator ────────────────────────────────────────────────────────────

class TestPlanGenerator:
    def __init__(self, spec_loader: SpecLoader, run_auth_tests: bool = True):
        self.spec           = spec_loader
        self.run_auth_tests = run_auth_tests

    def generate(self, requested_count: int = None,
                 instruction_vars: dict = None) -> str:
        endpoints = self.spec.all_endpoints()
        if not endpoints:
            return (
                "No endpoints found in spec.\n"
                "Run health_check tool to verify the API is running."
            )

        ts     = int(time.time())
        groups = _group_endpoints(endpoints)

        auth_status = "ENABLED" if self.run_auth_tests else "SKIPPED (run_auth_tests=false in config)"

        lines  = [
            f"# FULL TEST SUITE — run_ts={ts}",
            f"# Total endpoint groups: {len(groups)}",
            f"# Auth tests          : {auth_status}",
            f"# CRITICAL: Use ONLY the serial numbers given — do NOT invent your own.",
            f"# CRITICAL: After each CREATE, read the id/order_ref FROM THE RESPONSE and store it.",
            f"# CRITICAL: Use that stored id for all subsequent GET/PUT/PATCH/DELETE calls.",
            f"# NEVER use hardcoded IDs like 1 or 2 — always use the ID from the CREATE response.",
            f"# TELECOM RULES:",
            f"#   product_id must be a real ID from GET /api/products/ids",
            f"#   bpn_number must be BPN + 6 digits e.g. BPN123456",
            f"#   effective_from and effective_to must be YYYY-MM-DD dates e.g. 2025-01-01",
            f"#   status must be the string 'active' or 'inactive' — never true/false",
            f"#   config and customer must be JSON objects {{}} — never plain strings",
            "",
            "Execute ALL steps below in order.",
            "Use MCP tools for every API call — never call URLs directly.",
            "For any field named 'phone_image' or containing 'image', pass value 'auto'.",
            "Report: RESULT | T<NN> | PASS/FAIL/SKIP | reason | METHOD /path | key=value,...",
            "",
        ]

        counter = [1]

        # ── Health check (always runs) ─────────────────────────────────────────
        t = f"T{counter[0]:02d}"; counter[0] += 1
        lines += [
            f"[{t}] HEALTH CHECK",
            f"  tool   : health_check",
            f"  expect : status == 'ok' and HTTP 200",
            "",
        ]

        # ── Each resource group ───────────────────────────────────────────────
        for group_name, eps in groups.items():
            lines += [
                f"{'─' * 60}",
                f"# GROUP: {group_name.upper()}",
                f"{'─' * 60}",
                "",
            ]
            self._write_group(group_name, eps, lines, counter, ts,
                               requested_count=requested_count,
                               instruction_vars=instruction_vars or {})

        lines += [
            "",
            "=" * 60,
            "REPORTING FORMAT (use after EVERY tool call):",
            "  RESULT | T<NN> | PASS/FAIL/SKIP | reason | METHOD /path | key=value,... | test_case | actual_response",
            "",
            "After ALL steps are complete, output ONLY a single JSON block:",
            '  {"results": [{"test_id":"T01","description":"...","status":"PASS","reason":"...","api_name":"METHOD /path","test_data":"...","test_case":"...","actual":"..."},...]}',
            "",
            "[END OF PLAN]",
        ]
        return "\n".join(lines)

    # ── Auth group ────────────────────────────────────────────────────────────

    def _write_auth_group(self, group_name: str, eps: list[Chunk],
                          lines: list, counter: list, ts: int,
                          requested_count: int = None, instruction_vars: dict = None):
        instruction_vars = instruction_vars or {}
        step_budget = requested_count if requested_count else 999
        steps_used  = [0]

        def tid():
            if steps_used[0] >= step_budget:
                return None
            steps_used[0] += 1
            t = f"T{counter[0]:02d}"; counter[0] += 1
            return t

        register_ep = next((e for e in eps if "register" in e.raw["path"].lower()), None)
        login_ep    = next((e for e in eps if "login"    in e.raw["path"].lower()), None)
        me_ep       = next((e for e in eps if "me"       in e.raw["path"].lower()
                            and e.raw["method"] == "get"), None)

        username = "testuser_proj8"
        password = "TestPass123!"

        if register_ep:
            t = tid()
            if t:
                reg_body = '{' + f'"username": "{username}", "password": "{password}"' + '}'
                lines += [
                    f"[{t}] REGISTER user",
                    f"  tool   : {_slugify(register_ep.raw['method'], register_ep.raw['path'])}",
                    f"  body   : {reg_body}",
                    f"  expect : HTTP 201 (new) OR HTTP 409 (exists — both are PASS)",
                    f"  note   : 409 here is NOT a failure",
                    "",
                ]

        if login_ep:
            t = tid()
            if t:
                lines += [
                    f"[{t}] LOGIN with valid credentials",
                    f"  tool   : {_slugify(login_ep.raw['method'], login_ep.raw['path'])}",
                    f"  body   : username={username} password={password} (form data)",
                    f"  expect : HTTP 200 and access_token in response",
                    "",
                ]

        if login_ep:
            t = tid()
            if t:
                lines += [
                    f"[{t}] LOGIN with wrong password — expect 401",
                    f"  tool   : {_slugify(login_ep.raw['method'], login_ep.raw['path'])}",
                    f"  body   : username={username} password=WrongPassword999",
                    f"  expect : HTTP 401 or HTTP 400",
                    "",
                ]

        if me_ep:
            t = tid()
            if t:
                lines += [
                    f"[{t}] GET current user (me)",
                    f"  tool   : {_slugify(me_ep.raw['method'], me_ep.raw['path'])}",
                    f"  expect : HTTP 200 and username in response",
                    "",
                ]

    # ── Special group handlers ────────────────────────────────────────────────

    def _write_products_group(self, eps: list[Chunk], lines: list,
                              counter: list) -> None:
        """Read-only product catalog — LIST, IDS, GET valid, GET invalid."""
        def tid():
            t = f"T{counter[0]:02d}"; counter[0] += 1; return t

        list_ep = next((e for e in eps if e.raw["method"] == "get"
                        and "{" not in e.raw["path"]
                        and "ids" not in e.raw["path"]), None)
        ids_ep  = next((e for e in eps if "ids" in e.raw["path"]), None)
        get_ep  = next((e for e in eps if e.raw["method"] == "get"
                        and "{" in e.raw["path"]), None)

        if list_ep:
            t = tid()
            lines += [
                f"[{t}] LIST all products",
                f"  tool   : {_slugify(list_ep.raw['method'], list_ep.raw['path'])}",
                f"  expect : HTTP 200, JSON array of products each with active_price",
                "",
            ]

        if list_ep:
            t = tid()
            lines += [
                f"[{t}] LIST products filtered by category=fibre",
                f"  tool   : {_slugify(list_ep.raw['method'], list_ep.raw['path'])}",
                f"  params : category=fibre",
                f"  expect : HTTP 200, all returned products have category_key=fibre",
                "",
            ]

        if ids_ep:
            t = tid()
            lines += [
                f"[{t}] GET all valid product IDs",
                f"  tool   : {_slugify(ids_ep.raw['method'], ids_ep.raw['path'])}",
                f"  expect : HTTP 200, product_ids is a non-empty array of strings",
                f"  IMPORTANT: Store the first product_id from the response as VALID_PRODUCT_ID.",
                f"  This will be used in pricing, orders and availability tests.",
                "",
            ]

        if get_ep:
            t = tid()
            lines += [
                f"[{t}] GET single product by valid ID",
                f"  tool   : {_slugify(get_ep.raw['method'], get_ep.raw['path'])}",
                f"  param  : product_id = fibre-1g",
                f"  expect : HTTP 200, id == 'fibre-1g' in response",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] GET single product by invalid ID — expect 404",
                f"  tool   : {_slugify(get_ep.raw['method'], get_ep.raw['path'])}",
                f"  param  : product_id = nonexistent-product-xyz",
                f"  expect : HTTP 404",
                "",
            ]

    def _write_pricing_group(self, eps: list[Chunk], lines: list,
                             counter: list, ts: int) -> None:
        """Pricing CRUD — LIST, CREATE x2, GET by product, UPDATE, DELETE."""
        def tid():
            t = f"T{counter[0]:02d}"; counter[0] += 1; return t

        list_ep   = next((e for e in eps if e.raw["method"] == "get"
                          and "{" not in e.raw["path"]), None)
        create_ep = next((e for e in eps if e.raw["method"] == "post"), None)
        update_ep = next((e for e in eps if e.raw["method"] == "put"), None)
        del_ep    = next((e for e in eps if e.raw["method"] == "delete"), None)

        import datetime
        today = datetime.date.today().isoformat()

        pricing_records = [
            {
                "product_id": "fibre-1g",
                "version": f"v{ts % 100}.0",
                "price": 44.90,
                "effective_from": today,
                "effective_to": None,
                "status": "active",
                "notes": "Test price entry 1"
            },
            {
                "product_id": "mob-5g-unlimited",
                "version": f"v{ts % 100}.1",
                "price": 39.90,
                "effective_from": today,
                "effective_to": None,
                "status": "active",
                "notes": "Test price entry 2"
            },
        ]

        if list_ep:
            t = tid()
            lines += [
                f"[{t}] LIST all pricing entries",
                f"  tool   : {_slugify(list_ep.raw['method'], list_ep.raw['path'])}",
                f"  expect : HTTP 200, JSON array",
                "",
            ]

        if list_ep:
            t = tid()
            lines += [
                f"[{t}] LIST pricing filtered by product_id=fibre-1g",
                f"  tool   : {_slugify(list_ep.raw['method'], list_ep.raw['path'])}",
                f"  params : product_id=fibre-1g",
                f"  expect : HTTP 200, all entries have product_id=fibre-1g",
                "",
            ]

        if create_ep:
            for i, rec in enumerate(pricing_records):
                t = tid()
                lines += [
                    f"[{t}] CREATE pricing entry #{i+1}",
                    f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                    f"  body   : {json.dumps(rec)}",
                    f"  expect : HTTP 201, id present in response",
                    f"  IMPORTANT: Store the id from the response as CREATED_PRICING_{i+1}.",
                    "",
                ]

        if create_ep:
            t = tid()
            lines += [
                f"[{t}] CREATE pricing with invalid product_id — expect 404",
                f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                f"  body   : {json.dumps({**pricing_records[0], 'product_id': 'nonexistent-xyz'})}",
                f"  expect : HTTP 404, detail mentions valid product IDs",
                "",
            ]

        if create_ep:
            t = tid()
            lines += [
                f"[{t}] CREATE pricing with invalid date format — expect 422",
                f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                f"  body   : {json.dumps({**pricing_records[0], 'effective_from': 'not-a-date', 'version': 'v99.0'})}",
                f"  expect : HTTP 422, validation error about date format",
                "",
            ]

        if create_ep:
            t = tid()
            lines += [
                f"[{t}] CREATE pricing with invalid status — expect 422",
                f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                f"  body   : {json.dumps({**pricing_records[0], 'status': 'false', 'version': 'v98.0'})}",
                f"  expect : HTTP 422, validation error about status must be active or inactive",
                "",
            ]

        if update_ep:
            t = tid()
            updated = {**pricing_records[0], "price": 49.90, "notes": "Updated price", "version": f"v{ts % 100}.2"}
            lines += [
                f"[{t}] UPDATE pricing entry",
                f"  tool   : {_slugify(update_ep.raw['method'], update_ep.raw['path'])}",
                f"  param  : pricing_id = CREATED_PRICING_1  (use actual ID from CREATE response)",
                f"  body   : {json.dumps(updated)}",
                f"  expect : HTTP 200, price == 49.90 in response",
                "",
            ]

        if update_ep:
            t = tid()
            lines += [
                f"[{t}] UPDATE non-existent pricing entry — expect 404",
                f"  tool   : {_slugify(update_ep.raw['method'], update_ep.raw['path'])}",
                f"  param  : pricing_id = 999999",
                f"  body   : {json.dumps(pricing_records[0])}",
                f"  expect : HTTP 404",
                "",
            ]

        if del_ep:
            t = tid()
            lines += [
                f"[{t}] DELETE pricing entry",
                f"  tool   : {_slugify(del_ep.raw['method'], del_ep.raw['path'])}",
                f"  param  : pricing_id = CREATED_PRICING_2  (use actual ID from CREATE response)",
                f"  expect : HTTP 200, deleted == CREATED_PRICING_2",
                "",
            ]

        if del_ep:
            t = tid()
            lines += [
                f"[{t}] DELETE non-existent pricing entry — expect 404",
                f"  tool   : {_slugify(del_ep.raw['method'], del_ep.raw['path'])}",
                f"  param  : pricing_id = 999999",
                f"  expect : HTTP 404",
                "",
            ]

    def _write_customers_group(self, eps: list[Chunk], lines: list,
                               counter: list, ts: int) -> None:
        """Customers — LIST, CREATE x2, GET valid, GET invalid."""
        def tid():
            t = f"T{counter[0]:02d}"; counter[0] += 1; return t

        list_ep   = next((e for e in eps if e.raw["method"] == "get"
                          and "{" not in e.raw["path"]), None)
        create_ep = next((e for e in eps if e.raw["method"] == "post"), None)
        get_ep    = next((e for e in eps if e.raw["method"] == "get"
                          and "{" in e.raw["path"]), None)

        customers = [
            {
                "ssn": "150390-1234",
                "name": f"Test Customer {ts % 1000}",
                "bpn_number": f"BPN{100000 + ts % 900000:06d}",
                "address": "Mannerheimintie 12, 00100 Helsinki",
                "email": f"customer{ts % 10000}@test.fi",
                "phone": "+358401234567"
            },
            {
                "ssn": None,
                "name": f"Prepaid Customer {ts % 1000}",
                "bpn_number": f"BPN{200000 + ts % 800000:06d}",
                "address": None,
                "email": None,
                "phone": None
            },
        ]

        if list_ep:
            t = tid()
            lines += [
                f"[{t}] LIST all customers",
                f"  tool   : {_slugify(list_ep.raw['method'], list_ep.raw['path'])}",
                f"  expect : HTTP 200, JSON array",
                "",
            ]

        if create_ep:
            for i, cust in enumerate(customers):
                t = tid()
                lines += [
                    f"[{t}] CREATE customer #{i+1}",
                    f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                    f"  body   : {json.dumps(cust)}",
                    f"  expect : HTTP 201, id present in response",
                    f"  IMPORTANT: Store the id from response as CREATED_CUSTOMER_{i+1}.",
                    "",
                ]

        if create_ep:
            t = tid()
            lines += [
                f"[{t}] UPSERT customer — same BPN as customer #1 (update)",
                f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                f"  body   : {json.dumps({**customers[0], 'name': 'Updated Name', 'email': 'updated@test.fi'})}",
                f"  expect : HTTP 201, name == 'Updated Name' in response",
                "",
            ]

        if get_ep:
            t = tid()
            lines += [
                f"[{t}] GET customer by valid ID",
                f"  tool   : {_slugify(get_ep.raw['method'], get_ep.raw['path'])}",
                f"  param  : customer_id = CREATED_CUSTOMER_1  (use actual ID from CREATE response)",
                f"  expect : HTTP 200, correct customer returned",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] GET customer by invalid ID — expect 404",
                f"  tool   : {_slugify(get_ep.raw['method'], get_ep.raw['path'])}",
                f"  param  : customer_id = 999999",
                f"  expect : HTTP 404",
                "",
            ]

        if list_ep:
            t = tid()
            bpn = customers[0]["bpn_number"]
            lines += [
                f"[{t}] SEARCH customers by BPN",
                f"  tool   : {_slugify(list_ep.raw['method'], list_ep.raw['path'])}",
                f"  params : q={bpn}",
                f"  expect : HTTP 200, result contains customer with bpn_number={bpn}",
                "",
            ]

    def _write_availability_group(self, eps: list[Chunk], lines: list,
                                  counter: list) -> None:
        """Availability — check valid address and empty address."""
        def tid():
            t = f"T{counter[0]:02d}"; counter[0] += 1; return t

        avail_ep = next((e for e in eps if e.raw["method"] == "get"), None)
        if not avail_ep:
            return

        t = tid()
        lines += [
            f"[{t}] CHECK availability at a valid Finnish address",
            f"  tool   : {_slugify(avail_ep.raw['method'], avail_ep.raw['path'])}",
            f"  params : address=Mannerheimintie 12, 00100 Helsinki",
            f"  expect : HTTP 200, available == true, service_types is a non-empty array",
            "",
        ]
        t = tid()
        lines += [
            f"[{t}] CHECK availability at another address",
            f"  tool   : {_slugify(avail_ep.raw['method'], avail_ep.raw['path'])}",
            f"  params : address=Aleksanterinkatu 52, 00100 Helsinki",
            f"  expect : HTTP 200, available == true, node_id is present",
            "",
        ]
        t = tid()
        lines += [
            f"[{t}] CHECK availability — missing address param",
            f"  tool   : {_slugify(avail_ep.raw['method'], avail_ep.raw['path'])}",
            f"  params : (no address param)",
            f"  expect : HTTP 422, validation error",
            "",
        ]

    def _write_orders_group(self, eps: list[Chunk], lines: list,
                            counter: list, ts: int) -> None:
        """Orders — LIST, CREATE x4 (fibre/mobile/prepaid/streaming), GET, PATCH status."""
        def tid():
            t = f"T{counter[0]:02d}"; counter[0] += 1; return t

        import datetime
        list_ep   = next((e for e in eps if e.raw["method"] == "get"
                          and "{" not in e.raw["path"]), None)
        create_ep = next((e for e in eps if e.raw["method"] == "post"
                          and "{" not in e.raw["path"]), None)
        get_ep    = next((e for e in eps if e.raw["method"] == "get"
                          and "{" in e.raw["path"]
                          and "status" not in e.raw["path"]), None)
        patch_ep  = next((e for e in eps if e.raw["method"] == "patch"), None)

        bpn_base = ts % 900000
        orders = [
            {
                "product_id": "fibre-1g",
                "customer": {
                    "ssn": "150390-1234",
                    "name": f"Fibre Customer {bpn_base}",
                    "bpn_number": f"BPN{300000 + bpn_base:06d}",
                    "address": "Mannerheimintie 12, 00100 Helsinki",
                    "email": f"fibre{bpn_base}@test.fi",
                    "phone": "+358401111111"
                },
                "config": {
                    "ont": "Nokia XS-010X-Q",
                    "mml": f"MML-FI-{300000 + bpn_base:06d}",
                    "static_ip": False,
                    "ipv6": True
                },
                "notes": "Fibre test order"
            },
            {
                "product_id": "mob-5g-unlimited",
                "customer": {
                    "ssn": "010185-5678",
                    "name": f"Mobile Customer {bpn_base}",
                    "bpn_number": f"BPN{400000 + bpn_base:06d}",
                    "address": "Aleksanterinkatu 5, 00100 Helsinki",
                    "email": f"mobile{bpn_base}@test.fi",
                    "phone": "+358402222222"
                },
                "config": {
                    "esim": False,
                    "roaming": True,
                    "voicemail": True,
                    "data_alert": "Both (75% & 90%)"
                },
                "notes": "Mobile test order"
            },
            {
                "product_id": "pre-tourist",
                "customer": {
                    "ssn": None,
                    "name": f"Prepaid Customer {bpn_base}",
                    "bpn_number": f"BPN{500000 + bpn_base:06d}",
                    "address": None,
                    "email": None,
                    "phone": None
                },
                "config": {
                    "topup": "10",
                    "eu_roaming": True
                },
                "notes": "Prepaid — no SSN or address required"
            },
            {
                "product_id": "stream-netflix",
                "customer": {
                    "ssn": "150390-1234",
                    "name": f"Streaming Customer {bpn_base}",
                    "bpn_number": f"BPN{600000 + bpn_base:06d}",
                    "address": None,
                    "email": f"stream{bpn_base}@test.fi",
                    "phone": None
                },
                "config": {
                    "account_email": f"stream{bpn_base}@test.fi",
                    "devices": "2 devices",
                    "parental": False,
                    "downloads": True
                },
                "notes": "Streaming — no address required"
            },
        ]

        if list_ep:
            t = tid()
            lines += [
                f"[{t}] LIST all subscription orders",
                f"  tool   : {_slugify(list_ep.raw['method'], list_ep.raw['path'])}",
                f"  expect : HTTP 200, JSON array",
                "",
            ]

        if create_ep:
            for i, order in enumerate(orders):
                t = tid()
                lines += [
                    f"[{t}] CREATE order #{i+1} — {order['product_id']}",
                    f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                    f"  body   : {json.dumps(order)}",
                    f"  expect : HTTP 201, order_ref present, status == 'pending'",
                    f"  IMPORTANT: Store the id from response as CREATED_ORDER_{i+1}.",
                    "",
                ]

        if create_ep:
            t = tid()
            bad_order = {**orders[0], "product_id": "nonexistent-product-xyz"}
            lines += [
                f"[{t}] CREATE order with invalid product_id — expect 404",
                f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                f"  body   : {json.dumps(bad_order)}",
                f"  expect : HTTP 404, product not found",
                "",
            ]

        if create_ep:
            t = tid()
            no_ssn_order = {
                **orders[0],
                "customer": {**orders[0]["customer"],
                             "bpn_number": f"BPN{700000 + bpn_base:06d}",
                             "ssn": None},
            }
            lines += [
                f"[{t}] CREATE order missing SSN for non-prepaid product — expect 422",
                f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                f"  body   : {json.dumps(no_ssn_order)}",
                f"  expect : HTTP 422, SSN is required",
                "",
            ]

        if create_ep:
            t = tid()
            bad_bpn_order = {
                **orders[0],
                "customer": {**orders[0]["customer"],
                             "bpn_number": "INVALID-BPN"},
            }
            lines += [
                f"[{t}] CREATE order with invalid BPN format — expect 422",
                f"  tool   : {_slugify(create_ep.raw['method'], create_ep.raw['path'])}",
                f"  body   : {json.dumps(bad_bpn_order)}",
                f"  expect : HTTP 422, BPN validation error",
                "",
            ]

        if get_ep:
            t = tid()
            lines += [
                f"[{t}] GET single order by valid ID",
                f"  tool   : {_slugify(get_ep.raw['method'], get_ep.raw['path'])}",
                f"  param  : order_id = CREATED_ORDER_1  (use actual ID from CREATE response)",
                f"  expect : HTTP 200, correct order returned, config is a JSON object",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] GET order by invalid ID — expect 404",
                f"  tool   : {_slugify(get_ep.raw['method'], get_ep.raw['path'])}",
                f"  param  : order_id = 999999",
                f"  expect : HTTP 404",
                "",
            ]

        if list_ep:
            t = tid()
            lines += [
                f"[{t}] LIST orders filtered by status=pending",
                f"  tool   : {_slugify(list_ep.raw['method'], list_ep.raw['path'])}",
                f"  params : status=pending",
                f"  expect : HTTP 200, all returned orders have status=pending",
                "",
            ]

        if patch_ep:
            t = tid()
            lines += [
                f"[{t}] ACTIVATE order — PATCH status to active",
                f"  tool   : {_slugify(patch_ep.raw['method'], patch_ep.raw['path'])}",
                f"  param  : order_id = CREATED_ORDER_1, new_status = active",
                f"  expect : HTTP 200, status == 'active' in response",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] SUSPEND active order — PATCH status to suspended",
                f"  tool   : {_slugify(patch_ep.raw['method'], patch_ep.raw['path'])}",
                f"  param  : order_id = CREATED_ORDER_1, new_status = suspended",
                f"  expect : HTTP 200, status == 'suspended' in response",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] CANCEL order — PATCH status to cancelled",
                f"  tool   : {_slugify(patch_ep.raw['method'], patch_ep.raw['path'])}",
                f"  param  : order_id = CREATED_ORDER_2, new_status = cancelled",
                f"  expect : HTTP 200, status == 'cancelled' in response",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] PATCH order with invalid status — expect 422",
                f"  tool   : {_slugify(patch_ep.raw['method'], patch_ep.raw['path'])}",
                f"  param  : order_id = CREATED_ORDER_1, new_status = INVALID_STATUS",
                f"  expect : HTTP 422, invalid status value",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] PATCH non-existent order — expect 404",
                f"  tool   : {_slugify(patch_ep.raw['method'], patch_ep.raw['path'])}",
                f"  param  : order_id = 999999, new_status = active",
                f"  expect : HTTP 404",
                "",
            ]

    def _write_stats_group(self, eps: list[Chunk], lines: list,
                           counter: list) -> None:
        """Stats — just GET."""
        def tid():
            t = f"T{counter[0]:02d}"; counter[0] += 1; return t

        stats_ep = next((e for e in eps if e.raw["method"] == "get"), None)
        if not stats_ep:
            return

        t = tid()
        lines += [
            f"[{t}] GET dashboard statistics",
            f"  tool   : {_slugify(stats_ep.raw['method'], stats_ep.raw['path'])}",
            f"  expect : HTTP 200, total_products > 0, monthly_revenue >= 0",
            "",
        ]
        t = tid()
        lines += [
            f"[{t}] VERIFY stats reflect created orders",
            f"  tool   : {_slugify(stats_ep.raw['method'], stats_ep.raw['path'])}",
            f"  expect : HTTP 200, total_orders > 0, total_customers > 0",
            "",
        ]

    # ── Main group dispatcher ─────────────────────────────────────────────────

    def _write_group(self, group_name: str, eps: list[Chunk],
                     lines: list, counter: list, ts: int,
                     requested_count: int = None, instruction_vars: dict = None):
        instruction_vars = instruction_vars or {}
        gn = group_name.lower()

        # ── Route to specialised writers ──────────────────────────────────────
        is_auth = (
            any(k in gn for k in ("auth","login","register","token","user","account"))
            or any(k in ep.raw["path"].lower()
                   for ep in eps
                   for k in ("/auth/","/login","/register","/token"))
        )
        if is_auth:
            if not self.run_auth_tests:
                lines += [
                    f"# AUTH TESTS SKIPPED — set run_auth_tests=true in config.json to enable",
                    "",
                ]
                return
            self._write_auth_group(group_name, eps, lines, counter, ts,
                                   requested_count=requested_count,
                                   instruction_vars=instruction_vars)
            return

        if "products" in gn:
            self._write_products_group(eps, lines, counter)
            return

        if "pricing" in gn:
            self._write_pricing_group(eps, lines, counter, ts)
            return

        if "customers" in gn:
            self._write_customers_group(eps, lines, counter, ts)
            return

        if "availability" in gn:
            self._write_availability_group(eps, lines, counter)
            return

        if "orders" in gn:
            self._write_orders_group(eps, lines, counter, ts)
            return

        if "stats" in gn:
            self._write_stats_group(eps, lines, counter)
            return

        # ── Fallback: generic CRUD handler (original behaviour) ───────────────
        list_ep   = next((e for e in eps if e.raw["method"] == "get"
                          and "{" not in e.raw["path"]
                          and "image" not in e.raw["path"]), None)
        create_ep = next((e for e in eps if e.raw["method"] == "post"
                          and "{" not in e.raw["path"]), None)
        get_ep    = next((e for e in eps if e.raw["method"] == "get"
                          and "{" in e.raw["path"]
                          and "image" not in e.raw["path"]), None)
        update_ep = next((e for e in eps if e.raw["method"] in ("put", "patch")
                          and "{" in e.raw["path"]), None)
        del_one   = next((e for e in eps if e.raw["method"] == "delete"
                          and "{" in e.raw["path"]), None)
        image_ep  = next((e for e in eps if "image" in e.raw["path"]), None)

        def tid():
            t = f"T{counter[0]:02d}"; counter[0] += 1; return t

        id_param = "id"
        if get_ep and get_ep.raw.get("parameters"):
            id_param = get_ep.raw["parameters"][0]
        elif del_one and del_one.raw.get("parameters"):
            id_param = del_one.raw["parameters"][0]

        records = []
        if create_ep and create_ep.raw.get("request_body"):
            rb     = create_ep.raw["request_body"]
            fields = [f for f in rb.get("fields", [])
                      if f not in (id_param, "id", "seq_no",
                                   "created_at", "updated_at", "clear_image")]
            for i in range(1, 4):
                rec = {f: _fake_value(f, i, ts, instruction_vars=instruction_vars)
                       for f in fields}
                records.append(rec)

        has_image = any("image" in f.lower() for rec in records for f in rec)
        gkey      = group_name.replace("/", "_")

        if list_ep:
            t = tid()
            lines += [
                f"[{t}] LIST {group_name}",
                f"  tool   : {_slugify(list_ep.raw['method'], list_ep.raw['path'])}",
                f"  expect : HTTP 200, JSON array",
                "",
            ]

        if create_ep and records:
            tool = _slugify(create_ep.raw["method"], create_ep.raw["path"])
            for idx, rec in enumerate(records):
                t = tid()
                lines += [
                    f"[{t}] CREATE {group_name} #{idx+1}",
                    f"  tool   : {tool}",
                    f"  body   : {json.dumps(rec)}",
                    f"  expect : HTTP 201",
                ]
                if has_image:
                    lines.append(f"  verify : has_image == true in response")
                lines += [
                    f"  IMPORTANT: Store the {id_param} from the response as CREATED_{gkey}_{idx+1}.",
                    "",
                ]

        if get_ep:
            t = tid()
            lines += [
                f"[{t}] GET {group_name} by {id_param}",
                f"  tool   : {_slugify(get_ep.raw['method'], get_ep.raw['path'])}",
                f"  param  : {id_param} = CREATED_{gkey}_1",
                f"  expect : HTTP 200",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] GET non-existent {id_param}",
                f"  tool   : {_slugify(get_ep.raw['method'], get_ep.raw['path'])}",
                f"  param  : {id_param} = 999999",
                f"  expect : HTTP 404",
                "",
            ]

        if update_ep and records:
            updated = dict(records[0])
            for k, v in updated.items():
                if isinstance(v, str) and "serial" not in k and "image" not in k:
                    updated[k] = v + " Updated"
                    break
            t = tid()
            lines += [
                f"[{t}] UPDATE {group_name} — valid record",
                f"  tool   : {_slugify(update_ep.raw['method'], update_ep.raw['path'])}",
                f"  param  : {id_param} = CREATED_{gkey}_1",
                f"  body   : {json.dumps(updated)}",
                f"  expect : HTTP 200",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] UPDATE {group_name} — non-existent {id_param} → 404",
                f"  tool   : {_slugify(update_ep.raw['method'], update_ep.raw['path'])}",
                f"  param  : {id_param} = 999999",
                f"  body   : {json.dumps(updated)}",
                f"  expect : HTTP 404",
                "",
            ]

        if del_one:
            t = tid()
            lines += [
                f"[{t}] DELETE {group_name} — non-existent {id_param} → 404",
                f"  tool   : {_slugify(del_one.raw['method'], del_one.raw['path'])}",
                f"  param  : {id_param} = 999999",
                f"  expect : HTTP 404",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] DELETE {group_name} — valid record",
                f"  tool   : {_slugify(del_one.raw['method'], del_one.raw['path'])}",
                f"  param  : {id_param} = CREATED_{gkey}_3",
                f"  expect : HTTP 200 or HTTP 204",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] DELETE {group_name} — already deleted (idempotent check)",
                f"  tool   : {_slugify(del_one.raw['method'], del_one.raw['path'])}",
                f"  param  : {id_param} = CREATED_{gkey}_3",
                f"  expect : HTTP 404",
                "",
            ]
            t = tid()
            lines += [
                f"[{t}] GET {group_name} after delete — confirm gone",
                f"  tool   : {_slugify(get_ep.raw['method'], get_ep.raw['path'])}",
                f"  param  : {id_param} = CREATED_{gkey}_3",
                f"  expect : HTTP 404",
                "",
            ] if get_ep else []
