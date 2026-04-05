"""
proj8/config_loader.py
Loads and validates config.json. Provides typed access to all settings.
Supports both:
  - Root config:  Orbyt/config.json
  - App configs:  Orbyt/applications/<appname>/config.json
report_dir is always resolved as an absolute path relative to the config file's folder.

AI provider resolution order (first full match wins):
  1. ai_provider block inside the app's own config.json   ← explicit per-app override
  2. ai_provider block in Orbyt/config.json               ← global default for all apps
     (app config can still override individual fields like max_iter)
  3. ValueError with a clear message if neither has required fields
"""

import json, os
from dataclasses import dataclass
from typing import Optional

# Default config — root config.json next to this file
CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.json")

# Root config — always at the Orbyt root, regardless of which app is loaded
ROOT_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

_REQUIRED_AI_FIELDS = ("base_url", "model", "api_key")


def _load_root_ai() -> dict:
    """Read the ai_provider block from Orbyt/config.json, or {} if absent."""
    try:
        with open(ROOT_CONFIG_PATH) as f:
            root = json.load(f)
        return root.get("ai_provider", {})
    except Exception:
        return {}


def _resolve_ai_provider(app_raw: dict) -> tuple[dict, str]:
    """
    Merge app-level and root-level ai_provider configs.
    Returns (merged_dict, source_label) where source_label is used in print_summary.

    Priority:
      - If app config has all three required fields  → use app config only
      - Otherwise                                    → start from root config,
                                                       then apply any app overrides
                                                       (e.g. just max_iter or model)
    """
    app_ai  = app_raw.get("ai_provider", {})
    root_ai = _load_root_ai()

    app_complete = all(app_ai.get(f) for f in _REQUIRED_AI_FIELDS)

    if app_complete:
        return app_ai, "app config.json (override)"

    # Root must at minimum have the three required fields
    root_complete = all(root_ai.get(f) for f in _REQUIRED_AI_FIELDS)
    if not root_complete:
        missing_root = [f for f in _REQUIRED_AI_FIELDS if not root_ai.get(f)]
        missing_app  = [f for f in _REQUIRED_AI_FIELDS if not app_ai.get(f)]
        raise ValueError(
            "No complete AI provider configuration found.\n"
            f"  App config missing : {missing_app}\n"
            f"  Orbyt/config.json missing : {missing_root}\n\n"
            "Fix: either add a full 'ai_provider' block to the app's config.json,\n"
            "     or add a full 'ai_provider' block to Orbyt/config.json."
        )

    # Merge: root is the base, app fields override individual values
    merged = dict(root_ai)
    for k, v in app_ai.items():
        if k != "_comment" and v not in (None, "", {}, []):
            merged[k] = v

    source = "Orbyt/config.json (global)"
    if app_ai:
        overridden = [k for k, v in app_ai.items()
                      if k != "_comment" and v not in (None, "", {}, [])]
        if overridden:
            source = f"Orbyt/config.json + app override ({', '.join(overridden)})"

    return merged, source


@dataclass
class AIConfig:
    base_url:   str
    model:      str
    api_key:    str
    verify_ssl:   bool = False
    max_tokens:   int  = 16000  # used as max_completion_tokens for newer models
    max_iter:     int  = 60
    token_param:  str  = "auto" # "auto" | "max_tokens" | "max_completion_tokens" | "none"
    source:       str  = ""     # where the config came from — shown in print_summary


@dataclass
class TargetConfig:
    base_url:         str
    application_name: str  = ""
    spec_path:        str  = "/openapi.json"
    swagger_url:      str  = ""
    report_dir:       str  = "reports"


@dataclass
class AuthConfig:
    type:            str
    run_auth_tests:  bool          = True
    login_url:       str           = "/auth/login"
    register_url:    Optional[str] = "/auth/register"
    username:        Optional[str] = None
    password:        Optional[str] = None
    token:           Optional[str] = None
    header_name:     Optional[str] = "X-API-Key"
    key:             Optional[str] = None


@dataclass
class Proj8Config:
    ai:         AIConfig
    target:     TargetConfig
    auth:       AuthConfig
    config_dir: str = ""


