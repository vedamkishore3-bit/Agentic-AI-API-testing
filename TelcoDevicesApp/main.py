"""
appl/main.py  —  Phone Inventory REST API  v3.0
SQLite-backed CRUD API with JWT Bearer Token Authentication.

AUTH FLOW:
  1. POST /auth/register  → create a user account
  2. POST /auth/login     → get a JWT access token
  3. Use token in header: Authorization: Bearer <token>
  4. All /api/phones/* routes require a valid token

QUICK START (no auth):
  POST /auth/register  {"username": "admin", "password": "secret123"}
  POST /auth/login     {"username": "admin", "password": "secret123"}
  → copy the access_token from response
  → set header: Authorization: Bearer <access_token>
"""

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Depends, status
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timedelta
import sqlite3, os, hashlib, hmac, json, base64, time

# ── App ───────────────────────────────────────────────────────────────────────
from fastapi.openapi.utils import get_openapi
import json as _json, pathlib as _pathlib

# ── Load project config ───────────────────────────────────────────────────────
_CONFIG_FILE = _pathlib.Path(__file__).parent / "config.json"
try:
    with open(_CONFIG_FILE) as _cf:
        _CFG = _json.load(_cf)
except Exception:
    _CFG = {}

PROJECT_NAME    = _CFG.get("project", {}).get("name", "Device Management")
PROJECT_SUBTITLE= _CFG.get("project", {}).get("subtitle", "Phone Inventory Portal")
PROJECT_ENV     = _CFG.get("project", {}).get("environment", "PROD")
API_TITLE       = _CFG.get("api", {}).get("title", f"{PROJECT_NAME} API")
PRIMARY_COLOR   = _CFG.get("branding", {}).get("primary_color", "#990AE3")
PRIMARY_DARK    = _CFG.get("branding", {}).get("primary_dark", "#791F82")

app = FastAPI(
    title=API_TITLE,
    description="""
## Phone Inventory API  v3.1

Full CRUD REST API for managing phone inventory with JWT auth and binary image storage.

---

### Authentication Flow

1. `POST /auth/register` — create a user account
2. `POST /auth/login` — returns `access_token`
3. Click **Authorize** button above and paste the token
4. All `/api/phones/*` calls now include auth automatically

Tokens expire after **60 minutes**.

---

### Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| POST | `/auth/register` | No | Create user |
| POST | `/auth/login` | No | Get JWT token |
| GET | `/auth/me` | Yes | Current user |
| POST | `/api/phones` | Yes | Create phone + image |
| GET | `/api/phones` | Yes | List all phones |
| GET | `/api/phones/{seq_no}` | Yes | Get single phone |
| PUT | `/api/phones/{seq_no}` | Yes | Update phone + image |
| DELETE | `/api/phones/{seq_no}` | Yes | Delete one phone |
| DELETE | `/api/phones` | Yes | Delete all phones |
| GET | `/api/phones/{seq_no}/image` | Yes | Get raw image binary |

---

### Image Handling

- Upload: `POST` or `PUT` via `multipart/form-data` with `phone_image` file field
- Retrieve: `GET /api/phones/{seq_no}/image` returns raw bytes with correct Content-Type
- Replace: `PUT` with new `phone_image` file
- Remove: `PUT` with `clear_image=true`
- Formats: JPEG, PNG, WebP, GIF, BMP

---

### PUT Update Behaviour

| phone_image | clear_image | Result |
|-------------|-------------|--------|
| empty | false | Keep existing image unchanged |
| new file | false | Replace with new image |
| empty | true | Remove image entirely |
    """,
    version="3.1.0",
)

# Always store the DB next to main.py regardless of which directory
# uvicorn is launched from — prevents "empty database on restart" issues
_HERE   = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DB_PATH", os.path.join(_HERE, "phones.db"))
SECRET_KEY     = os.getenv("JWT_SECRET", "proj8-super-secret-key-change-in-production")
TOKEN_EXPIRE_M = int(os.getenv("TOKEN_EXPIRE_MINUTES", "60"))

app.mount("/static", StaticFiles(directory=os.path.join(_HERE, "static")), name="static")

oauth2_scheme  = OAuth2PasswordBearer(tokenUrl="/auth/login")


