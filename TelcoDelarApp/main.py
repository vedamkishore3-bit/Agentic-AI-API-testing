"""
telia_bss/main.py  —  Telia Connect BSS Portal API  v1.1
SQLite-backed REST API with JWT Bearer Token Authentication.

SERVICES COVERED:
  - Mobile Subscriptions (5G / 4G)
  - Mobile Broadband Subscriptions
  - Mobile Prepaid
  - Cable & Fibre Broadband (with speed classes)
  - Streaming Services (Netflix, MAX, Telia Play)

AUTH FLOW:
  1. POST /auth/register  → create user
  2. POST /auth/login     → get JWT token
  3. Use header: Authorization: Bearer <token>
  4. All /api/* routes require a valid token

QUICK START:
  pip install fastapi uvicorn python-multipart
  uvicorn main:app --reload
  Open http://localhost:8000
  Swagger: http://localhost:8000/docs
"""

from fastapi import FastAPI, HTTPException, Depends, status, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import Optional, List, Any, Dict
from datetime import date, datetime
import sqlite3, os, hashlib, hmac, json, base64, time, uuid

# ── App ───────────────────────────────────────────────────────────────────────
from fastapi.openapi.utils import get_openapi

# ── Load project config ───────────────────────────────────────────────────────
import pathlib as _pathlib
_CONFIG_FILE = _pathlib.Path(__file__).parent / "config.json"
try:
    with open(_CONFIG_FILE) as _cf:
        _CFG = json.load(_cf)
except Exception:
    _CFG = {}

PROJECT_NAME    = _CFG.get("project", {}).get("name", "Telcom Suomi")
PROJECT_SUBTITLE= _CFG.get("project", {}).get("subtitle", "BSS Portal")
PROJECT_ENV     = _CFG.get("project", {}).get("environment", "PROD")
API_TITLE       = _CFG.get("api", {}).get("title", f"{PROJECT_NAME} BSS Portal API")
PRIMARY_COLOR   = _CFG.get("branding", {}).get("primary_color", "#990AE3")
PRIMARY_DARK    = _CFG.get("branding", {}).get("primary_dark", "#791F82")

# Tag metadata — controls order and descriptions in Swagger UI
tags_metadata = [
    {
        "name": "Auth",
        "description": (
            "User registration and login. "
            "**Step 1:** `POST /auth/register` → create account. "
            "**Step 2:** `POST /auth/login` → copy `access_token`. "
            "**Step 3:** Click **Authorize 🔒** above and paste the token."
        ),
    },
    {
        "name": "Products",
        "description": (
            "Read-only product catalog. 16 products across 6 categories: "
            "Mobile Subscription, Mobile Broadband, Mobile Prepaid, "
            "Cable Broadband, Fibre Broadband, and Streaming Services. "
            "Each product is returned with its **current active price**."
        ),
    },
    {
        "name": "Pricing",
        "description": (
            "Versioned price management. Each product can have multiple price entries "
            "with `effective_from` / `effective_to` date ranges. "
            "The **latest active entry** for today's date is automatically used when placing an order. "
            "Supports full CRUD — add, edit, delete, and view history per product."
        ),
    },
    {
        "name": "Customers",
        "description": (
            "Customer records keyed by **BPN Number** (format: `BPN` + 6 digits, e.g. `BPN123456`). "
            "`POST /api/customers` performs an **upsert** — if the BPN already exists the record is updated. "
            "SSN is stored but masked in detail views."
        ),
    },
    {
        "name": "Orders",
        "description": (
            "Full subscription order lifecycle. "
            "`POST /api/orders` places an order, snapshots the active price, and upserts the customer. "
            "`PATCH /api/orders/{id}/status` transitions status: "
            "`pending` → `active` → `suspended` / `cancelled`. "
            "All orders are visible in the **Open Orders** page of the UI."
        ),
    },
    {
        "name": "Availability",
        "description": (
            "Address-level service availability check. "
            "In production this would query a GIS / network inventory system. "
            "Currently **mocked** — always returns available with a deterministic node ID derived from the address."
        ),
    },
    {
        "name": "Stats",
        "description": "Aggregated dashboard statistics — product count, order counts by status, customer count, and monthly recurring revenue.",
    },
]

app = FastAPI(
    title=API_TITLE,
    description=f"""
## {PROJECT_NAME} BSS Portal API v1.1

Full REST API backing the **{PROJECT_NAME} BSS Portal** UI — products, pricing, customers, subscription orders, and availability checks.

---

### Quick Start — Swagger Workflow

1. **Register** → `POST /auth/register` with `{{"username": "...", "password": "..."}}`
2. **Login** → `POST /auth/login` (use the form fields), copy the `access_token` from the response
3. **Authorize** → click the 🔒 **Authorize** button at the top right, paste the token
4. All `/api/*` endpoints are now unlocked — JWT is sent automatically

> Tokens expire after **60 minutes**. Re-login to get a fresh token.

---

### API Modules

| Tag | Base Path | Description |
|-----|-----------|-------------|
| **Auth** | `/auth` | Register, login, current user |
| **Products** | `/api/products` | 16-product catalog with live pricing |
| **Pricing** | `/api/pricing` | Versioned price entries (CRUD + history) |
| **Customers** | `/api/customers` | Customer records, upsert by BPN |
| **Orders** | `/api/orders` | Place & manage subscription orders |
| **Availability** | `/api/availability` | Address service availability check |
| **Stats** | `/api/stats` | Dashboard KPI aggregates |

---

### Product Categories

| category_key | Category Name | Example Products |
|---|---|---|
| `mobile` | Mobile Subscription | 5G Unlimited, 4G Medium |
| `mbb` | Mobile Broadband | 5G Mobile Broadband, 4G Mobile Broadband |
| `prepaid` | Mobile Prepaid | Tourist SIM, Flex Prepaid |
| `cable` | Cable Broadband | Cable 1 Gbit/s, Cable 500 Mbit/s |
| `fibre` | Fibre Broadband | Fibre 2 Gbit/s, Fibre 200 Mbit/s |
| `streaming` | Streaming Service | Netflix Standard, MAX, Telia Play |

---

### Order Validation Rules

| Field | Mobile | MBB | Prepaid | Cable | Fibre | Streaming |
|-------|:------:|:---:|:-------:|:-----:|:-----:|:---------:|
| SSN | ✅ Required | ✅ | ⚪ Optional | ✅ | ✅ | ✅ |
| Address | ✅ Required | ✅ | ⚪ Optional | ✅ | ✅ | ❌ Not needed |
| BPN | ✅ `BPN` + 6 digits for all | | | | | |

---

### Order Status Flow

```
pending  ──▶  active  ──▶  suspended
   │             │               │
   └─────────────┴───────────▶  cancelled
```
    """,
    version="1.1.0",
    openapi_tags=tags_metadata,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_HERE   = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DB_PATH", os.path.join(_HERE, "telia_bss.db"))
SECRET_KEY     = os.getenv("JWT_SECRET", "telia-bss-super-secret-key-change-in-prod")
TOKEN_EXPIRE_M = int(os.getenv("TOKEN_EXPIRE_MINUTES", "60"))

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

# ── Static files ──────────────────────────────────────────────────────────────
static_dir = os.path.join(_HERE, "static")
os.makedirs(static_dir, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")

# ── DB ────────────────────────────────────────────────────────────────────────
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def init_db():
    with db() as conn:

        # Users
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                username     TEXT    UNIQUE NOT NULL,
                password_hash TEXT   NOT NULL,
                role         TEXT    NOT NULL DEFAULT 'agent',
                created_at   TEXT    NOT NULL
            )
        """)

        # Product Catalog
        conn.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id           TEXT PRIMARY KEY,
                name         TEXT NOT NULL,
                category     TEXT NOT NULL,
                category_key TEXT NOT NULL,
                description  TEXT,
                speed        TEXT,
                config_type  TEXT NOT NULL,
                features     TEXT NOT NULL DEFAULT '[]',
                active       INTEGER NOT NULL DEFAULT 1,
                created_at   TEXT NOT NULL
            )
        """)

        # Pricing (versioned)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pricing (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id   TEXT NOT NULL REFERENCES products(id),
                version      TEXT NOT NULL,
                price        REAL NOT NULL,
                effective_from TEXT NOT NULL,
                effective_to   TEXT,
                status       TEXT NOT NULL DEFAULT 'active',
                notes        TEXT,
                created_by   TEXT NOT NULL,
                created_at   TEXT NOT NULL
            )
        """)

        # Customers
        conn.execute("""
            CREATE TABLE IF NOT EXISTS customers (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                ssn          TEXT,
                name         TEXT NOT NULL,
                bpn_number   TEXT UNIQUE NOT NULL,
                address      TEXT,
                email        TEXT,
                phone        TEXT,
                created_at   TEXT NOT NULL
            )
        """)

        # Subscriptions / Orders
        conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                order_ref       TEXT UNIQUE NOT NULL,
                product_id      TEXT NOT NULL REFERENCES products(id),
                customer_id     INTEGER NOT NULL REFERENCES customers(id),
                price_snapshot  REAL NOT NULL,
                status          TEXT NOT NULL DEFAULT 'pending',
                config          TEXT NOT NULL DEFAULT '{}',
                placed_by       TEXT NOT NULL,
                placed_at       TEXT NOT NULL,
                activated_at    TEXT,
                notes           TEXT
            )
        """)

        conn.commit()