def load(path: str = CONFIG_PATH) -> Proj8Config:
    path = os.path.abspath(path)

    if not os.path.exists(path):
        raise FileNotFoundError(
            f"Config file not found: {path}\n"
            f"Expected structure: Orbyt/applications/<appname>/config.json"
        )

    config_dir = os.path.dirname(path)

    with open(path) as f:
        raw = json.load(f)

    # ── AI provider (app override → global Orbyt/config.json) ────────────────
    ai_raw, ai_source = _resolve_ai_provider(raw)
    ai = AIConfig(
        base_url   = ai_raw["base_url"],
        model      = ai_raw["model"],
        api_key    = ai_raw["api_key"],
        verify_ssl = ai_raw.get("verify_ssl", False),
        max_tokens  = ai_raw.get("max_tokens", 16000),
        max_iter    = ai_raw.get("max_iter", 60),
        token_param = ai_raw.get("token_param", "auto"),
        source      = ai_source,
    )

    # ── Target API ────────────────────────────────────────────────────────────
    t_raw    = raw.get("target_api", {})
    raw_rdir = t_raw.get("report_dir", "reports")
    abs_rdir = raw_rdir if os.path.isabs(raw_rdir) else os.path.join(config_dir, raw_rdir)
    os.makedirs(abs_rdir, exist_ok=True)

    raw_swagger = t_raw.get("swagger_url", "")
    if raw_swagger and not raw_swagger.startswith("http"):
        raw_swagger = t_raw["base_url"].rstrip("/") + "/" + raw_swagger.lstrip("/")

    target = TargetConfig(
        base_url         = t_raw["base_url"],
        application_name = t_raw.get("application_name", ""),
        spec_path        = t_raw.get("spec_path", "/openapi.json"),
        swagger_url      = raw_swagger,
        report_dir       = abs_rdir,
    )

    # ── Auth ──────────────────────────────────────────────────────────────────
    a_raw          = raw.get("auth", {})
    auth_type      = a_raw.get("type", "none")
    run_auth_tests = a_raw.get("run_auth_tests", True)

    if auth_type == "oauth2_password":
        sec  = a_raw.get("oauth2_password", {})
        auth = AuthConfig(
            type           = "oauth2_password",
            run_auth_tests = run_auth_tests,
            login_url      = sec.get("login_url",    "/auth/login"),
            register_url   = sec.get("register_url", "/auth/register"),
            username       = sec.get("username"),
            password       = sec.get("password"),
        )
    elif auth_type == "bearer_token":
        sec  = a_raw.get("bearer_token", {})
        auth = AuthConfig(type="bearer_token", run_auth_tests=run_auth_tests,
                          token=sec.get("token"))
    elif auth_type == "api_key":
        sec  = a_raw.get("api_key", {})
        auth = AuthConfig(type="api_key", run_auth_tests=run_auth_tests,
                          header_name=sec.get("header_name", "X-API-Key"),
                          key=sec.get("key"))
    elif auth_type == "basic":
        sec  = a_raw.get("basic", {})
        auth = AuthConfig(type="basic", run_auth_tests=run_auth_tests,
                          username=sec.get("username"), password=sec.get("password"))
    else:
        auth = AuthConfig(type="none", run_auth_tests=run_auth_tests)

    return Proj8Config(ai=ai, target=target, auth=auth, config_dir=config_dir)


def print_summary(cfg: Proj8Config):
    name = cfg.target.application_name or os.path.basename(cfg.config_dir)
    print(f"  App     : {name}")
    print(f"  AI      : {cfg.ai.base_url}")
    print(f"  Model   : {cfg.ai.model}")
    print(f"  Target  : {cfg.target.base_url}")
    print(f"  Reports : {cfg.target.report_dir}")
    auth_line = f"  Auth    : {cfg.auth.type}"
    if cfg.auth.username:
        auth_line += f" ({cfg.auth.username})"
    auth_line += f"  [auth_tests={'on' if cfg.auth.run_auth_tests else 'off — skipped'}]"
    print(auth_line)
    print(f"  AI cfg  : {cfg.ai.source}")
