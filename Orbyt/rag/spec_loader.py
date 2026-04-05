"""
proj8/rag/spec_loader.py
──────────────────────────────────────────────────────────────────────────────
RAG Layer 1 — API Specification Ingestion
Fetches OpenAPI spec, parses into chunks, builds TF-IDF vector index.
Supports both application/json and multipart/form-data request bodies.
"""

from __future__ import annotations
import json, math, re, hashlib
from dataclasses import dataclass, field
from typing import Any
import httpx


@dataclass
class Chunk:
    id:     str
    kind:   str        # endpoint | schema | info
    text:   str
    raw:    dict
    tags:   list[str] = field(default_factory=list)
    vector: list[float] = field(default_factory=list)


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())

def _tfidf(tokens: list[str], vocab: dict[str, int], idf: list[float]) -> list[float]:
    tf: dict[int, float] = {}
    for t in tokens:
        idx = vocab.get(t)
        if idx is not None:
            tf[idx] = tf.get(idx, 0) + 1
    total = len(tokens) or 1
    vec = [0.0] * len(vocab)
    for idx, cnt in tf.items():
        vec[idx] = (cnt / total) * idf[idx]
    return vec

def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na  = math.sqrt(sum(x * x for x in a))
    nb  = math.sqrt(sum(x * x for x in b))
    return dot / (na * nb) if na and nb else 0.0


class VectorStore:
    def __init__(self):
        self.chunks: list[Chunk] = []
        self.vocab:  dict[str, int] = {}
        self.idf:    list[float] = []

    def add(self, chunk: Chunk):
        self.chunks.append(chunk)

    def build_index(self):
        docs = [_tokenize(c.text) for c in self.chunks]
        N    = len(docs)
        all_tokens: set[str] = set()
        for d in docs:
            all_tokens.update(d)
        self.vocab = {t: i for i, t in enumerate(sorted(all_tokens))}
        self.idf   = [0.0] * len(self.vocab)
        for d in docs:
            for t in set(d):
                idx = self.vocab.get(t)
                if idx is not None:
                    self.idf[idx] += 1
        for i in range(len(self.idf)):
            self.idf[i] = math.log((N + 1) / (self.idf[i] + 1)) + 1
        for chunk, doc_tokens in zip(self.chunks, docs):
            chunk.vector = _tfidf(doc_tokens, self.vocab, self.idf)

    def search(self, query: str, top_k: int = 5) -> list[Chunk]:
        if not self.chunks:
            return []
        q_vec  = _tfidf(_tokenize(query), self.vocab, self.idf)
        scored = [(c, _cosine(q_vec, c.vector)) for c in self.chunks]
        scored.sort(key=lambda x: x[1], reverse=True)
        return [c for c, _ in scored[:top_k]]


class SpecLoader:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self.store    = VectorStore()
        self.spec:    dict = {}
        self.loaded   = False

    def load(self, spec_path: str = "/openapi.json") -> "SpecLoader":
        try:
            resp = httpx.get(self.base_url + spec_path, timeout=10)
            resp.raise_for_status()
            self.spec = resp.json()
        except Exception as e:
            raise RuntimeError(f"Could not fetch OpenAPI spec from {self.base_url}: {e}")
        self._parse_info()
        self._parse_paths()
        self._parse_schemas()
        self.store.build_index()
        self.loaded = True
        return self

    def retrieve(self, query: str, top_k: int = 5) -> list[Chunk]:
        if not self.loaded:
            raise RuntimeError("Call load() first.")
        return self.store.search(query, top_k)

    def all_endpoints(self) -> list[Chunk]:
        return [c for c in self.store.chunks if c.kind == "endpoint"]

    def endpoint_summary(self) -> str:
        lines = [
            f"API: {self.spec.get('info', {}).get('title', 'Unknown')}",
            f"Version: {self.spec.get('info', {}).get('version', '?')}",
            f"Base URL: {self.base_url}", ""
        ]
        for c in self.all_endpoints():
            lines.append(f"  {c.raw['method'].upper()} {c.raw['path']}")
            lines.append(f"    → {c.raw.get('summary', '')}")
            rb = c.raw.get("request_body")
            if rb:
                lines.append(f"    Body fields: {rb.get('fields', [])}")
                lines.append(f"    Required:    {rb.get('required', [])}")
                lines.append(f"    Multipart:   {rb.get('multipart', False)}")
            for code, desc in c.raw.get("responses", {}).items():
                lines.append(f"    {code}: {desc}")
            lines.append("")
        return "\n".join(lines)

    def _parse_info(self):
        info = self.spec.get("info", {})
        self.store.add(Chunk(
            id="info", kind="info",
            text=f"API: {info.get('title','')}. Version: {info.get('version','')}. {info.get('description','')}",
            raw=info, tags=["info"]
        ))

    def _parse_paths(self):
        schemas = self.spec.get("components", {}).get("schemas", {})
        for path, methods in self.spec.get("paths", {}).items():
            for method, op in methods.items():
                if method not in ("get","post","put","patch","delete"):
                    continue
                summary   = op.get("summary", "")
                params    = [p.get("name") for p in op.get("parameters", [])]
                responses = {code: r.get("description","") for code, r in op.get("responses",{}).items()}

                # Parse request body — support both JSON and multipart
                req_body  = None
                rb        = op.get("requestBody", {})
                content   = rb.get("content", {})
                is_multi  = "multipart/form-data" in content

                if is_multi:
                    form_schema = content["multipart/form-data"].get("schema", {})
                    ref = form_schema.get("$ref", "")
                    if ref:
                        sname       = ref.split("/")[-1]
                        form_schema = schemas.get(sname, {})
                    fields   = list(form_schema.get("properties", {}).keys())
                    required = form_schema.get("required", [])
                    req_body = {"fields": fields, "required": required, "multipart": True}

                elif "application/json" in content:
                    ref = content["application/json"].get("schema", {}).get("$ref", "")
                    if ref:
                        sname  = ref.split("/")[-1]
                        schema = schemas.get(sname, {})
                        fields   = list(schema.get("properties", {}).keys())
                        required = schema.get("required", [])
                        req_body = {"fields": fields, "required": required, "multipart": False}

                text = (
                    f"{method.upper()} {path}: {summary}. "
                    f"Params: {params}. Body: {req_body}. Responses: {responses}."
                )
                cid = hashlib.md5(f"{method}{path}".encode()).hexdigest()[:8]
                self.store.add(Chunk(
                    id=cid, kind="endpoint", text=text,
                    raw={
                        "method": method, "path": path,
                        "summary": summary, "parameters": params,
                        "request_body": req_body, "responses": responses,
                    },
                    tags=[method, path.split("/")[1] if "/" in path else path]
                ))

    def _parse_schemas(self):
        for name, schema in self.spec.get("components", {}).get("schemas", {}).items():
            props = schema.get("properties", {})
            field_descs = [
                f"{fn}:{fd.get('type','any')}"
                for fn, fd in props.items()
            ]
            self.store.add(Chunk(
                id=f"schema_{name}", kind="schema",
                text=f"Schema {name}: {', '.join(field_descs)}. Required: {schema.get('required',[])}.",
                raw={"name": name, "schema": schema},
                tags=["schema", name]
            ))
