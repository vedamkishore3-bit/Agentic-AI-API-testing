"""
port_config.py  —  placed at myproj root
Reads ports.json and returns the port for any named app.

Usage in webapp.py / main.py:
    import sys, pathlib
    sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
    from port_config import get_port

    port = get_port("Orbyt")      # returns e.g. 7860
"""

import json
import pathlib

_PORTS_FILE = pathlib.Path(__file__).parent / "ports.json"


def get_port(app_name: str, fallback: int | None = None) -> int:
    """
    Return the configured port for *app_name* from ports.json.
    Supports both old format  {"App": 8000}
    and new format            {"App": {"port": 8000, "launch": "uvicorn"}}
    """
    try:
        data = json.loads(_PORTS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if fallback is not None:
            return fallback
        raise FileNotFoundError(f"ports.json not found at {_PORTS_FILE}")

    for key, section in data.items():
        if key.startswith("_"):
            continue
        if isinstance(section, dict) and app_name in section:
            val = section[app_name]
            if isinstance(val, dict):
                return int(val["port"])
            return int(val)

    if fallback is not None:
        return fallback

    raise KeyError(f"App '{app_name}' not found in {_PORTS_FILE}")