# ── DB ────────────────────────────────────────────────────────────────────────
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS phones (
                seq_no        INTEGER PRIMARY KEY AUTOINCREMENT,
                phone_make    TEXT    NOT NULL,
                model         TEXT    NOT NULL,
                price         REAL    NOT NULL,
                phone_image   BLOB,
                image_mime    TEXT,
                serial_number TEXT    UNIQUE NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                username      TEXT    UNIQUE NOT NULL,
                password_hash TEXT    NOT NULL,
                created_at    TEXT    NOT NULL
            )
        """)

def migrate_db():
    with db() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(phones)").fetchall()]
        if "image_mime" not in cols:
            conn.execute("""
                CREATE TABLE phones_new (
                    seq_no INTEGER PRIMARY KEY AUTOINCREMENT,
                    phone_make TEXT NOT NULL, model TEXT NOT NULL,
                    price REAL NOT NULL, phone_image BLOB,
                    image_mime TEXT, serial_number TEXT UNIQUE NOT NULL
                )
            """)
            conn.execute("""
                INSERT INTO phones_new
                    (seq_no,phone_make,model,price,phone_image,image_mime,serial_number)
                SELECT seq_no,phone_make,model,price,NULL,NULL,serial_number FROM phones
            """)
            conn.execute("DROP TABLE phones")
            conn.execute("ALTER TABLE phones_new RENAME TO phones")

init_db()
migrate_db()


# ── Simple JWT (no external library needed) ───────────────────────────────────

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
    sig = _b64url(
        hmac.new(SECRET_KEY.encode(), f"{header}.{payload}".encode(),
                 hashlib.sha256).digest()
    )
    return f"{header}.{payload}.{sig}"

def verify_token(token: str) -> str:
    """Returns username if valid, raises HTTPException otherwise."""
    try:
        header, payload, sig = token.split(".")
        expected = _b64url(
            hmac.new(SECRET_KEY.encode(), f"{header}.{payload}".encode(),
                     hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig, expected):
            raise ValueError("bad signature")
        data = json.loads(_b64url_decode(payload))
        if data["exp"] < int(time.time()):
            raise ValueError("expired")
        return data["sub"]
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ── Password hashing ──────────────────────────────────────────────────────────

def hash_password(password: str) -> str:
    return hashlib.sha256((SECRET_KEY + password).encode()).hexdigest()

def verify_password(password: str, hashed: str) -> bool:
    return hmac.compare_digest(hash_password(password), hashed)


# ── Auth dependency ───────────────────────────────────────────────────────────

def get_current_user(token: str = Depends(oauth2_scheme)) -> str:
    return verify_token(token)


# ── Schemas ───────────────────────────────────────────────────────────────────

class UserRegister(BaseModel):
    username: str
    password: str

class TokenOut(BaseModel):
    access_token: str
    token_type:   str = "bearer"
    expires_in:   int

class PhoneOut(BaseModel):
    seq_no:        int
    phone_make:    str
    model:         str
    price:         float
    serial_number: str
    has_image:     bool


# ── Auth routes ───────────────────────────────────────────────────────────────

@app.post(
    "/auth/register",
    status_code=201,
    summary="Register a new user",
    description="Create a new user account. Username must be unique.",
    tags=["Auth"]
)
def register(body: UserRegister):
    try:
        with db() as conn:
            conn.execute(
                "INSERT INTO users (username, password_hash, created_at) VALUES (?,?,?)",
                (body.username, hash_password(body.password),
                 datetime.utcnow().isoformat())
            )
    except sqlite3.IntegrityError:
        raise HTTPException(409, detail=f"Username '{body.username}' already exists")
    return {"message": f"User '{body.username}' registered successfully"}


@app.post(
    "/auth/login",
    response_model=TokenOut,
    summary="Login and get JWT token",
    description="""
Login with username and password to receive a **JWT Bearer token**.