def seed_products():
    """Seed the product catalog if empty."""
    products = [
        # Mobile Subscriptions
        ("mob-5g-unlimited","5G Unlimited","Mobile Subscription","mobile","Blazing 5G with unlimited data, calls & SMS","Up to 1 Gbps","mobile",
         '["eSIM support","EU roaming","WiFi calling"]'),
        ("mob-5g-basic","5G Basic","Mobile Subscription","mobile","5G access with 30 GB data","Up to 300 Mbps","mobile",
         '["eSIM support","EU roaming"]'),
        ("mob-4g-unlimited","4G Unlimited","Mobile Subscription","mobile","Reliable 4G with unlimited data","Up to 150 Mbps","mobile",
         '["EU roaming","WiFi calling"]'),
        ("mob-4g-m","4G Medium","Mobile Subscription","mobile","4G with 15 GB monthly data","Up to 100 Mbps","mobile",
         '["EU roaming"]'),
        # Mobile Broadband
        ("mbb-5g","5G Mobile Broadband","Mobile Broadband","mbb","5G router for home or office use","Up to 800 Mbps","mobile_broadband",
         '["External antenna support","Data sharing"]'),
        ("mbb-4g","4G Mobile Broadband","Mobile Broadband","mbb","4G LTE home router","Up to 150 Mbps","mobile_broadband",
         '["External antenna support"]'),
        # Prepaid
        ("pre-tourist","Tourist SIM","Mobile Prepaid","prepaid","30-day prepaid with 10 GB data","4G","prepaid",
         '["EU travel included","No contract"]'),
        ("pre-flex","Flex Prepaid","Mobile Prepaid","prepaid","Pay-as-you-go, top up anytime","4G","prepaid",
         '["No monthly fee","Rollover data"]'),
        # Cable Broadband
        ("cable-1g","Cable 1 Gbit/s","Cable Broadband","cable","Full symmetric gigabit over DOCSIS 3.1","1000/1000 Mbps","cable",
         '["Static IP optional","IPv6 native","Modem included"]'),
        ("cable-500","Cable 500 Mbit/s","Cable Broadband","cable","High-speed HFC connection","500/50 Mbps","cable",
         '["IPv6 native"]'),
        # Fibre Broadband
        ("fibre-2g","Fibre 2 Gbit/s","Fibre Broadband","fibre","Ultra-fast full fibre FTTH","2000/2000 Mbps","fibre",
         '["Symmetric speeds","Low latency","Static IP optional"]'),
        ("fibre-1g","Fibre 1 Gbit/s","Fibre Broadband","fibre","Gigabit full fibre for home","1000/1000 Mbps","fibre",
         '["Symmetric speeds","Low latency"]'),
        ("fibre-200","Fibre 200 Mbit/s","Fibre Broadband","fibre","Entry-level FTTH connection","200/200 Mbps","fibre",
         '["Symmetric speeds"]'),
        # Streaming
        ("stream-netflix","Netflix Standard","Streaming Service","streaming","Netflix 2-screen HD plan via Telia",None,"streaming",
         '["2 screens","HD quality","Mobile & TV"]'),
        ("stream-max","MAX (HBO Max)","Streaming Service","streaming","MAX streaming — series, films & more",None,"streaming",
         '["4K content","Multiple profiles"]'),
        ("stream-teliaplay","Telia Play","Streaming Service","streaming","Finnish live TV + on-demand via Telia",None,"streaming",
         '["Live TV 100+ channels","7-day replay","Telia remote"]'),
    ]

    seed_prices = {
        "mob-5g-unlimited": 39.90, "mob-5g-basic": 24.90,
        "mob-4g-unlimited": 19.90, "mob-4g-m": 14.90,
        "mbb-5g": 29.90, "mbb-4g": 19.90,
        "pre-tourist": 9.90, "pre-flex": 0.00,
        "cable-1g": 49.90, "cable-500": 34.90,
        "fibre-2g": 59.90, "fibre-1g": 44.90, "fibre-200": 24.90,
        "stream-netflix": 12.99, "stream-max": 9.99, "stream-teliaplay": 14.99,
    }

    now = datetime.utcnow().isoformat()
    with db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        if count == 0:
            conn.executemany(
                "INSERT OR IGNORE INTO products (id,name,category,category_key,description,speed,config_type,features,active,created_at) VALUES (?,?,?,?,?,?,?,?,1,?)",
                [(*p, now) for p in products]
            )
            for pid, price in seed_prices.items():
                conn.execute(
                    "INSERT INTO pricing (product_id,version,price,effective_from,status,notes,created_by,created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (pid, "v1.0", price, "2024-01-01", "active", "Initial price", "system", now)
                )
            conn.commit()

init_db()
seed_products()


# ── JWT ───────────────────────────────────────────────────────────────────────
def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

def _b64url_decode(s: str) -> bytes:
    pad = 4 - len(s) % 4
    return base64.urlsafe_b64decode(s + "=" * pad)

