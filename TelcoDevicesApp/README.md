# TelcoDevicesApp — Phone Inventory API

Standalone FastAPI + SQLite REST API for phone inventory management.

## Start

```bash
# Using the shared venv (recommended — run install.sh first)
bash TelcoDelarApp/installation/ubuntu/start_apps.sh

# Or manually
source venv/bin/activate
uvicorn main:app --host 0.0.0.0 --port 8000
```

- Web UI  → http://localhost:8000
- API docs → http://localhost:8000/docs

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST   | /api/phones | Create phone |
| GET    | /api/phones | List all |
| GET    | /api/phones/{seq_no} | Get one |
| PUT    | /api/phones/{seq_no} | Update one |
| DELETE | /api/phones/{seq_no} | Delete one |
| DELETE | /api/phones | Delete ALL |

## Schema

```
phones(seq_no, phone_make, model, price, phone_image, serial_number)
```

## Stop

```bash
bash TelcoDelarApp/installation/ubuntu/stop_apps.sh
# or manually:
pkill -f "uvicorn main:app"
```