Use the token in subsequent requests:
```
Authorization: Bearer <access_token>
```
Token expires after 60 minutes.
    """,
    tags=["Auth"]
)
def login(form: OAuth2PasswordRequestForm = Depends()):
    with db() as conn:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE username=?", (form.username,)
        ).fetchone()
    if not row or not verify_password(form.password, row["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = create_token(form.username)
    return TokenOut(access_token=token, expires_in=TOKEN_EXPIRE_M * 60)


@app.get(
    "/auth/me",
    summary="Get current user info",
    tags=["Auth"]
)
def me(username: str = Depends(get_current_user)):
    return {"username": username, "authenticated": True}


# ── Phone routes (all protected) ──────────────────────────────────────────────

@app.post(
    "/api/phones",
    response_model=PhoneOut,
    status_code=201,
    summary="Create a new phone record",
    description="**Requires Bearer token.** Send as multipart/form-data with optional image.",
    tags=["Phones"]
)
async def create_phone(
    phone_make:    str                  = Form(...),
    model:         str                  = Form(...),
    price:         float                = Form(...),
    serial_number: str                  = Form(...),
    phone_image:   Optional[UploadFile] = File(None),
    username:      str                  = Depends(get_current_user)
):
    image_data, image_mime = None, None
    if phone_image and phone_image.filename:
        image_data = await phone_image.read()
        image_mime = phone_image.content_type or "image/jpeg"
    try:
        with db() as conn:
            cur = conn.execute(
                "INSERT INTO phones (phone_make,model,price,phone_image,image_mime,serial_number)"
                " VALUES (?,?,?,?,?,?)",
                (phone_make, model, price, image_data, image_mime, serial_number)
            )
            seq_no = cur.lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(409, detail=f"serial_number '{serial_number}' already exists")
    return PhoneOut(seq_no=seq_no, phone_make=phone_make, model=model,
                    price=price, serial_number=serial_number,
                    has_image=image_data is not None)


@app.get(
    "/api/phones",
    response_model=List[PhoneOut],
    summary="List all phones",
    description="**Requires Bearer token.**",
    tags=["Phones"]
)
def list_phones(username: str = Depends(get_current_user)):
    with db() as conn:
        rows = conn.execute(
            "SELECT seq_no,phone_make,model,price,serial_number,phone_image"
            " FROM phones ORDER BY seq_no"
        ).fetchall()
    return [PhoneOut(seq_no=r["seq_no"], phone_make=r["phone_make"],
                     model=r["model"], price=r["price"],
                     serial_number=r["serial_number"],
                     has_image=r["phone_image"] is not None) for r in rows]


@app.get(
    "/api/phones/{seq_no}",
    response_model=PhoneOut,
    summary="Get a single phone",
    description="**Requires Bearer token.**",
    tags=["Phones"]
)
def get_phone(seq_no: int, username: str = Depends(get_current_user)):
    with db() as conn:
        row = conn.execute(
            "SELECT seq_no,phone_make,model,price,serial_number,phone_image"
            " FROM phones WHERE seq_no=?", (seq_no,)
        ).fetchone()
    if not row:
        raise HTTPException(404, detail="Phone not found")
    return PhoneOut(seq_no=row["seq_no"], phone_make=row["phone_make"],
                    model=row["model"], price=row["price"],
                    serial_number=row["serial_number"],
                    has_image=row["phone_image"] is not None)


@app.get(
    "/api/phones/{seq_no}/image",
    summary="Get phone image",
    description="**Requires Bearer token.** Returns raw image binary.",
    tags=["Images"]
)
def get_phone_image(seq_no: int, username: str = Depends(get_current_user)):
    with db() as conn:
        row = conn.execute(
            "SELECT phone_image,image_mime FROM phones WHERE seq_no=?", (seq_no,)
        ).fetchone()
    if not row:
        raise HTTPException(404, detail="Phone not found")
    if not row["phone_image"]:
        raise HTTPException(404, detail="No image stored for this phone")
    return Response(content=bytes(row["phone_image"]),
                    media_type=row["image_mime"] or "image/jpeg")


@app.put(
    "/api/phones/{seq_no}",
    response_model=PhoneOut,
    summary="Update a phone record",
    description="""
**Requires Bearer token.** Send as `multipart/form-data`.

#### Fields
| Field | Type | Required | Notes |
|-------|------|----------|-------|
| phone_make | string | Yes | Brand name |
| model | string | Yes | Model name |
| price | float | Yes | Price in USD |
| serial_number | string | Yes | Must be unique |
| phone_image | file | No | Leave empty to keep existing image |
| clear_image | bool | No | Set `true` to remove the existing image |