def create_token(username: str) -> str:
    header  = _b64url(json.dumps({"alg":"HS256","typ":"JWT"}).encode())
    payload = _b64url(json.dumps({
        "sub": username,
        "exp": int(time.time()) + TOKEN_EXPIRE_M * 60,
        "iat": int(time.time()),
    }).encode())
    sig = _b64url(hmac.new(SECRET_KEY.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"

def verify_token(token: str) -> str:
    try:
        header, payload, sig = token.split(".")
        expected = _b64url(hmac.new(SECRET_KEY.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            raise ValueError("bad signature")
        data = json.loads(_b64url_decode(payload))
        if data["exp"] < int(time.time()):
            raise ValueError("expired")
        return data["sub"]
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid or expired token",
                            headers={"WWW-Authenticate": "Bearer"})

def hash_password(p: str) -> str:
    return hashlib.sha256((SECRET_KEY + p).encode()).hexdigest()

def verify_password(p: str, hashed: str) -> bool:
    return hmac.compare_digest(hash_password(p), hashed)

def get_current_user(token: str = Depends(oauth2_scheme)) -> str:
    return verify_token(token)


# ── Schemas ───────────────────────────────────────────────────────────────────

class UserRegister(BaseModel):
    username: str
    password: str
    role: str = "agent"

class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    username: str

class ProductOut(BaseModel):
    id: str
    name: str
    category: str
    category_key: str
    description: Optional[str]
    speed: Optional[str]
    config_type: str
    features: List[str]
    active: bool
    active_price: Optional[float]

import re as _re

DATE_RE = _re.compile(r'^\d{4}-\d{2}-\d{2}$')

class PricingIn(BaseModel):
    product_id: str = Field(..., description="Must be a valid product ID e.g. fibre-1g, mob-5g-unlimited")
    version: str    = Field(..., min_length=1, description="Version label e.g. v1.0, v2.1-promo")
    price: float    = Field(..., ge=0, description="Monthly price in EUR, must be >= 0")
    effective_from: str = Field(..., description="Date in YYYY-MM-DD format e.g. 2025-01-01")
    effective_to: Optional[str] = Field(None, description="Date in YYYY-MM-DD format, or omit for open-ended")
    status: str     = Field("active", description="active or inactive")
    notes: Optional[str] = None

    @property
    def validated(self):
        return self

    def model_post_init(self, __context):
        import re
        date_re = re.compile(r'^\d{4}-\d{2}-\d{2}$')
        if not date_re.match(self.effective_from):
            raise ValueError(
                f"effective_from '{self.effective_from}' is not a valid date. "
                "Use YYYY-MM-DD format e.g. 2025-01-01"
            )
        if self.effective_to and not date_re.match(self.effective_to):
            raise ValueError(
                f"effective_to '{self.effective_to}' is not a valid date. "
                "Use YYYY-MM-DD format e.g. 2025-12-31, or leave blank for open-ended"
            )
        if self.status not in ("active", "inactive"):
            raise ValueError(
                f"status '{self.status}' is invalid. Must be 'active' or 'inactive'"
            )

class PricingOut(BaseModel):
    id: int
    product_id: str
    product_name: str
    version: str
    price: float
    effective_from: str
    effective_to: Optional[str]
    status: str
    notes: Optional[str]
    created_by: str
    created_at: str

class CustomerIn(BaseModel):
    ssn: Optional[str] = None
    name: str
    bpn_number: str
    address: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None

class CustomerOut(BaseModel):
    id: int
    ssn: Optional[str]
    name: str
    bpn_number: str
    address: Optional[str]
    email: Optional[str]
    phone: Optional[str]
    created_at: str

class OrderIn(BaseModel):
    product_id: str            = Field(...,
        example="fibre-1g",
        description="Valid product ID — call GET /api/products/ids for all valid values"
    )
    customer:   CustomerIn
    config:     Dict[str, Any] = Field(
        default_factory=dict,
        example={
            "ont": "Nokia XS-010X-Q",
            "mml": "MML-FI-001234",
            "olt_port": "HKI-OLT-01-PON-04",
            "vlan": "100",
            "static_ip": False,
            "ipv6": True,
            "install_date": "2025-02-15"
        },
        description="Product-specific configuration as a JSON object. Must be an object {}, never a plain string."
    )
    notes: Optional[str] = Field(
        None,
        example="Customer requested morning installation slot"
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "summary": "Fibre order (requires SSN + address)",
                    "value": {
                        "product_id": "fibre-1g",
                        "customer": {
                            "ssn": "150390-1234",
                            "name": "Matti Virtanen",
                            "bpn_number": "BPN123456",
                            "address": "Mannerheimintie 12, 00100 Helsinki",
                            "email": "matti.virtanen@email.fi",
                            "phone": "+358401234567"
                        },
                        "config": {
                            "ont": "Nokia XS-010X-Q",
                            "mml": "MML-FI-001234",
                            "olt_port": "HKI-OLT-01-PON-04",
                            "vlan": "100",
                            "static_ip": False,
                            "ipv6": True,
                            "install_date": "2025-02-15"
                        },
                        "notes": "Customer requested morning slot"
                    }
                },
                {
                    "summary": "Mobile 5G order",
                    "value": {
                        "product_id": "mob-5g-unlimited",
                        "customer": {
                            "ssn": "010185-5678",
                            "name": "Sari Korhonen",
                            "bpn_number": "BPN654321",
                            "address": "Aleksanterinkatu 5, 00100 Helsinki"
                        },
                        "config": {
                            "msisdn": "+358401234567",
                            "esim": False,
                            "roaming": True,
                            "voicemail": True,
                            "data_alert": "Both (75% & 90%)"
                        },
                        "notes": ""
                    }
                },
                {
                    "summary": "Prepaid SIM (SSN and address optional)",
                    "value": {
                        "product_id": "pre-tourist",
                        "customer": {
                            "ssn": None,
                            "name": "John Smith",
                            "bpn_number": "BPN999001",
                            "address": None
                        },
                        "config": {
                            "icc_id": "",
                            "topup": "10",
                            "eu_roaming": True
                        },
                        "notes": "Tourist SIM, no address needed"
                    }
                },
                {
                    "summary": "Streaming service (no address needed)",
                    "value": {
                        "product_id": "stream-netflix",
                        "customer": {
                            "ssn": "150390-1234",
                            "name": "Matti Virtanen",
                            "bpn_number": "BPN123456",
                            "address": None
                        },
                        "config": {
                            "account_email": "matti@email.fi",
                            "devices": "2 devices",
                            "parental": False,
                            "downloads": True
                        },
                        "notes": ""
                    }
                }
            ]
        }
    }

class OrderOut(BaseModel):
    id: int
    order_ref: str
    product_id: str
    product_name: str
    customer_id: int
    customer_name: str
    price_snapshot: float
    status: str
    config: Dict[str, Any]
    placed_by: str
    placed_at: str
    activated_at: Optional[str]
    notes: Optional[str]

class AvailabilityOut(BaseModel):
    address: str
    available: bool
    service_types: List[str]
    estimated_activation_days: int
    node_id: Optional[str]
    message: str


# ── Helpers ───────────────────────────────────────────────────────────────────

def get_active_price(conn, product_id: str) -> Optional[float]:
    today = date.today().isoformat()
    row = conn.execute("""
        SELECT price FROM pricing
        WHERE product_id=? AND status='active'
          AND effective_from <= ?
          AND (effective_to IS NULL OR effective_to = '' OR effective_to >= ?)
        ORDER BY effective_from DESC LIMIT 1
    """, (product_id, today, today)).fetchone()
    if row:
        return row["price"]
    # Fallback: latest entry
    row = conn.execute(
        "SELECT price FROM pricing WHERE product_id=? ORDER BY id DESC LIMIT 1",
        (product_id,)
    ).fetchone()
    return row["price"] if row else None

def row_to_product(row, active_price) -> dict:
    return {
        "id": row["id"], "name": row["name"], "category": row["category"],
        "category_key": row["category_key"], "description": row["description"],
        "speed": row["speed"], "config_type": row["config_type"],
        "features": json.loads(row["features"]),
        "active": bool(row["active"]), "active_price": active_price,
    }

def generate_order_ref() -> str:
    return "ORD-" + uuid.uuid4().hex[:8].upper()


# ══════════════════════════════════════════════════════════════════════════════
#  AUTH ROUTES
# ══════════════════════════════════════════════════════════════════════════════

