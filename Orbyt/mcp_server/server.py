"""
proj8/mcp_server/server.py
Generic MCP Server — dynamically registers one tool per API endpoint.
Auto-generates PNG images for multipart/form-data image fields.

Env vars:
    BASE_URL   Target server (default: http://localhost:8000)
    SPEC_PATH  OpenAPI spec path (default: /openapi.json)
"""

import asyncio, json, os, re, struct, sys, zlib
from typing import Any
import httpx
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types

BASE_URL  = os.environ.get("BASE_URL",  "http://localhost:8000").rstrip("/")
SPEC_PATH = os.environ.get("SPEC_PATH", "/openapi.json")

server  = Server("generic-api-tester")

# Build auth headers from BEARER_TOKEN env var
# Supports: Bearer JWT | __apikey__HeaderName::value | __basic__base64creds
_token   = os.environ.get("BEARER_TOKEN", "")
if _token.startswith("__apikey__"):
    # API Key auth: __apikey__X-API-Key::thekey
    _, rest        = _token.split("__apikey__", 1)
    _hname, _hval  = rest.split("::", 1)
    _headers       = {_hname: _hval}
elif _token.startswith("__basic__"):
    # Basic auth: __basic__base64creds
    _creds   = _token.split("__basic__", 1)[1]
    _headers = {"Authorization": f"Basic {_creds}"}
elif _token:
    # Standard Bearer JWT
    _headers = {"Authorization": f"Bearer {_token}"}
else:
    _headers = {}

_client = httpx.Client(base_url=BASE_URL, timeout=15.0, headers=_headers)

_dynamic_tools: list[types.Tool] = []
_tool_map:      dict[str, dict]  = {}


# ── PNG generator — phone-shaped image (pure stdlib) ─────────────────────────