#### Image behaviour
| phone_image | clear_image | Result |
|-------------|-------------|--------|
| empty | false | Keep existing image |
| new file | false | Replace image |
| empty | true | Remove image |
    """,
    tags=["Phones"]
)
async def update_phone(
    seq_no:        int,
    phone_make:    str                  = Form(...),
    model:         str                  = Form(...),
    price:         float                = Form(...),
    serial_number: str                  = Form(...),
    phone_image:   Optional[UploadFile] = File(None),
    clear_image:   bool                 = Form(False),
    username:      str                  = Depends(get_current_user)
):
    with db() as conn:
        row = conn.execute(
            "SELECT seq_no, phone_image, image_mime FROM phones WHERE seq_no=?",
            (seq_no,)
        ).fetchone()
        if not row:
            raise HTTPException(404, detail="Phone not found")

        # Decide image state
        if clear_image:
            image_data, image_mime = None, None
        elif phone_image and phone_image.filename:
            image_data = await phone_image.read()
            image_mime = phone_image.content_type or "image/jpeg"
        else:
            # Keep existing image
            image_data = row["phone_image"]
            image_mime = row["image_mime"]

        try:
            conn.execute(
                "UPDATE phones SET phone_make=?, model=?, price=?, "
                "serial_number=?, phone_image=?, image_mime=? WHERE seq_no=?",
                (phone_make, model, price, serial_number,
                 image_data, image_mime, seq_no)
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, detail=f"serial_number '{serial_number}' already exists")

    return PhoneOut(seq_no=seq_no, phone_make=phone_make, model=model,
                    price=price, serial_number=serial_number,
                    has_image=image_data is not None)


@app.delete(
    "/api/phones/{seq_no}",
    summary="Delete a phone",
    description="**Requires Bearer token.**",
    tags=["Phones"]
)
def delete_phone(seq_no: int, username: str = Depends(get_current_user)):
    with db() as conn:
        if not conn.execute("SELECT seq_no FROM phones WHERE seq_no=?",
                            (seq_no,)).fetchone():
            raise HTTPException(404, detail="Phone not found")
        conn.execute("DELETE FROM phones WHERE seq_no=?", (seq_no,))
    return {"deleted": seq_no}


@app.delete(
    "/api/phones",
    summary="Delete ALL phones",
    description="**Requires Bearer token.** Irreversible.",
    tags=["Phones"]
)
def delete_all(username: str = Depends(get_current_user)):
    with db() as conn:
        conn.execute("DELETE FROM phones")
    return {"message": "All records deleted"}


# ── Custom OpenAPI schema — adds Authorize button in Swagger ─────────────────
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title       = API_TITLE,
        version     = app.version,
        description = app.description,
        routes      = app.routes,
    )
    # Add Bearer token security scheme
    schema.setdefault("components", {})
    schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type":         "http",
            "scheme":       "bearer",
            "bearerFormat": "JWT",
            "description":  "Paste your JWT token from POST /auth/login here"
        }
    }
    # Apply security to all paths except /auth/*
    for path, methods in schema.get("paths", {}).items():
        if path.startswith("/auth"):
            continue
        for method in methods.values():
            method["security"] = [{"BearerAuth": []}]

    app.openapi_schema = schema
    return app.openapi_schema

app.openapi = custom_openapi



# ── Project Config API ────────────────────────────────────────────────────────
from fastapi.responses import Response as _Response

@app.get("/api/config", include_in_schema=False)
def get_project_config():
    """Return project config for the UI — public, no auth required."""
    return {
        "project_name":    PROJECT_NAME,
        "project_subtitle": PROJECT_SUBTITLE,
        "environment":     PROJECT_ENV,
        "primary_color":   PRIMARY_COLOR,
        "primary_dark":    PRIMARY_DARK,
    }


# ── Swagger UI custom CSS (Electric Violet theme) ─────────────────────────────
_SWAGGER_CSS = f"""
.swagger-ui .topbar {{
    background: linear-gradient(135deg, {PRIMARY_COLOR}, {PRIMARY_DARK}) !important;
}}
.swagger-ui .topbar-wrapper img {{ display: none; }}
.swagger-ui .topbar-wrapper::before {{
    content: "📱 {PROJECT_NAME} — API Documentation";
    color: white;
    font-weight: 700;
    font-size: 1.1rem;
    font-family: 'Segoe UI', system-ui, sans-serif;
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
.swagger-ui .opblock.opblock-post .opblock-summary-method {{
    background: {PRIMARY_COLOR} !important;
}}
"""

@app.get("/static/swagger-custom.css", include_in_schema=False)
def swagger_custom_css():
    return _Response(content=_SWAGGER_CSS, media_type="text/css")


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
    # Inject project name from config.json directly into the HTML at serve time.
    # This means the correct name is in the page before any JS runs — no fetch needed.
    html_path = os.path.join(_HERE, "static", "index.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html = f.read()
    html = html.replace("__PROJECT_NAME__",     PROJECT_NAME)
    html = html.replace("__PROJECT_SUBTITLE__", PROJECT_SUBTITLE)
    html = html.replace("__PROJECT_ENV__",      PROJECT_ENV)
    return HTMLResponse(content=html)