@app.post(
    "/auth/register",
    status_code=201,
    tags=["Auth"],
    summary="Register a new user account",
    description="""
Create a new agent/admin user account.

- `username` must be unique
- `password` minimum 6 characters recommended
- `role` defaults to `agent` (informational only, not enforced at API level yet)

Returns a success message. Then use `POST /auth/login` to get a token.
    """,
    responses={
        201: {"description": "User created successfully"},
        409: {"description": "Username already exists"},
    },
)
def register(body: UserRegister):
    try:
        with db() as conn:
            conn.execute(
                "INSERT INTO users (username,password_hash,role,created_at) VALUES (?,?,?,?)",
                (body.username, hash_password(body.password), body.role, datetime.utcnow().isoformat())
            )
    except sqlite3.IntegrityError:
        raise HTTPException(409, detail=f"Username '{body.username}' already exists")
    return {"message": f"User '{body.username}' registered successfully"}


@app.post(
    "/auth/login",
    response_model=TokenOut,
    tags=["Auth"],
    summary="Login and get a JWT Bearer token",
    description="""
Authenticate with username and password. Returns a **JWT Bearer token** valid for 60 minutes.

**How to use the token in Swagger:**
1. Copy the `access_token` value from the response
2. Click **Authorize 🔒** at the top of this page
3. Paste the token in the `BearerAuth` field → click Authorize
4. All `/api/*` endpoints now work without manually setting headers

**How to use the token in code / curl:**
```
Authorization: Bearer <access_token>
```
    """,
    responses={
        200: {"description": "Login successful — returns JWT token"},
        401: {"description": "Incorrect username or password"},
    },
)
def login(form: OAuth2PasswordRequestForm = Depends()):
    with db() as conn:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE username=?", (form.username,)
        ).fetchone()
    if not row or not verify_password(form.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Incorrect username or password",
                            headers={"WWW-Authenticate": "Bearer"})
    token = create_token(form.username)
    return TokenOut(access_token=token, expires_in=TOKEN_EXPIRE_M*60, username=form.username)


@app.get(
    "/auth/me",
    tags=["Auth"],
    summary="Get current authenticated user",
    description="Returns the username, role, and account creation date of the currently authenticated user. Useful for verifying your token is valid.",
    responses={
        200: {"description": "Current user info"},
        401: {"description": "Token missing, invalid, or expired"},
    },
)
def me(username: str = Depends(get_current_user)):
    with db() as conn:
        row = conn.execute("SELECT id,username,role,created_at FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        raise HTTPException(404, detail="User not found")
    return {"id": row["id"], "username": row["username"], "role": row["role"], "created_at": row["created_at"]}


# ══════════════════════════════════════════════════════════════════════════════
#  PRODUCTS
# ══════════════════════════════════════════════════════════════════════════════

@app.get(
    "/api/products",
    response_model=List[ProductOut],
    tags=["Products"],
    summary="List all products",
    description="""
Returns all products in the catalog. Each product includes its **current active price** resolved from the pricing table.

**Price resolution logic:** finds the latest pricing entry where:
- `status = 'active'`
- `effective_from <= today`
- `effective_to` is null OR `effective_to >= today`

Falls back to the most recently created entry if no active-dated entry exists.

**category_key values:** `mobile`, `mbb`, `prepaid`, `cable`, `fibre`, `streaming`
    """,
    responses={
        200: {"description": "List of products with active prices"},
        401: {"description": "Unauthorized"},
    },
)
def list_products(
    category: Optional[str] = Query(None, description="Filter by category_key: mobile | mbb | prepaid | cable | fibre | streaming"),
    active_only: bool = Query(True, description="If true, return only active products (default: true)"),
    username: str = Depends(get_current_user)
):
    with db() as conn:
        q = "SELECT * FROM products"
        params = []
        conditions = []
        if active_only:
            conditions.append("active=1")
        if category:
            conditions.append("category_key=?")
            params.append(category)
        if conditions:
            q += " WHERE " + " AND ".join(conditions)
        q += " ORDER BY category_key, name"
        rows = conn.execute(q, params).fetchall()
        return [row_to_product(r, get_active_price(conn, r["id"])) for r in rows]


@app.get(
    "/api/products/ids",
    tags=["Products"],
    summary="List all valid product IDs",
    description="""
Returns a flat list of all active product IDs. **Always call this first in tests and integrations** to get valid `product_id` values before calling pricing, orders, or availability endpoints.

> ⚠️ This endpoint must be declared before `GET /api/products/{product_id}` in the router — otherwise FastAPI will match the literal string `ids` as a path parameter.

Example response:
```json
{
  "product_ids": ["cable-1g","cable-500","fibre-1g","fibre-200","fibre-2g",
                  "mbb-4g","mbb-5g","mob-4g-m","mob-4g-unlimited",
                  "mob-5g-basic","mob-5g-unlimited","pre-flex","pre-tourist",
                  "stream-max","stream-netflix","stream-teliaplay"]
}
```
    """,
    responses={200: {"description": "All valid product IDs and names"}},
)
def list_product_ids(username: str = Depends(get_current_user)):
    with db() as conn:
        rows = conn.execute(
            "SELECT id, name, category FROM products WHERE active=1 ORDER BY id"
        ).fetchall()
    return {
        "product_ids": [r["id"] for r in rows],
        "products": [{"id": r["id"], "name": r["name"], "category": r["category"]} for r in rows],
    }


@app.get(
    "/api/products/{product_id}",
    response_model=ProductOut,
    tags=["Products"],
    summary="Get a single product by ID",
    description="""
Fetch a specific product by its string ID.

**Valid product IDs** (call `GET /api/products/ids` to get the full live list):

| ID | Name | Category |
|----|------|----------|
| `mob-5g-unlimited` | 5G Unlimited | Mobile Subscription |
| `mob-5g-basic` | 5G Basic | Mobile Subscription |
| `mob-4g-unlimited` | 4G Unlimited | Mobile Subscription |
| `mob-4g-m` | 4G Medium | Mobile Subscription |
| `mbb-5g` | 5G Mobile Broadband | Mobile Broadband |
| `mbb-4g` | 4G Mobile Broadband | Mobile Broadband |
| `pre-tourist` | Tourist SIM | Mobile Prepaid |
| `pre-flex` | Flex Prepaid | Mobile Prepaid |
| `cable-1g` | Cable 1 Gbit/s | Cable Broadband |
| `cable-500` | Cable 500 Mbit/s | Cable Broadband |
| `fibre-2g` | Fibre 2 Gbit/s | Fibre Broadband |
| `fibre-1g` | Fibre 1 Gbit/s | Fibre Broadband |
| `fibre-200` | Fibre 200 Mbit/s | Fibre Broadband |
| `stream-netflix` | Netflix Standard | Streaming Service |
| `stream-max` | MAX (HBO Max) | Streaming Service |
| `stream-teliaplay` | Telia Play | Streaming Service |
    """,
    responses={
        200: {"description": "Product found"},
        404: {"description": "Product not found — use GET /api/products/ids for valid IDs"},
    },
)
def get_product(product_id: str, username: str = Depends(get_current_user)):
    with db() as conn:
        row = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
        if not row:
            valid = [r[0] for r in conn.execute("SELECT id FROM products WHERE active=1 ORDER BY id").fetchall()]
            raise HTTPException(
                404,
                detail=f"Product '{product_id}' not found. "
                       f"Valid IDs: {', '.join(valid)}. "
                       f"Tip: use GET /api/products/ids for the full list."
            )
        return row_to_product(row, get_active_price(conn, product_id))

@app.get(
    "/api/pricing",
    response_model=List[PricingOut],
    tags=["Pricing"],
    summary="List all price entries",
    description="""
Returns all price entries across all products, sorted by product name and effective date (newest first).

Use `?product_id=fibre-1g` to get history for a single product.
Use `?active_only=true` to return only entries valid today.

**Status values:** `active` | `inactive`
    """,
    responses={200: {"description": "List of price entries"}},
)
def list_pricing(
    product_id: Optional[str] = Query(None, description="Filter by product ID e.g. fibre-1g, mob-5g-unlimited"),
    active_only: bool = Query(False, description="If true, return only entries valid for today's date"),
    username: str = Depends(get_current_user)
):
    with db() as conn:
        q = """
            SELECT p.*, pr.name as product_name FROM pricing p
            JOIN products pr ON pr.id = p.product_id
        """
        params = []
        conditions = []
        if product_id:
            conditions.append("p.product_id=?")
            params.append(product_id)
        if active_only:
            today = date.today().isoformat()
            conditions.append("p.status='active' AND p.effective_from<=? AND (p.effective_to IS NULL OR p.effective_to='' OR p.effective_to>=?)")
            params += [today, today]
        if conditions:
            q += " WHERE " + " AND ".join(conditions)
        q += " ORDER BY pr.name, p.effective_from DESC"
        rows = conn.execute(q, params).fetchall()
    return [{
        "id": r["id"], "product_id": r["product_id"], "product_name": r["product_name"],
        "version": r["version"], "price": r["price"],
        "effective_from": r["effective_from"], "effective_to": r["effective_to"],
        "status": r["status"], "notes": r["notes"],
        "created_by": r["created_by"], "created_at": r["created_at"],
    } for r in rows]


@app.post(
    "/api/pricing",
    response_model=PricingOut,
    status_code=201,
    tags=["Pricing"],
    summary="Add a new price entry for a product",
    description="""
Add a versioned price entry for a product.

**Field types — important for automated testing:**
- `product_id` → **string** — must be a valid ID from `GET /api/products/ids`
- `price` → **number** (float) — e.g. `44.90`, never a string
- `effective_from` → **string** in `YYYY-MM-DD` format — e.g. `"2025-01-01"`
- `effective_to` → **string** in `YYYY-MM-DD` format, or `null` for open-ended
- `status` → **string** — exactly `"active"` or `"inactive"`, never `true`/`false`
- `version` → **string** — e.g. `"v1.0"`, `"v2.1-promo"`

Multiple entries can exist per product. The **latest active entry valid for today** is used at order time.
    """,
    responses={
        201: {"description": "Price entry created"},
        404: {"description": "Product not found — use GET /api/products/ids for valid IDs"},
        422: {"description": "Validation error — invalid date format, invalid status, or price < 0"},
    },
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "examples": {
                        "fibre_price": {
                            "summary": "New price for Fibre 1 Gbit/s",
                            "value": {
                                "product_id": "fibre-1g",
                                "version": "v2.0",
                                "price": 44.90,
                                "effective_from": "2025-01-01",
                                "effective_to": None,
                                "status": "active",
                                "notes": "Standard pricing 2025"
                            }
                        },
                        "promo_price": {
                            "summary": "Promotional price with end date",
                            "value": {
                                "product_id": "mob-5g-unlimited",
                                "version": "v1.1-promo",
                                "price": 29.90,
                                "effective_from": "2025-03-01",
                                "effective_to": "2025-05-31",
                                "status": "active",
                                "notes": "Spring promo — limited time"
                            }
                        }
                    }
                }
            }
        }
    },
)
def add_pricing(body: PricingIn, username: str = Depends(get_current_user)):
    now = datetime.utcnow().isoformat()
    with db() as conn:
        if not conn.execute("SELECT id FROM products WHERE id=?", (body.product_id,)).fetchone():
            valid_ids = [r[0] for r in conn.execute(
                "SELECT id FROM products WHERE active=1 ORDER BY id"
            ).fetchall()]
            raise HTTPException(
                404,
                detail=f"Product '{body.product_id}' not found. "
                       f"Valid product_id values are: {', '.join(valid_ids)}. "
                       f"Tip: call GET /api/products/ids to discover all valid IDs."
            )
        cur = conn.execute(
            "INSERT INTO pricing (product_id,version,price,effective_from,effective_to,status,notes,created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (body.product_id, body.version, body.price, body.effective_from,
             body.effective_to or None, body.status, body.notes, username, now)
        )
        pid = cur.lastrowid
        row = conn.execute(
            "SELECT p.*, pr.name as product_name FROM pricing p JOIN products pr ON pr.id=p.product_id WHERE p.id=?",
            (pid,)
        ).fetchone()
    return {
        "id": row["id"], "product_id": row["product_id"], "product_name": row["product_name"],
        "version": row["version"], "price": row["price"],
        "effective_from": row["effective_from"], "effective_to": row["effective_to"],
        "status": row["status"], "notes": row["notes"],
        "created_by": row["created_by"], "created_at": row["created_at"],
    }


