"""
rag/app_memory.py
──────────────────────────────────────────────────────────────────────────────
Per-Application Persistent Memory — learns from every run and reuses that
knowledge on subsequent runs.

What gets stored (all in a single SQLite file per application):

  spec_facts      — structural knowledge extracted from the OpenAPI spec:
                    field names, parameter names, endpoint paths, field types.
                    Rebuilt every run from the live spec (always fresh).

  behavioural_facts — things discovered by actually running tests:
                    • enum values observed in real responses
                      (e.g. status ∈ {"active","pending","suspended"})
                    • ID value formats seen in real responses
                      (e.g. serial_number looks like "SN-XXXXXX-NN")
                    • fields that are server-generated (don't send in POST)
                    • cross-endpoint dependencies (product_id comes from
                      GET /api/products/ids, not invented)

  field_aliases   — natural-language → spec field name mappings learned
                    over multiple runs:
                    "brand" → "make",  "manufacturer" → "make" etc.
                    Seeded from the spec on first run, expanded from
                    instruction text seen in subsequent runs.

  instruction_vocab — words that have appeared in user instructions and
                    the spec fields they resolved to.  Lets the
                    parse_instructions() function do better fuzzy matching
                    for this specific application over time.

Storage layout:
  applications/<AppName>/memory.db      ← SQLite, one per application
  applications/<AppName>/vectors.json   ← serialised TF-IDF index (optional,
                                          for semantic search over facts)

Usage from agent.py:

    from rag.app_memory import AppMemory

    # Load (or create) at the start of a run
    app_mem = AppMemory.load(config_dir, app_name, loader)

    # Enrich parse_instructions / plan builder
    extra_vars = app_mem.enrich_instruction_vars(instruction_vars)
    aliases    = app_mem.field_aliases_for(loader)
    id_hints   = app_mem.id_format_hints()

    # After each group, observe the results and extract new facts
    app_mem.observe_results(group_results, loader)

    # At the end of the run, save everything back to disk
    app_mem.save()
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

def _infer_id_format(values: list[str]) -> str | None:
    """
    Given a list of observed identifier values, infer the format pattern.
    Returns a human-readable hint string, e.g.:
      "SN-XXXXXX-NN"   from ["SN-888878-34", "SN-000012-01"]
      "BPN######"       from ["BPN100001", "BPN200456"]
      "integer"         from ["1", "42", "107"]
      "UUID"            from ["a1b2c3d4-..."]
    Returns None if sample is too small to infer.
    """
    if not values:
        return None
    samples = [str(v).strip() for v in values if v][:20]
    if not samples:
        return None

    # All numeric integers?
    if all(re.match(r'^\d+$', s) for s in samples):
        return "integer (auto-increment)"

    # UUID pattern?
    if all(re.match(
        r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
        s, re.IGNORECASE) for s in samples):
        return "UUID (hex-dash)"

    # Try to generalise a prefix+suffix pattern from the first sample
    sample = samples[0]
    # Replace digit runs with # and letter runs with X to get a template
    template = re.sub(r'\d+', lambda m: '#' * len(m.group()), sample)
    template = re.sub(r'[A-Za-z]+', lambda m: 'X' * len(m.group()), template)
    # Check if at least half the samples match the same template shape
    matches = sum(
        1 for s in samples
        if len(re.sub(r'\d+', lambda m: '#' * len(m.group()),
                re.sub(r'[A-Za-z]+', lambda m: 'X' * len(m.group()), s))) == len(template)
    )
    if matches >= max(1, len(samples) // 2):
        return template

    return "mixed"


def _extract_enum_candidates(value: Any) -> list[str]:
    """
    Given a field value from a response, extract candidates for enum tracking.
    Only returns values that look like categorical strings (short, no spaces,
    lowercase/uppercase letters, maybe underscores/hyphens).
    """
    if not isinstance(value, str):
        return []
    v = value.strip()
    # Must be short (≤40 chars), no internal spaces that suggest free text,
    # and look like a code/keyword rather than a sentence.
    if len(v) > 40:
        return []
    if v.count(' ') > 1:
        return []
    if re.match(r'^[A-Za-z][A-Za-z0-9_\-\.]*$', v):
        return [v]
    return []


# ──────────────────────────────────────────────────────────────────────────────
# Core class
# ──────────────────────────────────────────────────────────────────────────────

class AppMemory:
    """
    Per-application persistent memory.  One instance per run, backed by
    a SQLite database in the application's config directory.
    """

    DB_FILENAME      = "memory.db"
    SCHEMA_VERSION   = 1

    def __init__(self, db_path: str, app_name: str):
        self.db_path  = db_path
        self.app_name = app_name
        self._conn: sqlite3.Connection | None = None

        # In-memory caches (loaded from DB, flushed on save)
        self._enum_values:   dict[str, set[str]] = {}   # field → {val, ...}
        self._id_formats:    dict[str, str]       = {}   # field → format hint
        self._field_aliases: dict[str, str]       = {}   # alias → canonical
        self._server_fields: set[str]             = set() # auto-generated fields
        self._dep_hints:     dict[str, str]       = {}   # field → "comes from GET /path"
        self._first_run:     bool                 = True
        self._dirty:         bool                 = False

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    @classmethod
    def load(cls, config_dir: str, app_name: str, loader) -> "AppMemory":
        """
        Load (or create) the memory for this application.
        config_dir is the directory containing config.json for this app.
        loader is the already-loaded SpecLoader for this run.
        """
        db_path = os.path.join(config_dir, cls.DB_FILENAME)
        mem     = cls(db_path, app_name)
        mem._open()

        first_run = not mem._has_data()
        mem._first_run = first_run

        if first_run:
            print(f"  📚  AppMemory: first run for '{app_name}' — seeding from spec")
            mem._seed_from_spec(loader)
        else:
            mem._load_from_db()
            # Always refresh spec_facts from the live spec (spec may have changed)
            mem._refresh_spec_facts(loader)
            print(f"  📚  AppMemory: loaded memory for '{app_name}'  "
                  f"({len(mem._enum_values)} enum fields, "
                  f"{len(mem._field_aliases)} aliases, "
                  f"{len(mem._id_formats)} ID formats)")
        return mem

    def save(self):
        """Flush all in-memory facts back to SQLite."""
        if not self._dirty:
            return
        self._persist()
        print(f"  💾  AppMemory: saved ({len(self._enum_values)} enum fields, "
              f"{len(self._field_aliases)} aliases, "
              f"{len(self._id_formats)} ID formats)")
        self._dirty = False

    def close(self):
        if self._conn:
            self._conn.close()
            self._conn = None

    # ── Public enrichment API (called from agent.py) ──────────────────────────

    def enrich_instruction_vars(self, instruction_vars: dict) -> dict:
        """
        Merge persisted knowledge into instruction_vars so the plan builders
        and parse_instructions get richer context for this specific application.

        Adds/enriches:
          field_overrides  — resolved through field_aliases
          _enum_hints      — {field: [known_values]} for fields the AI should
                            use real values for instead of guessing
          _id_formats      — {field: format_hint} for ID fields
          _server_fields   — set of fields to omit from POST bodies
          _dep_hints       — {field: "comes from GET /path"}
        """
        enriched = dict(instruction_vars)

        # Resolve field_overrides through aliases
        fo = dict(enriched.get("field_overrides") or {})
        resolved = {}
        for k, v in fo.items():
            canonical = self._field_aliases.get(k.lower(), k)
            resolved[canonical] = v
        if resolved:
            enriched["field_overrides"] = resolved

        # Inject enum hints (the AI can pick real values instead of guessing)
        if self._enum_values:
            enriched["_enum_hints"] = {
                f: sorted(vals)
                for f, vals in self._enum_values.items()
                if vals
            }

        # Inject ID format hints
        if self._id_formats:
            enriched["_id_formats"] = dict(self._id_formats)

        # Inject server-generated field names (omit from POST bodies)
        if self._server_fields:
            enriched["_server_fields"] = set(self._server_fields)

        # Inject cross-endpoint dependency hints
        if self._dep_hints:
            enriched["_dep_hints"] = dict(self._dep_hints)

        return enriched

    def resolve_field_alias(self, word: str) -> str:
        """
        Map a natural-language word to a canonical spec field name.
        Returns the canonical name if known, otherwise the original word.
        """
        return self._field_aliases.get(word.lower(), word)

    def id_format_hints(self) -> dict[str, str]:
        """Return {field_name: format_hint} for all known ID fields."""
        return dict(self._id_formats)

    def enum_values_for(self, field_name: str) -> list[str]:
        """Return the list of observed enum values for a field, or []."""
        return sorted(self._enum_values.get(field_name.lower(), set()))

    def field_aliases_for_instruction(self, txt: str) -> dict[str, str]:
        """
        Given an instruction string, find all words in it that have a known
        field alias and return {word: canonical_field}.
        Used by parse_instructions to improve field matching.
        """
        words = set(re.findall(r'[a-z]+', txt.lower()))
        return {w: self._field_aliases[w] for w in words if w in self._field_aliases}

    def enrich_system_prompt_section(self) -> str:
        """
        Return a section of text to inject into the system prompt with
        app-specific knowledge (enum values, ID formats, dependencies).
        Returns "" if nothing useful is known yet.
        """
        lines = []

        if self._enum_values:
            lines.append("## APP-SPECIFIC KNOWLEDGE (learned from previous runs)")
            lines.append("")
            lines.append("Known field values (use these exact strings — do NOT invent new ones):")
            for fld, vals in sorted(self._enum_values.items()):
                if vals:
                    lines.append(f"  {fld}: {sorted(vals)}")

        if self._id_formats:
            lines.append("")
            lines.append("Known identifier formats:")
            for fld, fmt in sorted(self._id_formats.items()):
                lines.append(f"  {fld}: {fmt}")

        if self._dep_hints:
            lines.append("")
            lines.append("Cross-endpoint dependencies (fetch these before using them):")
            for fld, hint in sorted(self._dep_hints.items()):
                lines.append(f"  {fld}: {hint}")

        if self._server_fields:
            lines.append("")
            lines.append("Server-generated fields (do NOT include in POST/PUT bodies):")
            lines.append(f"  {sorted(self._server_fields)}")

        return "\n".join(lines) if lines else ""

    # ── Learning: called after each group's results come in ───────────────────

    def observe_results(self, results: list, loader) -> None:
        """
        Scan completed test results and extract new behavioural facts.
        results: list[TestResult] from a completed group.
        loader:  SpecLoader (for field metadata).
        """
        for r in results:
            if r.status != "PASS":
                continue
            self._extract_from_result(r, loader)
        self._dirty = True

    def learn_instruction_alias(self, word: str, canonical_field: str) -> None:
        """
        Record that 'word' in an instruction resolved to 'canonical_field'.
        Called from parse_instructions when a word matches a spec field.
        """
        w = word.lower()
        if w != canonical_field.lower() and w not in self._field_aliases:
            self._field_aliases[w] = canonical_field
            self._dirty = True
            log.debug("AppMemory: alias learned: %s → %s", w, canonical_field)

    # ── Internal: DB management ───────────────────────────────────────────────

    def _open(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._create_schema()

    def _create_schema(self):
        c = self._conn
        c.executescript("""
            CREATE TABLE IF NOT EXISTS meta (
                key   TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS spec_facts (
                endpoint   TEXT NOT NULL,
                fact_type  TEXT NOT NULL,
                fact_key   TEXT NOT NULL,
                fact_value TEXT,
                PRIMARY KEY (endpoint, fact_type, fact_key)
            );

            CREATE TABLE IF NOT EXISTS enum_values (
                field_name TEXT  NOT NULL,
                value      TEXT  NOT NULL,
                seen_count INTEGER DEFAULT 1,
                PRIMARY KEY (field_name, value)
            );

            CREATE TABLE IF NOT EXISTS id_formats (
                field_name TEXT PRIMARY KEY,
                format_hint TEXT NOT NULL,
                sample_count INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS field_aliases (
                alias          TEXT PRIMARY KEY,
                canonical_field TEXT NOT NULL,
                confidence     REAL DEFAULT 1.0
            );

            CREATE TABLE IF NOT EXISTS server_fields (
                field_name TEXT PRIMARY KEY
            );

            CREATE TABLE IF NOT EXISTS dep_hints (
                field_name  TEXT PRIMARY KEY,
                hint        TEXT NOT NULL
            );
        """)
        c.execute(
            "INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)",
            (str(self.SCHEMA_VERSION),)
        )
        c.commit()

    def _has_data(self) -> bool:
        row = self._conn.execute(
            "SELECT COUNT(*) as n FROM spec_facts"
        ).fetchone()
        return row["n"] > 0

    def _load_from_db(self):
        c = self._conn

        # enum_values
        for row in c.execute("SELECT field_name, value FROM enum_values"):
            self._enum_values.setdefault(row["field_name"], set()).add(row["value"])

        # id_formats
        for row in c.execute("SELECT field_name, format_hint FROM id_formats"):
            self._id_formats[row["field_name"]] = row["format_hint"]

        # field_aliases
        for row in c.execute("SELECT alias, canonical_field FROM field_aliases"):
            self._field_aliases[row["alias"]] = row["canonical_field"]

        # server_fields
        for row in c.execute("SELECT field_name FROM server_fields"):
            self._server_fields.add(row["field_name"])

        # dep_hints
        for row in c.execute("SELECT field_name, hint FROM dep_hints"):
            self._dep_hints[row["field_name"]] = row["hint"]

    def _persist(self):
        c = self._conn

        # enum_values — upsert
        for field_name, vals in self._enum_values.items():
            for v in vals:
                c.execute("""
                    INSERT INTO enum_values (field_name, value, seen_count)
                    VALUES (?, ?, 1)
                    ON CONFLICT(field_name, value)
                    DO UPDATE SET seen_count = seen_count + 1
                """, (field_name, v))

        # id_formats
        for field_name, fmt in self._id_formats.items():
            c.execute("""
                INSERT OR REPLACE INTO id_formats (field_name, format_hint, sample_count)
                VALUES (?, ?,
                    COALESCE((SELECT sample_count FROM id_formats WHERE field_name=?), 0) + 1)
            """, (field_name, fmt, field_name))

        # field_aliases
        for alias, canonical in self._field_aliases.items():
            c.execute("""
                INSERT OR IGNORE INTO field_aliases (alias, canonical_field)
                VALUES (?, ?)
            """, (alias, canonical))

        # server_fields
        for sf in self._server_fields:
            c.execute("INSERT OR IGNORE INTO server_fields VALUES (?)", (sf,))

        # dep_hints
        for fld, hint in self._dep_hints.items():
            c.execute("""
                INSERT OR REPLACE INTO dep_hints (field_name, hint) VALUES (?, ?)
            """, (fld, hint))

        c.commit()

    # ── Internal: seeding & refreshing ────────────────────────────────────────

    def _seed_from_spec(self, loader):
        """
        On first run: extract everything we can from the spec without
        having executed any tests yet.
        """
        self._refresh_spec_facts(loader)
        self._seed_field_aliases(loader)
        self._seed_dep_hints(loader)
        self._dirty = True
        self._persist()

    def _refresh_spec_facts(self, loader):
        """
        Rebuild spec_facts from the live spec.  Called every run so that
        spec changes are always reflected.
        """
        c = self._conn
        c.execute("DELETE FROM spec_facts")

        for ep in loader.all_endpoints():
            method   = ep.raw["method"].upper()
            path     = ep.raw["path"]
            endpoint = f"{method} {path}"

            # Store field names
            rb     = ep.raw.get("request_body") or {}
            fields = rb.get("fields", [])
            for f in fields:
                c.execute("""
                    INSERT OR REPLACE INTO spec_facts VALUES (?, 'field', ?, NULL)
                """, (endpoint, f))

            # Store path parameters
            for param in (ep.raw.get("parameters") or []):
                c.execute("""
                    INSERT OR REPLACE INTO spec_facts VALUES (?, 'param', ?, NULL)
                """, (endpoint, param))

            # Store required fields
            for req in rb.get("required", []):
                c.execute("""
                    INSERT OR REPLACE INTO spec_facts VALUES (?, 'required', ?, 'true')
                """, (endpoint, req))

        c.commit()

    def _seed_field_aliases(self, loader):
        """
        Seed field_aliases from spec field names by splitting compound names
        into their component words.
        e.g.  serial_number → aliases: serial, number, sn
              phone_image   → aliases: image, photo
              product_id    → aliases: product, pid
        """
        _synonym_map = {
            # generic synonyms for common field-name words
            "serial":       ["serial", "sn", "barcode"],
            "number":       ["number", "num", "no"],
            "make":         ["make", "brand", "manufacturer", "vendor"],
            "model":        ["model", "variant", "edition"],
            "price":        ["price", "cost", "amount", "fee", "rate"],
            "name":         ["name", "title", "label"],
            "status":       ["status", "state", "condition"],
            "category":     ["category", "type", "kind", "class"],
            "image":        ["image", "photo", "picture", "img", "thumbnail"],
            "description":  ["description", "desc", "detail", "info", "note"],
            "email":        ["email", "mail"],
            "phone":        ["phone", "mobile", "tel", "telephone", "msisdn"],
            "address":      ["address", "addr", "location"],
            "quantity":     ["quantity", "qty", "count", "stock"],
            "date":         ["date", "day", "time"],
            "customer":     ["customer", "client", "user", "account"],
            "product":      ["product", "item", "article", "good"],
            "order":        ["order", "subscription", "booking", "purchase"],
        }

        seen_fields: set[str] = set()
        for ep in loader.all_endpoints():
            rb = ep.raw.get("request_body") or {}
            for f in rb.get("fields", []):
                if f in seen_fields:
                    continue
                seen_fields.add(f)
                parts = re.split(r'[_\-\s]+', f.lower())
                for part in parts:
                    if len(part) < 2:
                        continue
                    # Direct word → field alias
                    if part != f.lower():
                        self._field_aliases.setdefault(part, f)
                    # Synonyms
                    for canonical_word, synonyms in _synonym_map.items():
                        if part == canonical_word or part in synonyms:
                            for syn in synonyms:
                                if syn != f.lower():
                                    self._field_aliases.setdefault(syn, f)

    def _seed_dep_hints(self, loader):
        """
        Detect cross-endpoint field dependencies from the spec.
        Heuristic: if a POST body field named X_id (or X_ref, X_code) exists,
        and there is also a GET /api/Xs or GET /api/X endpoint, then
        X_id probably comes from that GET endpoint.
        """
        get_paths = {
            ep.raw["path"].lower()
            for ep in loader.all_endpoints()
            if ep.raw["method"].upper() == "GET"
            and "{" not in ep.raw["path"]
        }

        for ep in loader.all_endpoints():
            if ep.raw["method"].upper() != "POST":
                continue
            rb = ep.raw.get("request_body") or {}
            for f in rb.get("fields", []):
                fl = f.lower()
                # Look for foreign-key-like fields: X_id, X_ref, X_code, X_key
                m = re.match(r'^(.+?)(?:_id|_ref|_code|_key)$', fl)
                if not m:
                    continue
                base = m.group(1)   # e.g. "product" from "product_id"
                # Find a GET endpoint whose path contains this base name
                # Use substring match so "product" matches "/api/products"
                candidates = [
                    p for p in get_paths
                    if base in p.replace('/', ' ').split()
                    or any(seg.startswith(base) for seg in p.split('/') if seg)
                ]
                if candidates:
                    best = min(candidates, key=len)  # shortest = most generic list
                    hint = f"fetch from GET {best} first"
                    self._dep_hints[f] = hint

    # ── Internal: result observation ──────────────────────────────────────────

    def _extract_from_result(self, result, loader):
        """
        Parse a PASS result and extract:
        - enum values from response data
        - ID format patterns from id fields in responses
        - server-generated fields (present in response but NOT in any POST body)
        """
        actual = result.actual or ""
        api    = result.api_name or ""

        # Determine which endpoint this is
        parts = api.strip().split(None, 1)
        if len(parts) != 2:
            return
        method, path = parts[0].upper(), parts[1]

        # Find the matching endpoint chunk
        ep = next(
            (c for c in loader.all_endpoints()
             if c.raw["method"].upper() == method
             and c.raw["path"].lower() == path.lower()),
            None,
        )

        # ── Extract enum values from test_data field ──────────────────────────
        # test_data looks like "serial=SN-001,make=Apple,status=active"
        test_data = result.test_data or ""
        for kv in test_data.split(","):
            kv = kv.strip()
            if "=" not in kv:
                continue
            k, _, v = kv.partition("=")
            k, v = k.strip().lower(), v.strip()
            for candidate in _extract_enum_candidates(v):
                self._enum_values.setdefault(k, set()).add(candidate)

        # ── Extract ID format patterns from 'actual' text ─────────────────────
        # actual looks like "HTTP 201 returned, seq_no=7, ..." or
        #                   "HTTP 200, serial_number=SN-888878-34 confirmed"
        for m in re.finditer(r'(\w+)\s*=\s*([^\s,;]+)', actual):
            fname, fval = m.group(1).lower(), m.group(2).strip().rstrip('.')
            if not fval or fval in ('true', 'false', 'null', 'none'):
                continue
            # Only track format for fields that look like identifiers
            if any(kw in fname for kw in _ID_LIKE_KWS_SET):
                existing = self._id_formats.get(fname)
                fmt      = _infer_id_format([fval])
                if fmt and fmt != "mixed":
                    if existing is None:
                        self._id_formats[fname] = fmt
                    elif existing != fmt:
                        # Keep the more specific one (shorter template = more specific)
                        if len(fmt) <= len(existing):
                            self._id_formats[fname] = fmt

        # ── Detect server-generated fields ────────────────────────────────────
        # If the result is a POST PASS and the actual text mentions a field
        # that is NOT in the spec's request_body fields, it was server-generated.
        if method == "POST" and ep:
            rb           = ep.raw.get("request_body") or {}
            body_fields  = {f.lower() for f in rb.get("fields", [])}
            for m in re.finditer(r'(\w+)\s*=\s*[^\s,;]+', actual):
                fname = m.group(1).lower()
                # Common server-generated field names
                if (fname not in body_fields
                        and fname in {"seq_no", "id", "created_at", "updated_at",
                                      "order_ref", "timestamp", "uuid"}):
                    self._server_fields.add(fname)


# Module-level set used by both AppMemory and agent.py targeted-op logic
_ID_LIKE_KWS_SET = {
    "id", "no", "num", "number", "code", "ref", "key",
    "serial", "msisdn", "iccid", "imsi", "imei",
    "bpn", "sub", "conn", "order", "seq",
    "sku", "barcode", "uuid", "token", "handle", "slug",
}