def _make_phone_png(brand_color=(59,130,246), width=120, height=200) -> bytes:
    """
    Generate a realistic phone-shaped PNG using pure Python.
    Draws: phone body, screen, camera dot, home button, brand color accent.
    No external libraries needed.
    """
    import zlib, struct

    def chunk(name: bytes, data: bytes) -> bytes:
        c = name + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    # Colors
    body_r,   body_g,   body_b   = 30,  30,  35    # near-black body
    screen_r, screen_g, screen_b = 15,  20,  40    # dark screen
    hi_r,     hi_g,     hi_b     = min(brand_color[0]+60,255), \
                                   min(brand_color[1]+60,255), \
                                   min(brand_color[2]+60,255)  # highlight
    cam_r,    cam_g,    cam_b    = 20,  20,  25     # camera
    btn_r,    btn_g,    btn_b    = 60,  60,  65     # button
    br,       bg,       bb       = brand_color       # brand accent

    def px(r,g,b): return bytes([r,g,b])

    rows = []
    for y in range(height):
        row = b"\x00"  # filter byte
        for x in range(width):
            # Phone outline — rounded rectangle
            margin = 8
            corner = 14
            in_body = (margin < x < width-margin and margin < y < height-margin)

            # Corner rounding (simple)
            def in_rounded(cx, cy):
                return ((x-cx)**2 + (y-cy)**2) < corner**2

            corners = [
                (x < margin+corner and y < margin+corner and
                 not in_rounded(margin+corner, margin+corner)),
                (x > width-margin-corner and y < margin+corner and
                 not in_rounded(width-margin-corner, margin+corner)),
                (x < margin+corner and y > height-margin-corner and
                 not in_rounded(margin+corner, height-margin-corner)),
                (x > width-margin-corner and y > height-margin-corner and
                 not in_rounded(width-margin-corner, height-margin-corner)),
            ]
            if any(corners):
                row += px(15,15,18)   # background
                continue

            if not in_body:
                row += px(15,15,18)   # background
                continue

            # Brand color strip at top (5px)
            if margin < y < margin+5:
                row += px(br,bg,bb)
                continue

            # Camera area (top center)
            cam_cx, cam_cy, cam_r2 = width//2, margin+18, 5
            if (x-cam_cx)**2 + (y-cam_cy)**2 < cam_r2**2:
                row += px(cam_r,cam_g,cam_b)
                continue
            # Camera lens glint
            if (x-(cam_cx-1))**2 + (y-(cam_cy-1))**2 < 2:
                row += px(180,180,200)
                continue

            # Screen area
            scr_x1, scr_y1 = margin+6, margin+30
            scr_x2, scr_y2 = width-margin-6, height-margin-22
            if scr_x1 < x < scr_x2 and scr_y1 < y < scr_y2:
                # Screen gradient — brand color tint at top
                blend = max(0, 1.0 - (y - scr_y1) / (scr_y2 - scr_y1))
                sr = int(screen_r + (br - screen_r) * blend * 0.3)
                sg = int(screen_g + (bg - screen_g) * blend * 0.3)
                sb = int(screen_b + (bb - screen_b) * blend * 0.3)
                # Screen reflection diagonal
                if (x + y - scr_x1 - scr_y1) % 40 < 3:
                    sr = min(sr+15,255); sg = min(sg+15,255); sb = min(sb+15,255)
                row += px(sr,sg,sb)
                continue

            # Home button (bottom center circle)
            hb_cx, hb_cy, hb_r = width//2, height-margin-10, 7
            if (x-hb_cx)**2 + (y-hb_cy)**2 < hb_r**2:
                row += px(btn_r,btn_g,btn_b)
                continue
            if (x-hb_cx)**2 + (y-hb_cy)**2 < (hb_r+2)**2:
                row += px(50,50,55)  # ring
                continue

            # Side buttons (right side)
            if width-margin-4 < x < width-margin and height//3 < y < height//3+25:
                row += px(btn_r,btn_g,btn_b)
                continue

            # Volume buttons (left side)
            if margin < x < margin+4 and (height//4 < y < height//4+15
                                           or height//4+22 < y < height//4+37):
                row += px(btn_r,btn_g,btn_b)
                continue

            # Phone body
            row += px(body_r,body_g,body_b)

        rows.append(row)

    raw  = b"".join(rows)
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    idat = chunk(b"IDAT", zlib.compress(raw))
    iend = chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + ihdr + idat + iend


# Brand colors for different phone makes
_BRAND_COLORS = {
    "apple":    (80,  80,  85),
    "samsung":  (20,  90, 180),
    "google":   (66, 133, 244),
    "oneplus":  (235, 60,  60),
    "sony":     (0,   70, 140),
    "nokia":    (18, 100, 180),
    "motorola": (16, 110, 190),
    "huawei":   (207, 40,  40),
    "xiaomi":   (255, 110,  0),
    "realme":   (255, 200,  0),
}
_FALLBACK_COLORS = [
    (59,130,246),(239,68,68),(34,197,94),
    (234,179,8),(168,85,247),(20,184,166)
]
_image_counter = [0]


def _make_png(width=120, height=200, r=59, g=130, b=246) -> bytes:
    """Wrapper — generates phone-shaped PNG with given brand color."""
    return _make_phone_png(brand_color=(r,g,b), width=width, height=height)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _slugify(method: str, path: str) -> str:
    slug = re.sub(r"[{}]", "", path)
    slug = re.sub(r"[^a-z0-9]+", "_", slug.lower()).strip("_")
    return f"{method.lower()}_{slug}"

def _path_params(path: str) -> list[str]:
    return re.findall(r"\{(\w+)\}", path)

def _is_multipart(operation: dict) -> bool:
    return "multipart/form-data" in operation.get("requestBody", {}).get("content", {})

def _is_form_urlencoded(operation: dict) -> bool:
    return "application/x-www-form-urlencoded" in operation.get("requestBody", {}).get("content", {})

def _build_input_schema(method: str, path: str, operation: dict, schemas: dict) -> dict:
    properties: dict = {}
    required:   list = []

    for p in operation.get("parameters", []):
        if p.get("in") == "path":
            name = p["name"]
            properties[name] = {
                "type":        p.get("schema", {}).get("type", "string"),
                "description": p.get("description", f"Path parameter: {name}")
            }
            required.append(name)

    rb      = operation.get("requestBody", {})
    content = rb.get("content", {})

    if "multipart/form-data" in content:
        form_schema = content["multipart/form-data"].get("schema", {})
        ref = form_schema.get("$ref", "")
        if ref:
            form_schema = schemas.get(ref.split("/")[-1], {})
        for fname, fdef in form_schema.get("properties", {}).items():
            if fdef.get("format") in ("binary", "byte") or "image" in fname.lower():
                properties[fname] = {"type": "string",
                                     "description": "Pass 'auto' to generate a test PNG"}
            else:
                properties[fname] = {"type": fdef.get("type", "string"),
                                     "description": fdef.get("description", fname)}
        required.extend(form_schema.get("required", []))

    elif "application/json" in content:
        ref = content["application/json"].get("schema", {}).get("$ref", "")
        if ref:
            schema_def = schemas.get(ref.split("/")[-1], {})
            for fname, fdef in schema_def.get("properties", {}).items():
                # Resolve $ref for nested object fields (e.g. customer: CustomerIn)
                if "$ref" in fdef:
                    ref_name   = fdef["$ref"].split("/")[-1]
                    nested_def = schemas.get(ref_name, {})
                    properties[fname] = {
                        "type":        "object",
                        "description": fdef.get("description", fname),
                        "properties":  {
                            nf: {"type": nd.get("type", "string"),
                                 "description": nd.get("description", nf)}
                            for nf, nd in nested_def.get("properties", {}).items()
                        }
                    }
                # Resolve anyOf / oneOf that wrap a $ref (e.g. Optional[CustomerIn])
                elif "anyOf" in fdef or "oneOf" in fdef:
                    variants = fdef.get("anyOf", fdef.get("oneOf", []))
                    ref_variant = next((v for v in variants if "$ref" in v), None)
                    null_allowed = any(v.get("type") == "null" for v in variants)
                    if ref_variant:
                        ref_name   = ref_variant["$ref"].split("/")[-1]
                        nested_def = schemas.get(ref_name, {})
                        prop = {
                            "type":        "object",
                            "description": fdef.get("description", fname),
                            "properties":  {
                                nf: {"type": nd.get("type", "string"),
                                     "description": nd.get("description", nf)}
                                for nf, nd in nested_def.get("properties", {}).items()
                            }
                        }
                        if null_allowed:
                            prop["nullable"] = True
                        properties[fname] = prop
                    else:
                        # Scalar anyOf (e.g. string | null) — use first non-null type
                        scalar = next((v.get("type") for v in variants
                                       if v.get("type") and v.get("type") != "null"),
                                      "string")
                        properties[fname] = {
                            "type":        scalar,
                            "description": fdef.get("description", fname)
                        }
                else:
                    properties[fname] = {
                        "type":        fdef.get("type", "string"),
                        "description": fdef.get("description", fname)
                    }
            required.extend(schema_def.get("required", []))

    elif "application/x-www-form-urlencoded" in content:
        form_schema = content["application/x-www-form-urlencoded"].get("schema", {})
        ref = form_schema.get("$ref", "")
        if ref:
            form_schema = schemas.get(ref.split("/")[-1], {})
        for fname, fdef in form_schema.get("properties", {}).items():
            properties[fname] = {"type": fdef.get("type", "string"),
                                 "description": fdef.get("description", fname)}
        required.extend(form_schema.get("required", []))

    return {"type": "object", "properties": properties,
            "required": list(dict.fromkeys(required))}


def _load_tools_from_spec():
    global _dynamic_tools, _tool_map
    try:
        resp = _client.get(SPEC_PATH)
        resp.raise_for_status()
        spec = resp.json()
    except Exception as e:
        print(f"[MCP] WARNING: Could not load spec: {e}", file=sys.stderr, flush=True)
        _register_fallback_tools()
        return

    schemas = spec.get("components", {}).get("schemas", {})
    tools   = []

    tools.append(types.Tool(
        name="health_check",
        description="Ping the API server to verify it is reachable.",
        inputSchema={"type": "object", "properties": {}}
    ))
    _tool_map["health_check"] = {"method": "GET", "path": "/",
                                  "path_params": [], "multipart": False}

    tools.append(types.Tool(
        name="verify_image",
        description="Verify GET /api/phones/{seq_no}/image returns valid binary image.",
        inputSchema={"type": "object",
                     "properties": {"seq_no": {"type": "integer",
                                               "description": "seq_no of the phone"}},
                     "required": ["seq_no"]}
    ))
    _tool_map["verify_image"] = {"method": "VERIFY_IMAGE",
                                  "path": "/api/phones/{seq_no}/image",
                                  "path_params": ["seq_no"], "multipart": False}

    for path, path_item in spec.get("paths", {}).items():
        for method, operation in path_item.items():
            if method not in ("get","post","put","patch","delete","head"):
                continue
            name     = _slugify(method, path)
            summary  = operation.get("summary", f"{method.upper()} {path}")
            is_multi = _is_multipart(operation)
            responses_desc = ", ".join(
                f"{code}: {r.get('description','')}"
                for code, r in operation.get("responses", {}).items()
            )
            tools.append(types.Tool(
                name=name,
                description=(f"{method.upper()} {path} — {summary}. "
                             f"{'Accepts multipart/form-data with image. ' if is_multi else ''}"
                             f"Responses: {responses_desc}."),
                inputSchema=_build_input_schema(method, path, operation, schemas)
            ))
            is_form = _is_form_urlencoded(operation)
            _tool_map[name] = {"method": method.upper(), "path": path,
                                "path_params": _path_params(path),
                                "multipart": is_multi,
                                "form_urlencoded": is_form}

    _dynamic_tools = tools
    print(f"[MCP] Loaded {len(tools)} tools from {BASE_URL}{SPEC_PATH}", file=sys.stderr, flush=True)


def _register_fallback_tools():
    global _dynamic_tools, _tool_map
    _dynamic_tools = [types.Tool(
        name="health_check",
        description="Check if the API server is reachable.",
        inputSchema={"type": "object", "properties": {}}
    )]
    _tool_map["health_check"] = {"method": "GET", "path": "/",
                                  "path_params": [], "multipart": False}


def _make_request(meta: dict, arguments: dict) -> dict:
    method      = meta["method"]
    path        = meta["path"]
    path_params = meta["path_params"]
    is_multi    = meta.get("multipart", False)
    is_form     = meta.get("form_urlencoded", False)

    if method == "VERIFY_IMAGE":
        seq_no = arguments.get("seq_no")
        filled = path.replace("{seq_no}", str(seq_no))
        try:
            resp = _client.get(filled)
            if resp.status_code == 200 and len(resp.content) > 0:
                return {"status_code": 200,
                        "body": {"image_verified": True,
                                 "bytes_received": len(resp.content),
                                 "content_type": resp.headers.get("content-type","unknown")}}
            return {"status_code": resp.status_code,
                    "body": {"image_verified": False, "detail": resp.text[:200]}}
        except Exception as e:
            return {"error": str(e)}

    filled_path = path
    for param in path_params:
        val = arguments.get(param)
        if val is None:
            return {"error": f"Missing path parameter: {param}"}
        filled_path = filled_path.replace(f"{{{param}}}", str(val))

    non_path = {k: v for k, v in arguments.items() if k not in path_params}


    try:
        if is_multi and method in ("POST", "PUT", "PATCH"):
            # multipart/form-data — send files + fields
            files = {}
            data  = {}
            # Detect phone make to use brand color
            make_val = ""
            for k, v in non_path.items():
                if "make" in k.lower() or "brand" in k.lower():
                    make_val = str(v).lower()
                    break
            brand_color = _BRAND_COLORS.get(make_val)
            if not brand_color:
                # Try partial match e.g. "Apple iPhone" -> apple
                for brand, col in _BRAND_COLORS.items():
                    if brand in make_val:
                        brand_color = col
                        break
            if not brand_color:
                brand_color = _FALLBACK_COLORS[_image_counter[0] % len(_FALLBACK_COLORS)]

            for k, v in non_path.items():
                if "image" in k.lower():
                    idx = _image_counter[0]
                    _image_counter[0] += 1
                    files[k] = (f"phone_{idx+1}.png",
                                _make_phone_png(brand_color=brand_color),
                                "image/png")
                else:
                    data[k] = str(v)
            # Use correct HTTP method (POST or PUT) not always POST
            resp = _client.request(method, filled_path,
                                   data=data,
                                   files=files if files else None)
        elif is_form and method in ("POST", "PUT", "PATCH"):
            # application/x-www-form-urlencoded — send as form data, NOT JSON
            resp = _client.request(method, filled_path,
                                   data={k: str(v) for k, v in non_path.items()},
                                   headers={"Content-Type": "application/x-www-form-urlencoded"})
        elif method in ("POST", "PUT", "PATCH") and non_path:
            # application/json
            resp = _client.request(method, filled_path, json=non_path)
        else:
            resp = _client.request(method, filled_path)

        try:    body = resp.json()
        except: body = resp.text
        return {"status_code": resp.status_code, "body": body}

    except Exception as e:
        return {"error": str(e)}


# ── MCP handlers ──────────────────────────────────────────────────────────────

@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return _dynamic_tools


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    def r(data: Any) -> list[types.TextContent]:
        text = json.dumps(data, indent=2) if not isinstance(data, str) else data
        return [types.TextContent(type="text", text=text)]

    if name == "health_check":
        try:
            resp = _client.get("/")
            return r({"status": "ok", "http_status": resp.status_code, "base_url": BASE_URL})
        except Exception as e:
            return r({"status": "unreachable", "error": str(e)})

    meta = _tool_map.get(name)
    if not meta:
        return r({"error": f"Unknown tool: {name}"})

    return r(_make_request(meta, arguments))


# ── Entry point ───────────────────────────────────────────────────────────────
# stdio_server() takes NO arguments in newer MCP versions.
# It returns (read_stream, write_stream) which are passed to server.run()

async def main():
    _load_tools_from_spec()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options()
        )

if __name__ == "__main__":
    asyncio.run(main())