@app.put(
    "/api/pricing/{pricing_id}",
    response_model=PricingOut,
    tags=["Pricing"],
    summary="Update an existing price entry",
    description="Update any field of an existing price entry by its numeric ID. The `product_id` cannot be changed — create a new entry instead.",
    responses={
        200: {"description": "Price entry updated"},
        404: {"description": "Price entry not found"},
    },
)
def update_pricing(pricing_id: int, body: PricingIn, username: str = Depends(get_current_user)):
    with db() as conn:
        if not conn.execute("SELECT id FROM pricing WHERE id=?", (pricing_id,)).fetchone():
            raise HTTPException(404, detail="Price entry not found")
        conn.execute(
            "UPDATE pricing SET version=?,price=?,effective_from=?,effective_to=?,status=?,notes=? WHERE id=?",
            (body.version, body.price, body.effective_from,
             body.effective_to or None, body.status, body.notes, pricing_id)
        )
        row = conn.execute(
            "SELECT p.*, pr.name as product_name FROM pricing p JOIN products pr ON pr.id=p.product_id WHERE p.id=?",
            (pricing_id,)
        ).fetchone()
    return {
        "id": row["id"], "product_id": row["product_id"], "product_name": row["product_name"],
        "version": row["version"], "price": row["price"],
        "effective_from": row["effective_from"], "effective_to": row["effective_to"],
        "status": row["status"], "notes": row["notes"],
        "created_by": row["created_by"], "created_at": row["created_at"],
    }


@app.delete(
    "/api/pricing/{pricing_id}",
    tags=["Pricing"],
    summary="Delete a price entry",
    description="Permanently deletes a price entry. If this was the only entry for a product, that product will have no price and orders will be blocked until a new entry is added.",
    responses={
        200: {"description": "Entry deleted"},
        404: {"description": "Price entry not found"},
    },
)
def delete_pricing(pricing_id: int, username: str = Depends(get_current_user)):
    with db() as conn:
        if not conn.execute("SELECT id FROM pricing WHERE id=?", (pricing_id,)).fetchone():
            raise HTTPException(404, detail="Price entry not found")
        conn.execute("DELETE FROM pricing WHERE id=?", (pricing_id,))
    return {"deleted": pricing_id}


# ══════════════════════════════════════════════════════════════════════════════
#  CUSTOMERS
# ══════════════════════════════════════════════════════════════════════════════

