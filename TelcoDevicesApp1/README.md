# TelcoDevicesApp1 — Phone Inventory API (Agent Set 2)

Standalone FastAPI + SQLite REST API for phone inventory management.
This is the Agent Set 2 instance, running on port 8005.

## Start

```bash
# Using the shared venv (recommended — run install.sh first)
bash TelcoDelarApp/installation/ubuntu/start_agent1_apps.sh

# Or manually
source venv/bin/activate
uvicorn main:app --host 0.0.0.0 --port 8005
```

- Web UI  → http://localhost:8005
- API docs → http://localhost:8005/docs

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
bash TelcoDelarApp/installation/ubuntu/stop_agent1_apps.sh
# or manually:
pkill -f "uvicorn main:app"
```
