# Telia Connect — BSS Portal

Full-stack Telecom BSS portal with FastAPI backend + vanilla JS frontend.

---

## Project Structure

```
telia_bss/
├── main.py               ← FastAPI backend (all APIs)
├── requirements.txt      ← Python dependencies
├── telia_bss.db          ← SQLite database (auto-created on first run)
└── static/
    └── index.html        ← Frontend SPA (served by FastAPI at /)
```

---

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Run the server
uvicorn main:app --reload

# 3. Open in browser
#    UI:      http://localhost:8006
#    API docs: http://localhost:8006/docs
```

**Default credentials** — register any user via the UI or API. No seed users exist; create one via `POST /auth/register`.

---

## API Endpoints

### Auth
| Method | Path | Description |
|--------|------|-------------|
| POST | `/auth/register` | Register a new user |
| POST | `/auth/login` | Login → JWT token |
| GET  | `/auth/me` | Current user info |

### Products
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/products` | List all products (with active price) |
| GET | `/api/products/{id}` | Get single product |

Query params: `?category=mobile|mbb|prepaid|cable|fibre|streaming`, `?active_only=true`

### Pricing
| Method | Path | Description |
|--------|------|-------------|
| GET    | `/api/pricing` | List all price entries |
| POST   | `/api/pricing` | Add new price entry |
| PUT    | `/api/pricing/{id}` | Update a price entry |
| DELETE | `/api/pricing/{id}` | Delete a price entry |

Query params: `?product_id=...`, `?active_only=true`

**Price resolution at order time:** The API fetches the latest price entry where:
- `status = 'active'`
- `effective_from <= today`
- `effective_to IS NULL OR effective_to >= today`

### Customers
| Method | Path | Description |
|--------|------|-------------|
| GET  | `/api/customers` | List customers (search: `?q=name`) |
| GET  | `/api/customers/{id}` | Get customer |
| POST | `/api/customers` | Create or upsert by BPN number |

### Orders
| Method | Path | Description |
|--------|------|-------------|
| GET   | `/api/orders` | List orders (`?status=pending|active|cancelled`) |
| GET   | `/api/orders/{id}` | Get single order |
| POST  | `/api/orders` | **Place a new order** (validates + snapshots price) |
| PATCH | `/api/orders/{id}/status?new_status=active` | Activate / cancel an order |

### Availability
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/availability?address=...` | Check address availability (mocked → always available) |

### Stats
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/stats` | Dashboard statistics |

---

## Order Validation Rules

| Field | Mobile | MBB | Prepaid | Cable | Fibre | Streaming |
|-------|--------|-----|---------|-------|-------|-----------|
| SSN   | Required | Required | Optional | Required | Required | Required |
| Address | Required | Required | Optional | Required | Required | Not needed |
| BPN   | Required (BPN + 6 digits) | ← same for all → |

---

## Product Categories & Config Fields

| Category | config_type | Key Config Fields |
|----------|-------------|-------------------|
| Mobile Subscription (5G/4G) | `mobile` | MSISDN, ICC-ID, IMSI, eSIM, roaming, CLIR, VoIP, data alerts |
| Mobile Broadband | `mobile_broadband` | MSISDN, ICC-ID, APN, router model, static IP, IPv6 |
| Mobile Prepaid | `prepaid` | ICC-ID, initial top-up, auto-renewal, EU roaming |
| Cable Broadband | `cable` | CPE model, MML Number, Node ID, installation date, static IP |
| Fibre Broadband | `fibre` | ONT model, MML Number, OLT/PON port, VLAN ID, splicing, install date |
| Streaming Service | `streaming` | Account email, device limit, parental controls, downloads |

---

## Database Schema

```sql
users        -- username, password_hash, role
products     -- id, name, category, category_key, speed, config_type, features
pricing      -- product_id, version, price, effective_from, effective_to, status, notes
customers    -- ssn, name, bpn_number, address, email, phone
orders       -- order_ref, product_id, customer_id, price_snapshot, status, config (JSON)
```

---

## Place an Order — Example cURL

```bash
# 1. Register
curl -X POST http://localhost:8006/auth/register \
  -H "Content-Type: application/json" \
  -d '{"username":"agent1","password":"secret123"}'

# 2. Login
curl -X POST http://localhost:8006/auth/login \
  -d "username=agent1&password=secret123"
# → copy access_token

# 3. Place Order
curl -X POST http://localhost:8006/api/orders \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "product_id": "fibre-1g",
    "customer": {
      "ssn": "150390-1234",
      "name": "Matti Virtanen",
      "bpn_number": "BPN123456",
      "address": "Mannerheimintie 12, 00100 Helsinki"
    },
    "config": {
      "ont": "Nokia XS-010X-Q",
      "mml": "MML-FI-001234",
      "static_ip": false,
      "ipv6": true
    }
  }'
```