@app.get(
    "/api/customers",
    response_model=List[CustomerOut],
    tags=["Customers"],
    summary="List all customers",
    description="Returns all customer records. Use `?q=` to search by name or BPN number.",
    responses={200: {"description": "List of customers"}},
)
def list_customers(
    q: Optional[str] = Query(None, description="Search by customer name or BPN number"),
    username: str = Depends(get_current_user)
):
    with db() as conn:
        if q:
            rows = conn.execute(
                "SELECT * FROM customers WHERE name LIKE ? OR bpn_number LIKE ? ORDER BY name",
                (f"%{q}%", f"%{q}%")
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM customers ORDER BY name").fetchall()
    return [dict(r) for r in rows]


@app.get(
    "/api/customers/{customer_id}",
    response_model=CustomerOut,
    tags=["Customers"],
    summary="Get a customer by ID",
    description="Fetch a single customer record by their numeric database ID. Used by the order detail modal to retrieve full customer info including BPN and address.",
    responses={200: {"description": "Customer found"}, 404: {"description": "Customer not found"}},
)
def get_customer(customer_id: int, username: str = Depends(get_current_user)):
    with db() as conn:
        row = conn.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
    if not row:
        raise HTTPException(404, detail="Customer not found")
    return dict(row)


@app.post(
    "/api/customers",
    response_model=CustomerOut,
    status_code=201,
    tags=["Customers"],
    summary="Create or update a customer (upsert by BPN)",
    description="""
Creates a new customer or updates an existing one matched by `bpn_number`.

**Field types — important for automated testing:**
- All fields are **strings or null**, never objects or booleans
- `bpn_number` → **string** — exactly `BPN` + 6 digits e.g. `"BPN123456"`
- `ssn` → **string or null** — Finnish format `"DDMMYY-XXXX"` e.g. `"150390-1234"`
- `name` → **string** — required
- `address`, `email`, `phone` → **string or null** — all optional

This endpoint is also called automatically inside `POST /api/orders` — you don't need to pre-create customers before placing orders.
    """,
    responses={
        201: {"description": "Customer created or updated"},
        422: {"description": "Validation error — check BPN format and field types"},
    },
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "examples": {
                        "full_customer": {
                            "summary": "Full customer record",
                            "value": {
                                "ssn": "150390-1234",
                                "name": "Matti Virtanen",
                                "bpn_number": "BPN123456",
                                "address": "Mannerheimintie 12, 00100 Helsinki",
                                "email": "matti.virtanen@email.fi",
                                "phone": "+358401234567"
                            }
                        },
                        "minimal_customer": {
                            "summary": "Minimal customer (name + BPN only)",
                            "value": {
                                "ssn": None,
                                "name": "John Smith",
                                "bpn_number": "BPN999001",
                                "address": None,
                                "email": None,
                                "phone": None
                            }
                        }
                    }
                }
            }
        }
    },
)
def create_customer(body: CustomerIn, username: str = Depends(get_current_user)):
    now = datetime.utcnow().isoformat()
    with db() as conn:
        existing = conn.execute("SELECT * FROM customers WHERE bpn_number=?", (body.bpn_number,)).fetchone()
        if existing:
            # Update existing
            conn.execute(
                "UPDATE customers SET ssn=?,name=?,address=?,email=?,phone=? WHERE bpn_number=?",
                (body.ssn, body.name, body.address, body.email, body.phone, body.bpn_number)
            )
            row = conn.execute("SELECT * FROM customers WHERE bpn_number=?", (body.bpn_number,)).fetchone()
        else:
            cur = conn.execute(
                "INSERT INTO customers (ssn,name,bpn_number,address,email,phone,created_at) VALUES (?,?,?,?,?,?,?)",
                (body.ssn, body.name, body.bpn_number, body.address, body.email, body.phone, now)
            )
            row = conn.execute("SELECT * FROM customers WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row)


# ══════════════════════════════════════════════════════════════════════════════
#  AVAILABILITY CHECK
# ══════════════════════════════════════════════════════════════════════════════

@app.get(
    "/api/availability",
    response_model=AvailabilityOut,
    tags=["Availability"],
    summary="Check service availability at an address",
    description="""
Checks whether telecom services are available at a given address.

**Currently mocked** — always returns `available: true` with a deterministic `node_id` derived from the address string (so the same address always returns the same node).

In a production system this would query a GIS / network inventory database to verify fibre drop, cable segment, or mobile coverage at the premises.

Returns:
- `available`: boolean
- `service_types`: list of services available at that address
- `estimated_activation_days`: expected provisioning lead time
- `node_id`: network node identifier for provisioning
    """,
    responses={200: {"description": "Availability result for the given address"}},
)
def check_availability(
    address: str = Query(..., description="Full address string e.g. 'Mannerheimintie 12, 00100 Helsinki'"),
    username: str = Depends(get_current_user)
):
    import hashlib as hl
    # Deterministic mock: derive a node_id from the address
    node_seed = int(hl.md5(address.lower().encode()).hexdigest()[:4], 16)
    node_id = f"HKI-N-{node_seed % 200:03d}"

    return AvailabilityOut(
        address=address,
        available=True,
        service_types=["Fibre Broadband", "Cable Broadband", "Mobile 5G", "Mobile 4G"],
        estimated_activation_days=3,
        node_id=node_id,
        message=f"Service is available at '{address}'. Network node: {node_id}."
    )


# ══════════════════════════════════════════════════════════════════════════════
#  ORDERS (SUBSCRIPTIONS)
# ══════════════════════════════════════════════════════════════════════════════

@app.get(
    "/api/orders",
    response_model=List[OrderOut],
    tags=["Orders"],
    summary="List all subscription orders",
    description="""
Returns all orders sorted by placement date (newest first). This is the data source for the **All Subscription Orders** page in the UI.

**Filters:**
- `?status=pending` — only pending activations
- `?status=active` — only live subscriptions
- `?status=cancelled` — cancelled orders
- `?status=suspended` — suspended subscriptions
- `?customer_id=42` — all orders for a specific customer

Each order includes a `config` JSON object with the product-specific settings captured at order time (e.g. MSISDN, ONT model, MML number).
    """,
    responses={
        200: {"description": "List of orders, newest first"},
        401: {"description": "Unauthorized"},
    },
)
def list_orders(
    status: Optional[str] = Query(None, description="Filter by status: pending | active | suspended | cancelled"),
    customer_id: Optional[int] = Query(None, description="Filter by customer database ID"),
    username: str = Depends(get_current_user)
):
    with db() as conn:
        q = """
            SELECT o.*, p.name as product_name, c.name as customer_name
            FROM orders o
            JOIN products p ON p.id = o.product_id
            JOIN customers c ON c.id = o.customer_id
        """
        params = []
        conditions = []
        if status:
            conditions.append("o.status=?")
            params.append(status)
        if customer_id:
            conditions.append("o.customer_id=?")
            params.append(customer_id)
        if conditions:
            q += " WHERE " + " AND ".join(conditions)
        q += " ORDER BY o.placed_at DESC"
        rows = conn.execute(q, params).fetchall()
    return [{
        "id": r["id"], "order_ref": r["order_ref"],
        "product_id": r["product_id"], "product_name": r["product_name"],
        "customer_id": r["customer_id"], "customer_name": r["customer_name"],
        "price_snapshot": r["price_snapshot"], "status": r["status"],
        "config": json.loads(r["config"]),
        "placed_by": r["placed_by"], "placed_at": r["placed_at"],
        "activated_at": r["activated_at"], "notes": r["notes"],
    } for r in rows]


@app.get(
    "/api/orders/{order_id}",
    response_model=OrderOut,
    tags=["Orders"],
    summary="Get a single order by ID",
    description="""
Fetch full details of one subscription order including the `config` JSON (product-specific settings captured at order time).

Used by the **Order Detail Modal** in the UI to show all fields — MSISDN, ONT model, MML number, toggles etc.
    """,
    responses={
        200: {"description": "Order found"},
        404: {"description": "Order not found"},
    },
)
def get_order(order_id: int, username: str = Depends(get_current_user)):
    with db() as conn:
        row = conn.execute("""
            SELECT o.*, p.name as product_name, c.name as customer_name
            FROM orders o
            JOIN products p ON p.id = o.product_id
            JOIN customers c ON c.id = o.customer_id
            WHERE o.id=?
        """, (order_id,)).fetchone()
    if not row:
        raise HTTPException(404, detail="Order not found")
    return {
        "id": row["id"], "order_ref": row["order_ref"],
        "product_id": row["product_id"], "product_name": row["product_name"],
        "customer_id": row["customer_id"], "customer_name": row["customer_name"],
        "price_snapshot": row["price_snapshot"], "status": row["status"],
        "config": json.loads(row["config"]),
        "placed_by": row["placed_by"], "placed_at": row["placed_at"],
        "activated_at": row["activated_at"], "notes": row["notes"],
    }


@app.post(
    "/api/orders",
    response_model=OrderOut,
    status_code=201,
    tags=["Orders"],
    summary="Place a new subscription order",
    description="""
Places a subscription order for a customer. This is the main ordering endpoint.

**What happens internally:**
1. Product is validated (must be active)
2. BPN format is validated (`BPN` + 6 digits)
3. SSN / address rules are enforced per product category
4. **Latest active price is fetched from the pricing table** and snapshotted
5. Customer is upserted by BPN (created if new, updated if existing)
6. Order is created with status `pending` and a unique `ORD-XXXXXXXX` reference

**Field types — important for automated testing:**
- `product_id` → **string** — must be a valid product ID from `GET /api/products/ids`
- `customer` → **object** `{}` — never a plain string
- `config` → **object** `{}` — never a plain string, use `{}` for empty config
- `notes` → **string or null**

**Validation rules:**
| Field | Mobile | MBB | Prepaid | Cable | Fibre | Streaming |
|-------|:------:|:---:|:-------:|:-----:|:-----:|:---------:|
| `ssn` | ✅ Required | ✅ | ⚪ Optional | ✅ | ✅ | ✅ |
| `address` | ✅ Required | ✅ | ⚪ Optional | ✅ | ✅ | ❌ Not needed |
| `bpn_number` | `BPN` + 6 digits — required for all | | | | | |
    """,
    responses={
        201: {"description": "Order placed — returns full order with generated order_ref"},
        404: {"description": "Product not found or inactive"},
        422: {"description": "Validation error — missing SSN, address, invalid BPN, wrong field types, or no active price"},
    },
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "examples": {
                        "fibre_order": {
                            "summary": "Fibre 1 Gbit/s order",
                            "value": {
                                "product_id": "fibre-1g",
                                "customer": {
                                    "ssn": "150390-1234",
                                    "name": "Matti Virtanen",
                                    "bpn_number": "BPN123456",
                                    "address": "Mannerheimintie 12, 00100 Helsinki",
                                    "email": "matti@email.fi",
                                    "phone": "+358401234567"
                                },
                                "config": {
                                    "ont": "Nokia XS-010X-Q",
                                    "mml": "MML-FI-001234",
                                    "static_ip": False,
                                    "ipv6": True
                                },
                                "notes": "Morning installation preferred"
                            }
                        },
                        "mobile_order": {
                            "summary": "5G Unlimited mobile order",
                            "value": {
                                "product_id": "mob-5g-unlimited",
                                "customer": {
                                    "ssn": "010185-5678",
                                    "name": "Sari Korhonen",
                                    "bpn_number": "BPN654321",
                                    "address": "Aleksanterinkatu 5, 00100 Helsinki"
                                },
                                "config": {
                                    "esim": False,
                                    "roaming": True,
                                    "voicemail": True,
                                    "data_alert": "Both (75% & 90%)"
                                },
                                "notes": ""
                            }
                        },
                        "prepaid_order": {
                            "summary": "Tourist SIM prepaid (no SSN or address required)",
                            "value": {
                                "product_id": "pre-tourist",
                                "customer": {
                                    "ssn": None,
                                    "name": "John Smith",
                                    "bpn_number": "BPN999001",
                                    "address": None
                                },
                                "config": {
                                    "topup": "10",
                                    "eu_roaming": True
                                },
                                "notes": ""
                            }
                        },
                        "streaming_order": {
                            "summary": "Netflix streaming (no address required)",
                            "value": {
                                "product_id": "stream-netflix",
                                "customer": {
                                    "ssn": "150390-1234",
                                    "name": "Matti Virtanen",
                                    "bpn_number": "BPN123456",
                                    "address": None
                                },
                                "config": {
                                    "account_email": "matti@email.fi",
                                    "devices": "2 devices",
                                    "parental": False,
                                    "downloads": True
                                },
                                "notes": ""
                            }
                        }
                    }
                }
            }
        }
    },
)
def place_order(body: OrderIn, username: str = Depends(get_current_user)):
    now = datetime.utcnow().isoformat()

    with db() as conn:
        # 1. Validate product
        prod_row = conn.execute("SELECT * FROM products WHERE id=? AND active=1", (body.product_id,)).fetchone()
        if not prod_row:
            raise HTTPException(404, detail="Product not found or inactive")

        cat_key = prod_row["category_key"]
        is_prepaid   = cat_key == "prepaid"
        is_streaming = cat_key == "streaming"

        # 2. Validate BPN
        import re
        if not re.match(r'^BPN\d{6}$', body.customer.bpn_number):
            raise HTTPException(422, detail="BPN Number must be BPN + exactly 6 digits (e.g. BPN123456)")

        # 3. SSN required unless prepaid
        if not is_prepaid and not body.customer.ssn:
            raise HTTPException(422, detail=f"SSN is required for {prod_row['category']} products")

        # 4. Address required unless prepaid/streaming
        if not is_prepaid and not is_streaming and not body.customer.address:
            raise HTTPException(422, detail=f"Address is required for {prod_row['category']} products")

        # 5. Fetch latest active price
        active_price = get_active_price(conn, body.product_id)
        if active_price is None:
            raise HTTPException(422, detail="No active price found for this product. Please configure pricing first.")

        # 6. Upsert customer
        existing = conn.execute("SELECT * FROM customers WHERE bpn_number=?", (body.customer.bpn_number,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE customers SET ssn=?,name=?,address=?,email=?,phone=? WHERE bpn_number=?",
                (body.customer.ssn, body.customer.name, body.customer.address,
                 body.customer.email, body.customer.phone, body.customer.bpn_number)
            )
            customer_id = existing["id"]
        else:
            cur = conn.execute(
                "INSERT INTO customers (ssn,name,bpn_number,address,email,phone,created_at) VALUES (?,?,?,?,?,?,?)",
                (body.customer.ssn, body.customer.name, body.customer.bpn_number,
                 body.customer.address, body.customer.email, body.customer.phone, now)
            )
            customer_id = cur.lastrowid

        # 7. Insert order
        order_ref = generate_order_ref()
        cur = conn.execute(
            "INSERT INTO orders (order_ref,product_id,customer_id,price_snapshot,status,config,placed_by,placed_at,notes) VALUES (?,?,?,?,?,?,?,?,?)",
            (order_ref, body.product_id, customer_id, active_price,
             "pending", json.dumps(body.config), username, now, body.notes)
        )
        order_id = cur.lastrowid

        row = conn.execute("""
            SELECT o.*, p.name as product_name, c.name as customer_name
            FROM orders o
            JOIN products p ON p.id = o.product_id
            JOIN customers c ON c.id = o.customer_id
            WHERE o.id=?
        """, (order_id,)).fetchone()

    return {
        "id": row["id"], "order_ref": row["order_ref"],
        "product_id": row["product_id"], "product_name": row["product_name"],
        "customer_id": row["customer_id"], "customer_name": row["customer_name"],
        "price_snapshot": row["price_snapshot"], "status": row["status"],
        "config": json.loads(row["config"]),
        "placed_by": row["placed_by"], "placed_at": row["placed_at"],
        "activated_at": row["activated_at"], "notes": row["notes"],
    }


@app.patch(
    "/api/orders/{order_id}/status",
    tags=["Orders"],
    summary="Update subscription order status",
    description="""
Transitions an order to a new status. Used by the UI's Activate / Suspend / Resume / Cancel buttons.

**Allowed transitions:**

```
pending  ──▶  active      (agent activates the service)
active   ──▶  suspended   (temporary suspension)
suspended──▶  active      (resume)
any      ──▶  cancelled   (irreversible cancel)
```

When transitioning to `active`, the `activated_at` timestamp is automatically recorded.

**Allowed values for `new_status`:** `pending` | `active` | `suspended` | `cancelled`
    """,
    responses={
        200: {"description": "Status updated successfully"},
        404: {"description": "Order not found"},
        422: {"description": "Invalid status value"},
    },
)
def update_order_status(
    order_id: int,
    new_status: str = Query(..., description="New status: pending | active | suspended | cancelled"),
    username: str = Depends(get_current_user)
):
    allowed = {"pending", "active", "cancelled", "suspended"}
    if new_status not in allowed:
        raise HTTPException(422, detail=f"Status must be one of: {', '.join(allowed)}")
    now = datetime.utcnow().isoformat()
    with db() as conn:
        row = conn.execute("SELECT id FROM orders WHERE id=?", (order_id,)).fetchone()
        if not row:
            raise HTTPException(404, detail="Order not found")
        activated_at = now if new_status == "active" else None
        if new_status == "active":
            conn.execute("UPDATE orders SET status=?, activated_at=? WHERE id=?", (new_status, now, order_id))
        else:
            conn.execute("UPDATE orders SET status=? WHERE id=?", (new_status, order_id))
    return {"order_id": order_id, "status": new_status, "updated_at": now}


# ══════════════════════════════════════════════════════════════════════════════
#  STATS
# ══════════════════════════════════════════════════════════════════════════════

@app.get(
    "/api/stats",
    tags=["Stats"],
    summary="Get dashboard KPI statistics",
    description="""
Returns aggregated statistics used by the dashboard stat chips in the UI.

| Field | Description |
|-------|-------------|
| `total_products` | Count of active products in the catalog |
| `total_orders` | Total orders ever placed (all statuses) |
| `active_orders` | Orders with status = `active` |
| `pending_orders` | Orders with status = `pending` (awaiting activation) |
| `total_customers` | Unique customer records |
| `monthly_revenue` | Sum of `price_snapshot` for all `active` orders (€/month) |
| `price_entries` | Total versioned price entries across all products |
    """,
    responses={200: {"description": "Dashboard statistics"}},
)
def get_stats(username: str = Depends(get_current_user)):
    with db() as conn:
        total_products  = conn.execute("SELECT COUNT(*) FROM products WHERE active=1").fetchone()[0]
        total_orders    = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        active_orders   = conn.execute("SELECT COUNT(*) FROM orders WHERE status='active'").fetchone()[0]
        pending_orders  = conn.execute("SELECT COUNT(*) FROM orders WHERE status='pending'").fetchone()[0]
        total_customers = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        total_revenue   = conn.execute("SELECT COALESCE(SUM(price_snapshot),0) FROM orders WHERE status='active'").fetchone()[0]
        price_entries   = conn.execute("SELECT COUNT(*) FROM pricing").fetchone()[0]
    return {
        "total_products": total_products,
        "total_orders": total_orders,
        "active_orders": active_orders,
        "pending_orders": pending_orders,
        "total_customers": total_customers,
        "monthly_revenue": round(total_revenue, 2),
        "price_entries": price_entries,
    }


# ── Swagger security + tag ordering ──────────────────────────────────────────
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=API_TITLE,
        version=app.version,
        description=app.description,
        routes=app.routes,
        tags=tags_metadata,
    )
    schema.setdefault("components", {})
    schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": (
                f"**{PROJECT_NAME} API — How to get a token:**\n\n"
                "1. `POST /auth/register` — create an account\n"
                "2. `POST /auth/login` — copy the `access_token`\n"
                "3. Paste it here (without the word 'Bearer')\n\n"
                "Tokens expire after 60 minutes."
            ),
        }
    }
    # Apply BearerAuth security to all /api/* and non-auth routes
    for path, methods in schema.get("paths", {}).items():
        if path.startswith("/auth"):
            continue
        for method_data in methods.values():
            method_data["security"] = [{"BearerAuth": []}]

    # Inject Swagger UI custom CSS for Electric Violet branding
    schema["x-logo"] = {
        "url": "",
        "altText": PROJECT_NAME
    }
    schema["info"]["x-project-name"] = PROJECT_NAME
    schema["info"]["x-primary-color"] = PRIMARY_COLOR
    app.openapi_schema = schema
    return app.openapi_schema

app.openapi = custom_openapi



# ── Project Config API ────────────────────────────────────────────────────────
@app.get("/api/config", include_in_schema=False)
def get_project_config():
    """Return project config for the UI (public, no auth required)."""
    return {
        "project_name": PROJECT_NAME,
        "project_subtitle": PROJECT_SUBTITLE,
        "environment": PROJECT_ENV,
        "primary_color": PRIMARY_COLOR,
        "primary_dark": PRIMARY_DARK,
    }


# ── Swagger UI custom CSS (Electric Violet theme) ─────────────────────────────
SWAGGER_CSS = f"""
.swagger-ui .topbar {{ background: linear-gradient(135deg, {PRIMARY_COLOR}, {PRIMARY_DARK}) !important; }}
.swagger-ui .topbar-wrapper img {{ display: none; }}
.swagger-ui .topbar-wrapper::before {{
    content: "📡 {PROJECT_NAME} — API Documentation";
    color: white;
    font-weight: 700;
    font-size: 1.1rem;
    font-family: 'DM Sans', system-ui, sans-serif;
    letter-spacing: 0.02em;
}}
.swagger-ui .topbar .download-url-wrapper input[type=text] {{
    border: 1px solid rgba(255,255,255,.4) !important;
    background: rgba(255,255,255,.1) !important;
    color: white !important;
    border-radius: 8px !important;
}}
.swagger-ui .btn.authorize {{
    background: linear-gradient(135deg, {PRIMARY_COLOR}, {PRIMARY_DARK}) !important;
    border-color: {PRIMARY_COLOR} !important;
    color: white !important;
    border-radius: 8px !important;
}}
.swagger-ui .opblock-tag {{
    border-bottom: 1px solid rgba(153,10,227,.2) !important;
}}
.swagger-ui .opblock-tag:hover {{
    background: rgba(153,10,227,.04) !important;
}}
.swagger-ui .opblock.opblock-post .opblock-summary-method {{
    background: {PRIMARY_COLOR} !important;
}}
.swagger-ui section.models {{ border: 1px solid rgba(153,10,227,.2) !important; }}
.swagger-ui section.models h4 {{ background: rgba(153,10,227,.06) !important; }}
"""

@app.get("/static/swagger-custom.css", include_in_schema=False)
def swagger_custom_css():
    from fastapi.responses import Response
    return Response(content=SWAGGER_CSS, media_type="text/css")


# ── Override Swagger UI to inject custom CSS + project name ──────────────────
from fastapi.openapi.docs import get_swagger_ui_html

@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui():
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title=f"{PROJECT_NAME} — API Documentation",
        swagger_css_url="/static/swagger-custom.css",
        swagger_favicon_url="",
    )

# ── Web UI ────────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index():
    index_path = os.path.join(static_dir, "index.html")
    if not os.path.exists(index_path):
        return HTMLResponse(f"<h1>{PROJECT_NAME} BSS Portal</h1><p>Place index.html in the static/ folder.</p>")
    with open(index_path, "r", encoding="utf-8") as f:
        html = f.read()
    html = html.replace("__PROJECT_NAME__",     PROJECT_NAME)
    html = html.replace("__PROJECT_SUBTITLE__", PROJECT_SUBTITLE)
    html = html.replace("__PROJECT_ENV__",      PROJECT_ENV)
    return HTMLResponse(content=html)
