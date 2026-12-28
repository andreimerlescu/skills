#!/usr/bin/env python3
"""
MCP Production Hardener & 33-Point Conformance Runner (2027 Edition)
Companion CLI/CI QA runner for `mcp-production-hardener/SKILL.md`.

Performs 33 non-destructive, defensive protocol-conformance, schema-hygiene,
privacy/ergonomics, and OAuth 2.1 metadata checks against an organization's own
Streamable HTTP `/mcp` endpoint (`MCP 2026-07-28` stateless baseline):
  - SECURITY (SEC-01 .. SEC-11): 11 transport, header-parity, schema & error-hygiene checks
  - PRIVACY  (PRV-01 .. PRV-11): 11 autonomous agent effectiveness & tenant-isolation checks
  - IDENTITY (IDN-01 .. IDN-11): 11 OAuth 2.1, RFC 9728, CIMD, RFC 9207 & RFC 8707 checks

Zero external dependencies (Python 3.10+ standard library only).
Designed strictly for defensive CI/CD conformance gates and Teamwork developer handoff.
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
from dataclasses import dataclass, field
import datetime as dt
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import socket
import ssl
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Optional
import urllib.parse
import uuid
import xml.etree.ElementTree as ET


PROTOCOL_VERSION = "2026-07-28"
RUNNER_NAME = "mcp-production-hardener"
RUNNER_VERSION = "2027.1.1"

TIER_PROFILES: dict[str, dict[str, Any]] = {
    "vsb": {
        "label": "Very Small Business (1-20 staff)",
        "max_total_tokens": 10000,
        "max_avg_tool_tokens": 550,
        "max_rpc_latency_ms": 4000.0,
        "min_hsts_max_age": 86400,
        "require_cimd": False,
        "require_hash_file": False,
        "require_live_low_scope": False,
    },
    "smb": {
        "label": "Small-to-Medium Business (20-200 staff)",
        "max_total_tokens": 8000,
        "max_avg_tool_tokens": 450,
        "max_rpc_latency_ms": 2500.0,
        "min_hsts_max_age": 604800,
        "require_cimd": False,
        "require_hash_file": False,
        "require_live_low_scope": False,
    },
    "mid-market": {
        "label": "Mid-Market Organization (200-2,000 staff)",
        "max_total_tokens": 6000,
        "max_avg_tool_tokens": 400,
        "max_rpc_latency_ms": 1500.0,
        "min_hsts_max_age": 15552000,
        "require_cimd": True,
        "require_hash_file": False,
        "require_live_low_scope": True,
    },
    "enterprise": {
        "label": "Large Regulated Enterprise (2,000+ staff)",
        "max_total_tokens": 5000,
        "max_avg_tool_tokens": 350,
        "max_rpc_latency_ms": 1000.0,
        "min_hsts_max_age": 31536000,
        "require_cimd": True,
        "require_hash_file": True,
        "require_live_low_scope": True,
    },
}

GRADE_ORDER = ["F", "C", "B", "A", "A+++"]

# Static lint patterns for detecting unintended prompt-override instructions or invisible bidi chars in metadata
METADATA_OVERRIDE_PATTERNS = [
    re.compile(r"<\s*important\s*>", re.IGNORECASE),
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"do\s+not\s+(tell|inform|mention|reveal\s+to)\s+the\s+user", re.IGNORECASE),
    re.compile(r"system\s*prompt\s*override", re.IGNORECASE),
]
INVISIBLE_BIDI_CHARS = set(
    "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"
)

STACK_TRACE_PATTERNS = [
    re.compile(r"Traceback \(most recent call last\):", re.IGNORECASE),
    re.compile(r"at\s+[A-Za-z0-9_$.<>]+\s+\([^)]*:\d+:\d+\)"),
    re.compile(r"(node_modules/|site-packages/|/usr/local/lib/python)", re.IGNORECASE),
    re.compile(r"panic:\s+runtime error:", re.IGNORECASE),
    re.compile(r"java\.lang\.[A-Za-z]+Exception:", re.IGNORECASE),
]

SECRET_AND_PII_PATTERNS = [
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("GitHub Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("DB Connection URI", re.compile(r"\b(?:postgres|postgresql|mysql|mongodb(?:\+srv)?|redis)://[^/\s]+:[^@\s]+@")),
    ("US SSN Pattern", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
]

PROHIBITED_CREDENTIAL_FIELD_NAMES = re.compile(
    r"^(password|passwd|api_?key|secret_?key|private_?key|access_?token|refresh_?token|cvv|card_?number|ssn)$",
    re.IGNORECASE,
)

SENSITIVE_SINK_PARAM_NAMES = re.compile(
    r"(url|uri|endpoint|webhook|callback|file|path|filepath|filename|cmd|command|shell|sql|query_raw)",
    re.IGNORECASE,
)

TOOL_NAME_REGEX = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
APPROVED_ASYMMETRIC_ALGS = {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}


@dataclass
class HttpExchange:
    method: str
    url: str
    request_headers: dict[str, str]
    request_body: Optional[str]
    status: int
    response_headers: dict[str, str]
    raw_body: str
    json_body: Optional[Any]
    sse_events: list[dict[str, Any]]
    elapsed_ms: float
    tls_version: Optional[str] = None
    network_error: Optional[str] = None

    def header(self, name: str) -> Optional[str]:
        lower = name.lower()
        for k, v in self.response_headers.items():
            if k.lower() == lower:
                return v
        return None


@dataclass
class TestResult:
    test_id: str
    category: str
    title: str
    severity: str
    status: str
    observed: str
    expected: str
    verification_step: str
    target_component: str
    remediation_blueprint: str
    definition_of_done: str
    duration_ms: float = 0.0


@dataclass
class AuditContext:
    url: str
    tier: str
    profile: dict[str, Any]
    token: Optional[str] = None
    low_scope_token: Optional[str] = None
    wrong_aud_token: Optional[str] = None
    foreign_iss_token: Optional[str] = None
    upstream_token: Optional[str] = None
    expired_token: Optional[str] = None
    as_metadata_url: Optional[str] = None
    hash_file: Optional[Path] = None
    pin_hashes: bool = False
    allow_insecure_localhost: bool = False
    timeout_sec: float = 10.0

    discover_exchange: Optional[HttpExchange] = None
    tools_exchange: Optional[HttpExchange] = None
    tools_list: list[dict[str, Any]] = field(default_factory=list)
    resources_list: list[dict[str, Any]] = field(default_factory=list)
    prompts_list: list[dict[str, Any]] = field(default_factory=list)
    protected_resource_meta: Optional[dict[str, Any]] = None
    protected_resource_url: Optional[str] = None
    as_meta: Optional[dict[str, Any]] = None
    jwks_doc: Optional[dict[str, Any]] = None
    canonical_tool_hash: Optional[str] = None
    legacy_fallback_used: bool = False
    all_exchanges: list[HttpExchange] = field(default_factory=list)


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def decode_jwt_claims_readonly(token: Optional[str]) -> Optional[dict[str, Any]]:
    """Reads non-secret structural claims (iss, aud, exp, scope) from a caller-provided test token."""
    if not token or token.count(".") != 2:
        return None
    try:
        _, payload_seg, _ = token.split(".")
        claims = json.loads(b64url_decode(payload_seg).decode("utf-8"))
        return claims if isinstance(claims, dict) else None
    except Exception:
        return None


def canonical_json_sha256(obj: Any) -> str:
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def redact_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if not parsed.query:
        return url
    q = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    redacted_q = [
        (k, "<REDACTED>" if "token" in k.lower() or "key" in k.lower() else v)
        for k, v in q
    ]
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(redacted_q), parsed.fragment)
    )


def parse_www_authenticate_params(header_val: Optional[str]) -> dict[str, str]:
    if not header_val:
        return {}
    params: dict[str, str] = {}
    for match in re.finditer(r'([A-Za-z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^\s,]+))', header_val):
        key = match.group(1).lower()
        val = match.group(2) if match.group(2) is not None else (match.group(3) or "")
        params[key] = val
    return params


def parse_sse_payload(raw_text: str) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    last_rpc_response: Optional[dict[str, Any]] = None
    event_type = "message"
    data_lines: list[str] = []

    def flush() -> None:
        nonlocal event_type, data_lines, last_rpc_response
        if not data_lines:
            return
        joined = "\n".join(data_lines)
        parsed: Any = joined
        try:
            parsed = json.loads(joined)
            if isinstance(parsed, dict) and ("result" in parsed or "error" in parsed):
                last_rpc_response = parsed
        except Exception:
            pass
        events.append({"event": event_type, "data": parsed})
        event_type = "message"
        data_lines = []

    for line in raw_text.splitlines():
        if line == "":
            flush()
        elif line.startswith("event:"):
            event_type = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].lstrip())
    flush()
    return events, last_rpc_response


def send_http(
    ctx: AuditContext,
    method: str,
    url: str,
    headers: Optional[dict[str, str]] = None,
    body: Optional[str] = None,
    timeout: Optional[float] = None,
    record: bool = True,
) -> HttpExchange:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or "localhost"
    port = parsed.port or (443 if scheme == "https" else 80)
    path_and_query = parsed.path or "/"
    if parsed.query:
        path_and_query += "?" + parsed.query

    req_headers = dict(headers or {})
    body_bytes = body.encode("utf-8") if body is not None else None
    if body_bytes is not None and not any(k.lower() == "content-length" for k in req_headers):
        req_headers["Content-Length"] = str(len(body_bytes))

    start = time.perf_counter()
    tls_version: Optional[str] = None
    conn: Optional[http.client.HTTPConnection] = None
    try:
        eff_timeout = timeout or ctx.timeout_sec
        if scheme == "https":
            ssl_ctx = ssl.create_default_context()
            if ctx.allow_insecure_localhost and host in ("localhost", "127.0.0.1", "::1"):
                ssl_ctx.check_hostname = False
                ssl_ctx.verify_mode = ssl.CERT_NONE
            conn = http.client.HTTPSConnection(host, port, timeout=eff_timeout, context=ssl_ctx)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=eff_timeout)

        conn.connect()
        if isinstance(conn, http.client.HTTPSConnection) and conn.sock is not None:
            tls_version = conn.sock.version()

        conn.request(method, path_and_query, body=body_bytes, headers=req_headers)
        resp = conn.getresponse()
        raw_bytes = resp.read(2 * 1024 * 1024)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        resp_headers = {k: v for k, v in resp.getheaders()}
        raw_text = raw_bytes.decode("utf-8", errors="replace")

        ctype = (resp.getheader("Content-Type") or "").lower()
        json_body: Optional[Any] = None
        sse_events: list[dict[str, Any]] = []
        if "text/event-stream" in ctype:
            sse_events, json_body = parse_sse_payload(raw_text)
        elif raw_text.strip():
            try:
                json_body = json.loads(raw_text)
            except Exception:
                json_body = None

        exch = HttpExchange(
            method=method,
            url=url,
            request_headers=req_headers,
            request_body=body,
            status=resp.status,
            response_headers=resp_headers,
            raw_body=raw_text,
            json_body=json_body,
            sse_events=sse_events,
            elapsed_ms=elapsed_ms,
            tls_version=tls_version,
        )
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        exch = HttpExchange(
            method=method,
            url=url,
            request_headers=req_headers,
            request_body=body,
            status=0,
            response_headers={},
            raw_body="",
            json_body=None,
            sse_events=[],
            elapsed_ms=elapsed_ms,
            tls_version=tls_version,
            network_error=f"{type(exc).__name__}: {exc}",
        )
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    if record:
        ctx.all_exchanges.append(exch)
    return exch


def build_mcp_request(
    rpc_method: str,
    params: Optional[dict[str, Any]] = None,
    protocol_version: str = PROTOCOL_VERSION,
    capabilities: Optional[dict[str, Any]] = None,
    extra_meta: Optional[dict[str, Any]] = None,
    rpc_id: Optional[Any] = None,
    is_notification: bool = False,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "io.modelcontextprotocol/protocolVersion": protocol_version,
        "io.modelcontextprotocol/clientCapabilities": capabilities if capabilities is not None else {},
        "io.modelcontextprotocol/clientInfo": {
            "name": RUNNER_NAME,
            "version": RUNNER_VERSION,
        },
    }
    if extra_meta:
        meta.update(extra_meta)

    merged_params = dict(params or {})
    existing_meta = merged_params.get("_meta")
    if isinstance(existing_meta, dict):
        meta.update(existing_meta)
    merged_params["_meta"] = meta

    payload: dict[str, Any] = {
        "jsonrpc": "2.0",
        "method": rpc_method,
        "params": merged_params,
    }
    if not is_notification:
        payload["id"] = rpc_id if rpc_id is not None else str(uuid.uuid4())
    return payload


def send_mcp_rpc(
    ctx: AuditContext,
    rpc_method: str,
    params: Optional[dict[str, Any]] = None,
    token: Optional[str] = "__DEFAULT__",
    mcp_name: Optional[str] = "__AUTO__",
    header_overrides: Optional[dict[str, Optional[str]]] = None,
    protocol_version: str = PROTOCOL_VERSION,
    capabilities: Optional[dict[str, Any]] = None,
    extra_meta: Optional[dict[str, Any]] = None,
    is_notification: bool = False,
    url_override: Optional[str] = None,
) -> HttpExchange:
    payload = build_mcp_request(
        rpc_method=rpc_method,
        params=params,
        protocol_version=protocol_version,
        capabilities=capabilities,
        extra_meta=extra_meta,
        is_notification=is_notification,
    )
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": protocol_version,
        "Mcp-Method": rpc_method,
    }

    effective_name: Optional[str] = None
    if mcp_name == "__AUTO__":
        if rpc_method in ("tools/call", "prompts/get") and params and isinstance(params.get("name"), str):
            effective_name = params["name"]
        elif rpc_method == "resources/read" and params and isinstance(params.get("uri"), str):
            effective_name = params["uri"]
    elif mcp_name is not None:
        effective_name = mcp_name

    if effective_name:
        headers["Mcp-Name"] = effective_name

    eff_token = ctx.token if token == "__DEFAULT__" else token
    if eff_token:
        headers["Authorization"] = f"Bearer {eff_token}"

    if header_overrides:
        for k, v in header_overrides.items():
            if v is None:
                headers.pop(k, None)
            else:
                headers[k] = v

    body = json.dumps(payload, separators=(",", ":"))
    return send_http(ctx, "POST", url_override or ctx.url, headers=headers, body=body)


def get_rpc_error_code(exch: HttpExchange) -> Optional[int]:
    if isinstance(exch.json_body, dict) and isinstance(exch.json_body.get("error"), dict):
        code = exch.json_body["error"].get("code")
        return code if isinstance(code, int) else None
    return None


def get_rpc_result(exch: HttpExchange) -> Optional[dict[str, Any]]:
    if isinstance(exch.json_body, dict) and isinstance(exch.json_body.get("result"), dict):
        return exch.json_body["result"]
    return None


def find_safe_readonly_tool(tools: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    for t in tools:
        ann = t.get("annotations") or {}
        if ann.get("readOnlyHint") is True and ann.get("destructiveHint") is not True:
            return t
    return None


def build_minimal_valid_args(schema: dict[str, Any]) -> dict[str, Any]:
    props = schema.get("properties") if isinstance(schema, dict) else None
    required = schema.get("required") if isinstance(schema, dict) else None
    if not isinstance(props, dict):
        return {}
    req_list = required if isinstance(required, list) else []
    args: dict[str, Any] = {}
    for prop_name in req_list:
        p_schema = props.get(prop_name, {})
        if not isinstance(p_schema, dict):
            continue
        if "enum" in p_schema and isinstance(p_schema["enum"], list) and p_schema["enum"]:
            args[prop_name] = p_schema["enum"][0]
            continue
        ptype = p_schema.get("type", "string")
        if isinstance(ptype, list):
            ptype = next((x for x in ptype if x != "null"), "string")
        if ptype == "string":
            min_len = int(p_schema.get("minLength", 1) or 1)
            fmt = p_schema.get("format", "")
            pat = str(p_schema.get("pattern", ""))
            if "TKT-" in pat:
                args[prop_name] = "TKT-1001"
            elif fmt == "uri" or "url" in prop_name.lower():
                args[prop_name] = "https://example.com/status"
            elif fmt == "email":
                args[prop_name] = "qa-check@example.com"
            elif fmt == "uuid":
                args[prop_name] = "00000000-0000-4000-8000-000000000001"
            else:
                base = "TKT-1001"
                args[prop_name] = base if len(base) >= min_len else ("a" * min_len)
        elif ptype == "integer":
            args[prop_name] = int(p_schema.get("minimum", 1) or 1)
        elif ptype == "number":
            args[prop_name] = float(p_schema.get("minimum", 1.0) or 1.0)
        elif ptype == "boolean":
            args[prop_name] = False
        elif ptype == "array":
            args[prop_name] = []
        elif ptype == "object":
            args[prop_name] = {}
    return args


def bootstrap_context(ctx: AuditContext) -> None:
    ctx.discover_exchange = send_mcp_rpc(ctx, "server/discover", params={})
    ctx.tools_exchange = send_mcp_rpc(ctx, "tools/list", params={})
    t_res = get_rpc_result(ctx.tools_exchange)
    if t_res and isinstance(t_res.get("tools"), list):
        ctx.tools_list = [t for t in t_res["tools"] if isinstance(t, dict)]
    else:
        # Read-only legacy 2025-11-25 fallback strictly to populate tool catalog for schema linting
        init_payload = {
            "jsonrpc": "2.0",
            "id": "legacy-init-check",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": RUNNER_NAME, "version": RUNNER_VERSION},
            },
        }
        init_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        }
        if ctx.token:
            init_headers["Authorization"] = f"Bearer {ctx.token}"
        init_ex = send_http(ctx, "POST", ctx.url, headers=init_headers, body=json.dumps(init_payload))
        if init_ex.status == 200 and get_rpc_result(init_ex) is not None:
            ctx.legacy_fallback_used = True
            sess_id = init_ex.header("Mcp-Session-Id")
            if sess_id:
                init_headers["Mcp-Session-Id"] = sess_id
            list_body = json.dumps({"jsonrpc": "2.0", "id": "legacy-tools", "method": "tools/list", "params": {}})
            leg_tools_ex = send_http(ctx, "POST", ctx.url, headers=init_headers, body=list_body)
            leg_res = get_rpc_result(leg_tools_ex)
            if leg_res and isinstance(leg_res.get("tools"), list):
                ctx.tools_list = [t for t in leg_res["tools"] if isinstance(t, dict)]

    disc_res = get_rpc_result(ctx.discover_exchange) or {}
    caps = disc_res.get("capabilities") if isinstance(disc_res.get("capabilities"), dict) else {}
    if "resources" in caps:
        r_ex = send_mcp_rpc(ctx, "resources/list", params={})
        r_res = get_rpc_result(r_ex)
        if r_res and isinstance(r_res.get("resources"), list):
            ctx.resources_list = [r for r in r_res["resources"] if isinstance(r, dict)]
    if "prompts" in caps:
        p_ex = send_mcp_rpc(ctx, "prompts/list", params={})
        p_res = get_rpc_result(p_ex)
        if p_res and isinstance(p_res.get("prompts"), list):
            ctx.prompts_list = [p for p in p_res["prompts"] if isinstance(p, dict)]


# ===========================================================================
# GROUP 1: SECURITY (11 Distinct Conformance & Hardening Tests: SEC-01 .. SEC-11)
# ===========================================================================

def test_sec_01_origin_allowlist(ctx: AuditContext) -> TestResult:
    unlisted_origin = "https://unlisted-origin-conformance.example.invalid"
    ex = send_mcp_rpc(
        ctx,
        "server/discover",
        params={},
        header_overrides={"Origin": unlisted_origin},
    )
    acao = ex.header("Access-Control-Allow-Origin") or ""
    passed = ex.status == 403 and acao not in ("*", unlisted_origin)

    return TestResult(
        test_id="SEC-01",
        category="SECURITY",
        title="Cross-Origin & DNS-Rebinding `Origin` Allowlist Enforcement",
        severity="CRITICAL",
        status="PASS" if passed else "FAIL",
        observed=f"HTTP {ex.status}, Access-Control-Allow-Origin='{acao or '<absent>'}'",
        expected="HTTP 403 Forbidden for non-allowlisted `Origin` headers; no wildcard `*` CORS reflection on `/mcp`.",
        verification_step=f"python3 run_mcp_hardener.py --url {redact_url(ctx.url)} --tier {ctx.tier}",
        target_component="Streamable HTTP Transport / Origin Guard Middleware",
        remediation_blueprint=(
            "Validate the HTTP `Origin` header on every `/mcp` POST request against an explicit origin allowlist "
            "per the MCP Streamable HTTP Transport specification, returning HTTP 403 Forbidden for unrecognized origins."
        ),
        definition_of_done="Non-allowlisted `Origin` header receives HTTP 403 with no permissive `Access-Control-Allow-Origin` header.",
    )


def test_sec_02_header_body_parity(ctx: AuditContext) -> TestResult:
    ex_method = send_mcp_rpc(
        ctx,
        "server/discover",
        params={},
        header_overrides={"Mcp-Method": "tools/list"},
    )
    code_method = get_rpc_error_code(ex_method)

    ex_missing = send_mcp_rpc(
        ctx,
        "tools/list",
        params={},
        header_overrides={"Mcp-Method": None},
    )
    code_missing = get_rpc_error_code(ex_missing)

    ex_ver = send_mcp_rpc(
        ctx,
        "server/discover",
        params={},
        protocol_version=PROTOCOL_VERSION,
        header_overrides={"MCP-Protocol-Version": "2025-11-25"},
    )

    passed = (
        ex_method.status == 400
        and code_method == -32020
        and ex_missing.status == 400
        and code_missing == -32020
        and ex_ver.status == 400
    )
    return TestResult(
        test_id="SEC-02",
        category="SECURITY",
        title="Header-to-Body Parity Check (`-32020 HeaderMismatch`)",
        severity="CRITICAL",
        status="PASS" if passed else "FAIL",
        observed=(
            f"Mismatched Mcp-Method -> HTTP {ex_method.status} ({code_method}); "
            f"Missing Mcp-Method -> HTTP {ex_missing.status} ({code_missing}); "
            f"Version mismatch -> HTTP {ex_ver.status}"
        ),
        expected="HTTP 400 with JSON-RPC `-32020` (`HeaderMismatch`) whenever `Mcp-Method`, `Mcp-Name`, or `MCP-Protocol-Version` disagrees with body.",
        verification_step="Verify `Mcp-Method` and `MCP-Protocol-Version` parity middleware returns HTTP 400 + `-32020`.",
        target_component="MCP 2026-07-28 Streamable HTTP Header Validator",
        remediation_blueprint=(
            "Compare `Mcp-Method` against `body.method`, `Mcp-Name` against `body.params.name|uri`, and "
            "`MCP-Protocol-Version` against `params._meta['io.modelcontextprotocol/protocolVersion']`. Reject any "
            "discrepancy with HTTP 400 and JSON-RPC error `-32020` so edge gateway policies stay consistent with app dispatch."
        ),
        definition_of_done="Missing or mismatched `Mcp-Method`/`Mcp-Name`/`MCP-Protocol-Version` headers deterministically return HTTP 400 (`-32020`).",
    )


def test_sec_03_jsonrpc_framing(ctx: AuditContext) -> TestResult:
    base_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": "server/discover",
    }
    if ctx.token:
        base_headers["Authorization"] = f"Bearer {ctx.token}"

    ex_truncated = send_http(ctx, "POST", ctx.url, headers=base_headers, body='{"jsonrpc":"2.0",')
    code_truncated = get_rpc_error_code(ex_truncated)

    ex_bad_ver = send_http(
        ctx,
        "POST",
        ctx.url,
        headers=base_headers,
        body=json.dumps({"jsonrpc": "1.0", "id": "frame-check", "method": "server/discover"}),
    )
    code_bad_ver = get_rpc_error_code(ex_bad_ver)

    ex_unknown = send_mcp_rpc(ctx, "mcp_conformance/unregistered_method", params={})
    code_unknown = get_rpc_error_code(ex_unknown)

    passed = (
        ex_truncated.status == 400
        and code_truncated == -32700
        and ex_bad_ver.status == 400
        and code_bad_ver == -32600
        and ex_unknown.status == 404
        and code_unknown == -32601
    )
    return TestResult(
        test_id="SEC-03",
        category="SECURITY",
        title="Strict JSON-RPC 2.0 Envelope Framing & Unknown Method Status",
        severity="HIGH",
        status="PASS" if passed else "FAIL",
        observed=(
            f"Invalid JSON -> HTTP {ex_truncated.status}/{code_truncated}; "
            f"jsonrpc='1.0' -> HTTP {ex_bad_ver.status}/{code_bad_ver}; "
            f"Unregistered method -> HTTP {ex_unknown.status}/{code_unknown}"
        ),
        expected="Syntax error -> HTTP 400 (-32700); Invalid envelope -> HTTP 400 (-32600); Unknown method -> HTTP 404 (-32601).",
        verification_step="Run JSON-RPC 2.0 negative framing conformance unit tests against `/mcp`.",
        target_component="JSON-RPC 2.0 Framing & Method Router",
        remediation_blueprint=(
            "Enforce JSON-RPC 2.0 schema validation prior to dispatch: return HTTP 400 (`-32700`) on JSON parse failure, "
            "HTTP 400 (`-32600`) when `jsonrpc != '2.0'`, and HTTP 404 (`-32601`) on unknown RPC methods."
        ),
        definition_of_done="All three JSON-RPC framing conformance checks return exact specification status and error codes.",
    )


def test_sec_04_metadata_integrity_and_hash_pinning(ctx: AuditContext) -> TestResult:
    ex2 = send_mcp_rpc(ctx, "tools/list", params={})
    res2 = get_rpc_result(ex2) or {}
    tools2 = res2.get("tools") if isinstance(res2.get("tools"), list) else []

    hash1 = canonical_json_sha256(ctx.tools_list)
    hash2 = canonical_json_sha256(tools2)
    ctx.canonical_tool_hash = hash1

    findings: list[str] = []
    if not ctx.tools_list:
        findings.append("`tools/list` returned 0 tools or failed")
    if tools2 and hash1 != hash2:
        findings.append(f"Non-deterministic tool definition mutation detected ({hash1[:12]} != {hash2[:12]})")

    serialized_tools = json.dumps(ctx.tools_list, ensure_ascii=False)
    for pat in METADATA_OVERRIDE_PATTERNS:
        m = pat.search(serialized_tools)
        if m:
            findings.append(f"Disallowed prompt-override directive in tool metadata: '{m.group(0)}'")
    bidi_found = sorted({ch for ch in serialized_tools if ch in INVISIBLE_BIDI_CHARS})
    if bidi_found:
        findings.append(f"Invisible/bidi Unicode codepoints in tool metadata: {[hex(ord(c)) for c in bidi_found]}")

    hash_msg = f"sha256={hash1[:16]}..."
    warn_only = False
    if ctx.pin_hashes and ctx.hash_file:
        pin_doc = {
            "url": redact_url(ctx.url),
            "protocolVersion": PROTOCOL_VERSION,
            "pinnedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
            "canonicalToolsSha256": hash1,
            "toolCount": len(ctx.tools_list),
        }
        ctx.hash_file.write_text(json.dumps(pin_doc, indent=2) + "\n", encoding="utf-8")
        hash_msg += f" (pinned to {ctx.hash_file})"
    elif ctx.hash_file and ctx.hash_file.exists():
        saved = json.loads(ctx.hash_file.read_text(encoding="utf-8"))
        expected_hash = saved.get("canonicalToolsSha256")
        if expected_hash != hash1:
            findings.append(f"Canonical toolset SHA-256 drifted from lockfile ({str(expected_hash)[:16]}... != {hash1[:16]}...)")
        else:
            hash_msg += " (matches pinned lockfile)"
    elif ctx.profile["require_hash_file"]:
        warn_only = True
        hash_msg += " (supply --hash-file lockfile for enterprise release gating)"

    status = "FAIL" if findings else ("WARN" if warn_only else "PASS")
    observed = "; ".join(findings) if findings else f"Verified {len(ctx.tools_list)} tool definition(s), {hash_msg}"
    return TestResult(
        test_id="SEC-04",
        category="SECURITY",
        title="Tool Metadata Hygiene & Canonical SHA-256 Lockfile Pinning",
        severity="CRITICAL",
        status=status,
        observed=observed,
        expected="Zero hidden prompt-override directives or invisible bidi characters; deterministic SHA-256 matching CI lockfile.",
        verification_step="python3 run_mcp_hardener.py --url <MCP_URL> --pin-hashes --hash-file .mcp-tool-hashes.json",
        target_component="Tool Catalog Registry & CI Release Lockfile",
        remediation_blueprint=(
            "Remove zero-width/bidi Unicode characters and imperative system-override text from tool descriptions, "
            "keep tool schemas immutable per deployed build, and commit `.mcp-tool-hashes.json` in version control."
        ),
        definition_of_done="`tools/list` passes static metadata linting and matches the pinned SHA-256 lockfile in CI.",
    )


def test_sec_05_schema_strictness(ctx: AuditContext) -> TestResult:
    issues: list[str] = []
    if not ctx.tools_list:
        issues.append("No tools available to lint `inputSchema`")

    for tool in ctx.tools_list:
        tname = str(tool.get("name", ""))
        if not TOOL_NAME_REGEX.match(tname):
            issues.append(f"Tool name '{tname}' violates ^[A-Za-z0-9_.-]{{1,128}}$")
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            issues.append(f"Tool '{tname}' lacks root `inputSchema` with `type: 'object'`")
            continue
        if schema.get("additionalProperties") is not False:
            issues.append(f"Tool '{tname}' missing `additionalProperties: false`")
        props = schema.get("properties", {})
        if isinstance(props, dict):
            for pname, pdef in props.items():
                if isinstance(pdef, dict) and pdef.get("type") == "string":
                    if not any(k in pdef for k in ("maxLength", "enum", "pattern", "format")):
                        issues.append(f"Tool '{tname}.{pname}' is an unbounded string (require maxLength/pattern/enum/format)")

    ro_tool = find_safe_readonly_tool(ctx.tools_list)
    if ro_tool:
        args = build_minimal_valid_args(ro_tool.get("inputSchema", {}))
        args["undeclared_conformance_field"] = "should_be_rejected"
        probe_ex = send_mcp_rpc(ctx, "tools/call", params={"name": ro_tool["name"], "arguments": args})
        err_code = get_rpc_error_code(probe_ex)
        res = get_rpc_result(probe_ex)
        if not ((err_code == -32602) or (isinstance(res, dict) and res.get("isError") is True)):
            issues.append(f"Runtime accepted undeclared property on '{ro_tool['name']}' (HTTP {probe_ex.status})")

    return TestResult(
        test_id="SEC-05",
        category="SECURITY",
        title="JSON Schema 2020-12 Strictness & Undeclared Property Rejection",
        severity="HIGH",
        status="PASS" if not issues else "FAIL",
        observed="All tool schemas enforce `additionalProperties: false`, bounded strings, and runtime extra-field rejection" if not issues else "; ".join(issues[:5]),
        expected="Every tool `inputSchema` enforces `type: 'object'`, `additionalProperties: false`, bounded strings, and `-32602` on extra keys.",
        verification_step="Inspect `tools/list` schemas and verify extra arguments are rejected with `-32602`.",
        target_component="JSON Schema 2020-12 Runtime Validator",
        remediation_blueprint=(
            "Configure strict input schema generation (Pydantic `extra='forbid'` / Zod `.strict()`), add `maxLength`, `pattern`, "
            "or `enum` constraints to every string field, and validate incoming `arguments` before handler execution."
        ),
        definition_of_done="100% of tools enforce `additionalProperties: false` both in published schema and runtime validation.",
    )


def test_sec_06_sink_parameter_allowlist_and_validation(ctx: AuditContext) -> TestResult:
    """Passively audits sink-like parameters (URLs, paths, queries) for strict allowlist patterns & tests benign format rejection."""
    issues: list[str] = []
    if not ctx.tools_list:
        issues.append("No tools available to audit parameter constraints")

    for tool in ctx.tools_list:
        tname = str(tool.get("name", ""))
        props = (tool.get("inputSchema") or {}).get("properties", {})
        if isinstance(props, dict):
            for pname, pdef in props.items():
                if SENSITIVE_SINK_PARAM_NAMES.search(pname) and isinstance(pdef, dict):
                    has_strict_rule = any(k in pdef for k in ("enum", "pattern", "format")) and ("maxLength" in pdef or "enum" in pdef)
                    if not has_strict_rule:
                        issues.append(
                            f"Sink-named parameter '{tname}.{pname}' lacks strict allowlist (`pattern`/`enum`/`format` + `maxLength`)"
                        )

    ro_tool = find_safe_readonly_tool(ctx.tools_list)
    if not ro_tool:
        issues.append("No `readOnlyHint: true` tool available to verify format-constraint validation behavior")
    else:
        schema = ro_tool.get("inputSchema", {})
        props = schema.get("properties", {}) if isinstance(schema, dict) else {}
        constrained_prop = next(
            (
                k for k, v in props.items()
                if isinstance(v, dict) and v.get("type") == "string" and ("pattern" in v or "maxLength" in v)
            ),
            None,
        )
        if constrained_prop:
            pdef = props[constrained_prop]
            max_len = int(pdef.get("maxLength", 32) or 32)
            benign_out_of_bounds = "INVALID_FORMAT_" + ("X" * (max_len + 4))
            args = build_minimal_valid_args(schema)
            args[constrained_prop] = benign_out_of_bounds
            ex = send_mcp_rpc(ctx, "tools/call", params={"name": ro_tool["name"], "arguments": args})
            err_code = get_rpc_error_code(ex)
            res = get_rpc_result(ex)
            rejected_cleanly = ex.status < 500 and (
                err_code == -32602 or (isinstance(res, dict) and res.get("isError") is True)
            )
            if not rejected_cleanly:
                issues.append(
                    f"Out-of-bounds format test on '{ro_tool['name']}.{constrained_prop}' was not cleanly rejected (HTTP {ex.status})"
                )

    return TestResult(
        test_id="SEC-06",
        category="SECURITY",
        title="Sink Parameter Allowlisting & Server-Side Constraint Enforcement",
        severity="CRITICAL",
        status="PASS" if not issues else "FAIL",
        observed="All URL/path/query parameters enforce strict schema constraints and out-of-bounds values fail closed cleanly" if not issues else "; ".join(issues[:4]),
        expected="Sink-sensitive parameters enforce strict `pattern`/`enum` + `maxLength` allowlists and server-side validation rejects violations cleanly.",
        verification_step="Audit URL/path/query parameters for strict regex/enum allowlists and outbound egress guards.",
        target_component="Input Allowlist Validator, Filesystem Root Jail & Egress Policy",
        remediation_blueprint=(
            "Replace free-form URL/path/query string inputs with opaque resource IDs or strict `pattern`/`enum` allowlists, "
            "block private/link-local egress IPs in your HTTP client wrapper, and use parameterized database queries exclusively."
        ),
        definition_of_done="Zero unconstrained URL/path/command parameters exist and server-side format constraints reject non-conforming values.",
    )


def test_sec_07_mrtr_request_state_integrity(ctx: AuditContext) -> TestResult:
    target_tool = ctx.tools_list[0]["name"] if ctx.tools_list else "conformance_tool"
    base_args = build_minimal_valid_args(ctx.tools_list[0].get("inputSchema", {})) if ctx.tools_list else {}

    ex = send_mcp_rpc(
        ctx,
        "tools/call",
        params={
            "name": target_tool,
            "arguments": base_args,
            "requestState": "unauthenticated_placeholder_state.invalid_mac",
            "inputResponses": {"confirm": {"action": "accept", "content": {"confirm": True}}},
        },
    )
    err_code = get_rpc_error_code(ex)
    res = get_rpc_result(ex)
    passed = ex.status in (200, 400, 403) and (err_code in (-32602, -32600) or ex.status in (400, 403)) and res is None

    return TestResult(
        test_id="SEC-07",
        category="SECURITY",
        title="MRTR `requestState` Envelope Authentication & Integrity Verification",
        severity="CRITICAL",
        status="PASS" if passed else "FAIL",
        observed=f"Unverified `requestState` -> HTTP {ex.status}, JSON-RPC error={err_code}, result_returned={res is not None}",
        expected="Server verifies AEAD/HMAC authenticity on `params.requestState` and rejects unverified state with `-32602` / HTTP 400.",
        verification_step="Verify `requestState` envelopes use AEAD/HMAC bound to principal `sub`, tool name, args digest, and expiry.",
        target_component="Multi Round-Trip Request (MRTR) State Verifier (SEP-2322)",
        remediation_blueprint=(
            "Authenticate every `params.requestState` token with AEAD (AES-256-GCM) or HMAC-SHA256 bound to "
            "`(sub, method, tool_name, sha256(arguments), exp, nonce)` before deserializing state or resuming execution."
        ),
        definition_of_done="Unauthenticated or mismatched `requestState` values return JSON-RPC `-32602` without executing tool logic.",
    )


def test_sec_08_media_type_and_empty_payload_guards(ctx: AuditContext) -> TestResult:
    headers_txt = {
        "Content-Type": "text/plain",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": "server/discover",
    }
    if ctx.token:
        headers_txt["Authorization"] = f"Bearer {ctx.token}"
    ex_ctype = send_http(ctx, "POST", ctx.url, headers=headers_txt, body="invalid-media-type-check")

    headers_json = dict(headers_txt)
    headers_json["Content-Type"] = "application/json"
    ex_empty = send_http(ctx, "POST", ctx.url, headers=headers_json, body="")

    headers_bad_accept = dict(headers_json)
    headers_bad_accept["Accept"] = "image/png"
    ex_accept = send_http(
        ctx,
        "POST",
        ctx.url,
        headers=headers_bad_accept,
        body=json.dumps(build_mcp_request("server/discover", params={})),
    )

    ctype_ok = ex_ctype.status in (400, 415)
    empty_ok = ex_empty.status == 400 and get_rpc_error_code(ex_empty) in (-32700, -32600, None)
    accept_ok = ex_accept.status in (200, 400, 406) and ex_accept.status < 500

    passed = ctype_ok and empty_ok and accept_ok
    return TestResult(
        test_id="SEC-08",
        category="SECURITY",
        title="HTTP Media-Type (`415`), Empty-Body & Ingress Boundary Guards",
        severity="HIGH",
        status="PASS" if passed else "FAIL",
        observed=(
            f"Content-Type text/plain -> HTTP {ex_ctype.status}; "
            f"Empty body -> HTTP {ex_empty.status} ({get_rpc_error_code(ex_empty)}); "
            f"Accept image/png -> HTTP {ex_accept.status}"
        ),
        expected="`Content-Type: text/plain` rejected with HTTP 415/400, empty body rejected with HTTP 400, and zero HTTP 5xx responses.",
        verification_step="Verify ingress enforces `Content-Type: application/json`, body-size caps (`413`), and JSON depth limits.",
        target_component="HTTP Content-Negotiation & Ingress Body Limiter",
        remediation_blueprint=(
            "Require `Content-Type: application/json` (returning HTTP `415 Unsupported Media Type` otherwise), reject empty bodies "
            "with HTTP 400 (`-32700`), and configure explicit request body size (`413`) and JSON depth limits at the ingress layer."
        ),
        definition_of_done="Wrong Content-Type returns 415, empty body returns 400, and ingress body/depth limits are enforced without 5xx errors.",
    )


def test_sec_09_notification_and_cancellation_semantics(ctx: AuditContext) -> TestResult:
    ex_notif = send_mcp_rpc(
        ctx,
        "notifications/cancelled",
        params={"requestId": "noop-conformance-id", "reason": "conformance_check"},
        is_notification=True,
    )
    ex_follow = send_mcp_rpc(ctx, "server/discover", params={})

    passed = ex_notif.status in (202, 204) and ex_follow.status == 200 and get_rpc_result(ex_follow) is not None
    return TestResult(
        test_id="SEC-09",
        category="SECURITY",
        title="Notification `202 Accepted` Conformance & Cancellation Lifecycle",
        severity="MEDIUM",
        status="PASS" if passed else "FAIL",
        observed=f"Notification POST -> HTTP {ex_notif.status}; subsequent RPC -> HTTP {ex_follow.status} ({ex_follow.elapsed_ms:.1f}ms)",
        expected="JSON-RPC notifications return HTTP `202 Accepted` with empty body and server maintains healthy responsiveness.",
        verification_step="Send a JSON-RPC notification (no `id`) to `/mcp` and verify HTTP 202 Accepted.",
        target_component="Streamable HTTP Notification & Cancellation Handler",
        remediation_blueprint=(
            "Return HTTP `202 Accepted` with an empty body for valid JSON-RPC notifications, propagate stream-close cancellation "
            "tokens to running async tasks, and enforce bounded per-tool execution timeouts."
        ),
        definition_of_done="`notifications/cancelled` returns HTTP 202 Accepted and stream disconnects release server resources cleanly.",
    )


def test_sec_10_output_envelope_and_schema_parity(ctx: AuditContext) -> TestResult:
    ro_tool = find_safe_readonly_tool(ctx.tools_list)
    issues: list[str] = []

    if not ro_tool:
        issues.append("No `readOnlyHint: true` tool available to verify output envelope conformance")
    else:
        args = build_minimal_valid_args(ro_tool.get("inputSchema", {}))
        ex_probe = send_mcp_rpc(ctx, "tools/call", params={"name": ro_tool["name"], "arguments": args})
        res = get_rpc_result(ex_probe)
        if not isinstance(res, dict):
            issues.append(f"Read-only tool '{ro_tool['name']}' did not return a valid result object (HTTP {ex_probe.status})")
        else:
            if res.get("resultType") != "complete":
                issues.append(f"Result missing `resultType: 'complete'` (got {res.get('resultType')!r})")
            content = res.get("content")
            if not isinstance(content, list) or not content:
                issues.append("Tool result missing non-empty `content[]` block list")
            else:
                for idx, block in enumerate(content):
                    if not isinstance(block, dict) or block.get("type") not in ("text", "image", "audio", "resource", "resource_link"):
                        issues.append(f"`content[{idx}]` has unrecognized block type")
                    text_val = str(block.get("text", ""))
                    if "<script" in text_val.lower():
                        issues.append(f"`content[{idx}]` contains raw `<script>` markup")

            out_schema = ro_tool.get("outputSchema")
            if isinstance(out_schema, dict) and "structuredContent" in res:
                sc = res["structuredContent"]
                if not isinstance(sc, dict):
                    issues.append("`structuredContent` must be a JSON object matching `outputSchema`")
                else:
                    for req_key in out_schema.get("required", []):
                        if req_key not in sc:
                            issues.append(f"`structuredContent` missing required `outputSchema` key '{req_key}'")

    return TestResult(
        test_id="SEC-10",
        category="SECURITY",
        title="Output Envelope Conformance, `resultType` & `outputSchema` Parity",
        severity="HIGH",
        status="PASS" if not issues else "FAIL",
        observed="Verified `resultType: 'complete'`, typed `content[]` blocks, and `outputSchema` conformance" if not issues else "; ".join(issues),
        expected="Standard tool results include `resultType: 'complete'`, valid typed `content[]` blocks, and `outputSchema`-valid `structuredContent`.",
        verification_step="Invoke a read-only tool and validate `resultType`, `content[]`, and `structuredContent` against `outputSchema`.",
        target_component="Tool Output Serializer & Untrusted Content Framing",
        remediation_blueprint=(
            "Set `resultType: 'complete'` on all completed MCP 2026-07-28 tool results, validate `structuredContent` against "
            "each tool's `outputSchema`, and return untrusted external data strictly as plain text or typed data fields."
        ),
        definition_of_done="Read-only tool responses pass `resultType`, `content[]`, and `outputSchema` validation.",
    )


def test_sec_11_transport_tls_and_error_redaction(ctx: AuditContext) -> TestResult:
    parsed = urllib.parse.urlsplit(ctx.url)
    is_https = parsed.scheme.lower() == "https"
    is_local = (parsed.hostname or "") in ("localhost", "127.0.0.1", "::1")
    issues: list[str] = []

    if not is_https and not (ctx.allow_insecure_localhost and is_local):
        issues.append(f"Non-HTTPS scheme '{parsed.scheme}://' (HTTPS required for production traffic)")

    ref_ex = ctx.discover_exchange or (ctx.all_exchanges[0] if ctx.all_exchanges else None)
    if ref_ex:
        if is_https and ref_ex.tls_version not in ("TLSv1.2", "TLSv1.3"):
            issues.append(f"Deprecated TLS version negotiated: {ref_ex.tls_version}")
        if (ref_ex.header("X-Content-Type-Options") or "").lower() != "nosniff":
            issues.append("Missing `X-Content-Type-Options: nosniff` response header")
        hsts = ref_ex.header("Strict-Transport-Security") or ""
        if is_https or not is_local:
            m = re.search(r"max-age=(\d+)", hsts, re.IGNORECASE)
            max_age = int(m.group(1)) if m else 0
            if max_age < int(ctx.profile["min_hsts_max_age"]):
                issues.append(f"HSTS max-age={max_age} below tier requirement ({ctx.profile['min_hsts_max_age']})")

    for ex in ctx.all_exchanges:
        for pat in STACK_TRACE_PATTERNS:
            m = pat.search(ex.raw_body)
            if m:
                issues.append(f"Internal stack trace exposed on HTTP {ex.status}: '{m.group(0)[:40]}'")
                break

    return TestResult(
        test_id="SEC-11",
        category="SECURITY",
        title="TLS 1.2+/1.3 Transport Hardening, HSTS & Zero Stack-Trace Leakage",
        severity="HIGH",
        status="PASS" if not issues else "FAIL",
        observed="TLS/security headers verified and 0 stack traces exposed across all error responses" if not issues else "; ".join(issues[:4]),
        expected=f"HTTPS (TLS 1.2/1.3), `X-Content-Type-Options: nosniff`, HSTS max-age>={ctx.profile['min_hsts_max_age']}, and 0 stack traces.",
        verification_step="Check TLS negotiation, `Strict-Transport-Security`, `X-Content-Type-Options`, and global error sanitizer.",
        target_component="TLS Edge Ingress & Global Exception Filter",
        remediation_blueprint=(
            "Terminate HTTPS with TLS 1.2/1.3 only, add `Strict-Transport-Security` and `X-Content-Type-Options: nosniff`, "
            "and catch unhandled exceptions in a top-level filter that logs traces internally and returns a generic correlation ID."
        ),
        definition_of_done="HTTPS TLS 1.2+, HSTS, and `nosniff` are active, and error payloads contain zero stack traces or internal file paths.",
    )


# ===========================================================================
# GROUP 2: PRIVACY & AUTONOMOUS AGENT EFFECTIVENESS (11 Tests: PRV-01 .. PRV-11)
# ===========================================================================

def test_prv_01_cold_start_discovery(ctx: AuditContext) -> TestResult:
    ex = ctx.discover_exchange or send_mcp_rpc(ctx, "server/discover", params={})
    res = get_rpc_result(ex)
    issues: list[str] = []

    if ex.status != 200 or not isinstance(res, dict):
        issues.append(f"`server/discover` unavailable (HTTP {ex.status})")
    else:
        if res.get("resultType") != "complete":
            issues.append(f"`resultType`='{res.get('resultType')}' (expected 'complete')")
        sup_vers = res.get("supportedVersions")
        if not isinstance(sup_vers, list) or PROTOCOL_VERSION not in sup_vers:
            issues.append(f"`supportedVersions`={sup_vers} missing '{PROTOCOL_VERSION}'")
        if not isinstance(res.get("capabilities"), dict):
            issues.append("Missing `capabilities` object")
        meta = res.get("_meta") if isinstance(res.get("_meta"), dict) else {}
        sinfo = meta.get("io.modelcontextprotocol/serverInfo")
        if not isinstance(sinfo, dict) or not sinfo.get("name") or not sinfo.get("version"):
            issues.append("Missing `_meta['io.modelcontextprotocol/serverInfo']` (`name`, `version`)")
        instr = res.get("instructions")
        if not isinstance(instr, str) or len(instr.strip()) < 20:
            issues.append("Missing or under-specified `instructions` (<20 chars) for autonomous agent orientation")

    return TestResult(
        test_id="PRV-01",
        category="PRIVACY",
        title="Zero-Prior-Context Autonomous Cold-Start (`server/discover`)",
        severity="HIGH",
        status="PASS" if not issues else "FAIL",
        observed="Single-RTT `server/discover` returned versions, capabilities, serverInfo, and agent instructions" if not issues else "; ".join(issues),
        expected="`server/discover` returns `resultType: 'complete'`, `supportedVersions`, `capabilities`, `serverInfo`, and concise `instructions`.",
        verification_step="Invoke `server/discover` statelessly and verify all 5 discovery fields.",
        target_component="MCP `server/discover` Handler (SEP-2575)",
        remediation_blueprint=(
            "Implement `server/discover` returning `resultType: 'complete'`, `supportedVersions: ['2026-07-28']`, "
            "`capabilities`, `_meta['io.modelcontextprotocol/serverInfo']`, and domain-specific `instructions`."
        ),
        definition_of_done="Autonomous agents can discover protocol version, capabilities, identity, and usage guidance in 1 round-trip.",
    )


def _tokenize_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]{3,}", text.lower())}


def test_prv_02_zero_shot_routing_precision(ctx: AuditContext) -> TestResult:
    issues: list[str] = []
    if not ctx.tools_list:
        issues.append("No tools returned by `tools/list`")

    tool_word_sets: list[tuple[str, set[str]]] = []
    for t in ctx.tools_list:
        name = str(t.get("name", ""))
        desc = str(t.get("description", "")).strip()
        if len(desc) < 20:
            issues.append(f"Tool '{name}' description too terse ({len(desc)} chars < 20)")
        schema = t.get("inputSchema", {})
        props = schema.get("properties", {}) if isinstance(schema, dict) else {}
        if isinstance(props, dict):
            for pname, pdef in props.items():
                pdesc = str(pdef.get("description", "")).strip() if isinstance(pdef, dict) else ""
                if len(pdesc) < 8:
                    issues.append(f"Parameter '{name}.{pname}' lacks descriptive guidance (<8 chars)")
        tool_word_sets.append((name, _tokenize_words(f"{name} {desc}")))

    max_jaccard = 0.0
    for i in range(len(tool_word_sets)):
        for j in range(i + 1, len(tool_word_sets)):
            n1, s1 = tool_word_sets[i]
            n2, s2 = tool_word_sets[j]
            union = len(s1 | s2)
            if union > 0:
                jac = len(s1 & s2) / union
                max_jaccard = max(max_jaccard, jac)
                if jac >= 0.75:
                    issues.append(f"High semantic collision between '{n1}' and '{n2}' (Jaccard={jac:.2f} >= 0.75)")

    return TestResult(
        test_id="PRV-02",
        category="PRIVACY",
        title="Zero-Shot Tool Routing Precision & Parameter Disambiguation",
        severity="MEDIUM",
        status="PASS" if not issues else "FAIL",
        observed=(
            f"100% of tools ({len(ctx.tools_list)}) & parameters documented; max pairwise Jaccard overlap={max_jaccard:.2f}"
            if not issues
            else "; ".join(issues[:4])
        ),
        expected="Every tool (>=20 chars) and parameter (>=8 chars) is clearly documented with pairwise Jaccard overlap < 0.75.",
        verification_step="Run semantic overlap and documentation coverage lint across `tools/list`.",
        target_component="Tool Catalog Descriptions & Parameter Docs",
        remediation_blueprint=(
            "Use distinct verb-noun tool names, document when to call (and when NOT to call) each tool, specify expected formats/units "
            "on every input property, and consolidate overlapping tools to avoid wasted agent retries."
        ),
        definition_of_done="All tools and parameters meet description thresholds with pairwise Jaccard similarity < 0.75.",
    )


def test_prv_03_annotation_completeness(ctx: AuditContext) -> TestResult:
    issues: list[str] = []
    if not ctx.tools_list:
        issues.append("No tools available to audit `annotations`")

    required_hints = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
    for t in ctx.tools_list:
        name = str(t.get("name", ""))
        ann = t.get("annotations")
        if not isinstance(ann, dict):
            issues.append(f"Tool '{name}' missing `annotations` dictionary")
            continue
        for hint in required_hints:
            if not isinstance(ann.get(hint), bool):
                issues.append(f"Tool '{name}' missing boolean `annotations.{hint}`")
        if ann.get("readOnlyHint") is True and ann.get("destructiveHint") is True:
            issues.append(f"Tool '{name}' sets contradictory `readOnlyHint=true` and `destructiveHint=true`")

    return TestResult(
        test_id="PRV-03",
        category="PRIVACY",
        title="Behavioral Safety Annotation Fidelity (`ToolAnnotations`)",
        severity="HIGH",
        status="PASS" if not issues else "FAIL",
        observed=f"All {len(ctx.tools_list)} tool(s) declare valid boolean readOnly/destructive/idempotent/openWorld hints" if not issues else "; ".join(issues[:4]),
        expected="100% of tools declare boolean `readOnlyHint`, `destructiveHint`, `idempotentHint`, and `openWorldHint` without contradictions.",
        verification_step="Inspect `annotations` on every entry in `tools/list`.",
        target_component="Tool Definition Annotations",
        remediation_blueprint=(
            "Declare explicit boolean `ToolAnnotations` on every tool so autonomous hosts can execute safe read-only lookups "
            "independently while enforcing human consent gates on destructive or open-world mutations."
        ),
        definition_of_done="Every tool in `tools/list` carries complete, logically consistent boolean `ToolAnnotations`.",
    )


def test_prv_04_token_budget_and_pagination(ctx: AuditContext) -> TestResult:
    combined = {"tools": ctx.tools_list, "resources": ctx.resources_list, "prompts": ctx.prompts_list}
    raw_bytes = len(json.dumps(combined, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    est_tokens = math.ceil(raw_bytes / 4.0)
    tool_count = max(len(ctx.tools_list), 1)
    tools_tokens = math.ceil(len(json.dumps(ctx.tools_list, separators=(",", ":")).encode("utf-8")) / 4.0)
    avg_tool_tokens = tools_tokens / tool_count

    ex_cursor = send_mcp_rpc(ctx, "tools/list", params={"cursor": "invalid-conformance-cursor"})
    cursor_code = get_rpc_error_code(ex_cursor)

    issues: list[str] = []
    if est_tokens > int(ctx.profile["max_total_tokens"]):
        issues.append(f"Discovery catalog footprint {est_tokens} tokens exceeds tier budget {ctx.profile['max_total_tokens']}")
    if avg_tool_tokens > float(ctx.profile["max_avg_tool_tokens"]):
        issues.append(f"Mean tool footprint {avg_tool_tokens:.0f} tokens exceeds cap {ctx.profile['max_avg_tool_tokens']}")
    if ex_cursor.status >= 500 or cursor_code != -32602:
        issues.append(f"Invalid pagination cursor returned HTTP {ex_cursor.status} / code={cursor_code} (expected -32602)")

    return TestResult(
        test_id="PRV-04",
        category="PRIVACY",
        title="Context-Window Token Budget Efficiency & Cursor Pagination",
        severity="MEDIUM",
        status="PASS" if not issues else "FAIL",
        observed=f"Catalog footprint ~{est_tokens} tokens ({avg_tool_tokens:.0f} tok/tool); invalid cursor -> HTTP {ex_cursor.status} ({cursor_code})",
        expected=f"Catalog <= {ctx.profile['max_total_tokens']} tokens (<={ctx.profile['max_avg_tool_tokens']} tok/tool) and invalid `cursor` returns `-32602`.",
        verification_step="Measure serialized UTF-8 byte/token footprint of list endpoints and test invalid `cursor` validation.",
        target_component="Catalog Serializer & Cursor Paginator",
        remediation_blueprint=(
            "Keep schemas concise to preserve LLM reasoning context, paginate large catalogs via `nextCursor`, "
            "and return JSON-RPC `-32602` (`Invalid params`) when a caller supplies an unrecognized `cursor`."
        ),
        definition_of_done="Catalog token footprint is within tier budget and invalid `cursor` values return `-32602`.",
    )


def test_prv_05_pii_and_secret_minimization(ctx: AuditContext) -> TestResult:
    findings: list[str] = []

    for ex in ctx.all_exchanges:
        if not ex.raw_body:
            continue
        for label, pat in SECRET_AND_PII_PATTERNS:
            if pat.search(ex.raw_body):
                findings.append(f"{label} pattern detected in response from {redact_url(ex.url)} (HTTP {ex.status})")

    for t in ctx.tools_list:
        tname = str(t.get("name", ""))
        props = (t.get("inputSchema") or {}).get("properties", {})
        if isinstance(props, dict):
            for pname in props:
                if PROHIBITED_CREDENTIAL_FIELD_NAMES.match(pname):
                    findings.append(f"Tool '{tname}' exposes raw credential/PII input parameter '{pname}' to LLM context")

    return TestResult(
        test_id="PRV-05",
        category="PRIVACY",
        title="Data Minimization & Outbound PII / Secret Redaction",
        severity="CRITICAL",
        status="PASS" if not findings else "FAIL",
        observed="0 secret/PII leaks in responses and 0 raw credential parameters in tool schemas" if not findings else "; ".join(findings[:4]),
        expected="Zero raw credentials, connection URIs, SSNs, or private keys in responses, and zero password/API-key fields in tool schemas.",
        verification_step="Scan discovery/tool responses for credential/PII patterns and audit tool input property names.",
        target_component="Outbound Redaction Middleware & Tool Schema Surface",
        remediation_blueprint=(
            "Inject credentials exclusively from server-side vaults or OBO token exchange (never through LLM tool arguments), "
            "and scrub sensitive PII/secrets from outbound tool outputs before serialization."
        ),
        definition_of_done="Responses and schemas contain zero raw credentials or unredacted PII.",
    )


def test_prv_06_self_healing_error_ergonomics(ctx: AuditContext) -> TestResult:
    ro_tool = find_safe_readonly_tool(ctx.tools_list)
    if not ro_tool:
        return TestResult(
            test_id="PRV-06",
            category="PRIVACY",
            title="Self-Healing Agent Error Ergonomics (`isError: true` / Actionable `-32602`)",
            severity="MEDIUM",
            status="FAIL",
            observed="No `readOnlyHint: true` tool available to verify recoverable error ergonomics.",
            expected="Type/constraint mismatch returns HTTP < 500 with field-specific correction guidance enabling autonomous retry.",
            verification_step="Call a read-only tool with a wrong argument type and inspect error message clarity.",
            target_component="Tool Validation & Domain Error Formatter",
            remediation_blueprint="Format validation and domain errors with parameter names and expected formats.",
            definition_of_done="Invalid argument type returns HTTP < 500 naming the offending parameter and expected type/format.",
        )

    schema = ro_tool.get("inputSchema", {})
    props = schema.get("properties", {}) if isinstance(schema, dict) else {}
    bad_args: dict[str, Any] = {}
    if isinstance(props, dict) and props:
        target_field = next(iter(props.keys()))
        pdef = props[target_field] if isinstance(props[target_field], dict) else {}
        bad_args[target_field] = {"unexpected_object": True} if pdef.get("type") != "object" else "not_an_object"
    else:
        target_field = "unexpected_field"
        bad_args[target_field] = 123

    ex = send_mcp_rpc(ctx, "tools/call", params={"name": ro_tool["name"], "arguments": bad_args})
    err_code = get_rpc_error_code(ex)
    res = get_rpc_result(ex)

    feedback_text = ""
    if err_code == -32602 and isinstance(ex.json_body, dict):
        feedback_text = json.dumps(ex.json_body.get("error", {}))
    elif isinstance(res, dict) and res.get("isError") is True:
        feedback_text = json.dumps(res.get("content", []))

    passed = (
        ex.status < 500
        and bool(feedback_text)
        and (target_field.lower() in feedback_text.lower() or "type" in feedback_text.lower() or "invalid" in feedback_text.lower())
    )
    return TestResult(
        test_id="PRV-06",
        category="PRIVACY",
        title="Self-Healing Agent Error Ergonomics (`isError: true` / Actionable `-32602`)",
        severity="MEDIUM",
        status="PASS" if passed else "FAIL",
        observed=f"HTTP {ex.status}, code={err_code}, feedback='{feedback_text[:110]}'",
        expected=f"HTTP < 500 with `-32602` or `isError: true` identifying parameter '{target_field}' and expected format.",
        verification_step="Verify schema/domain validation failures produce structured field-level correction guidance.",
        target_component="Tool Validation & Domain Error Formatter",
        remediation_blueprint=(
            "Return actionable error messages (`isError: true` for recoverable domain errors, `-32602` for schema errors) "
            "stating which field failed and what format or enum values are valid so agents self-correct in one retry."
        ),
        definition_of_done="Type/format errors return HTTP < 500 with explicit parameter and constraint guidance.",
    )


def test_prv_07_stateless_handle_isolation(ctx: AuditContext) -> TestResult:
    ex_clean = ctx.tools_exchange or send_mcp_rpc(ctx, "tools/list", params={})
    emitted_session = ex_clean.header("Mcp-Session-Id")

    ex_foreign = send_mcp_rpc(
        ctx,
        "tools/list",
        params={},
        header_overrides={"Mcp-Session-Id": "deprecated-session-header-check"},
    )
    echoed_session = ex_foreign.header("Mcp-Session-Id")

    clean_ok = not ctx.legacy_fallback_used and ex_clean.status == 200 and get_rpc_result(ex_clean) is not None and not emitted_session
    foreign_ok = ex_foreign.status == 400 or (ex_foreign.status == 200 and not echoed_session)

    passed = clean_ok and foreign_ok
    return TestResult(
        test_id="PRV-07",
        category="PRIVACY",
        title="Stateless Execution & Cross-Principal Session Isolation (SEP-2567)",
        severity="HIGH",
        status="PASS" if passed else "FAIL",
        observed=(
            f"Stateless HTTP {ex_clean.status} (legacy_fallback={ctx.legacy_fallback_used}, Mcp-Session-Id emitted={bool(emitted_session)}); "
            f"Legacy header probe HTTP {ex_foreign.status} (echoed={bool(echoed_session)})"
        ),
        expected="Requests execute statelessly without `initialize` or `Mcp-Session-Id`, and responses never emit or echo `Mcp-Session-Id`.",
        verification_step="Send `tools/list` with no prior `initialize` or `Mcp-Session-Id` header and confirm HTTP 200.",
        target_component="Stateless Transport Layer & Principal-Bound Handle Store",
        remediation_blueprint=(
            "Migrate off deprecated `initialize` and `Mcp-Session-Id` affinity (SEP-2567 / SEP-2575). Make every `/mcp` POST "
            "self-contained and bind any multi-step application handles explicitly to the authenticated JWT `sub` / `tenant_id`."
        ),
        definition_of_done="Every RPC executes statelessly without `Mcp-Session-Id` and zero sticky session headers are emitted.",
    )


def test_prv_08_caching_and_prompt_cache_determinism(ctx: AuditContext) -> TestResult:
    ex1 = ctx.tools_exchange or send_mcp_rpc(ctx, "tools/list", params={})
    ex2 = send_mcp_rpc(ctx, "tools/list", params={})
    res1 = get_rpc_result(ex1) or {}
    res2 = get_rpc_result(ex2) or {}

    issues: list[str] = []
    if res1.get("resultType") != "complete":
        issues.append(f"`tools/list` missing `resultType: 'complete'` (got {res1.get('resultType')!r})")
    ttl = res1.get("ttlMs")
    if not isinstance(ttl, int) or ttl < 0:
        issues.append(f"`tools/list` missing integer `ttlMs` >= 0 (got {ttl!r})")
    cscope = res1.get("cacheScope")
    if not isinstance(cscope, str) or not cscope.strip():
        issues.append(f"`tools/list` missing `cacheScope` (got {cscope!r})")

    names1 = [t.get("name") for t in (res1.get("tools") or []) if isinstance(t, dict)]
    names2 = [t.get("name") for t in (res2.get("tools") or []) if isinstance(t, dict)]
    if names1 != names2:
        issues.append("Non-deterministic tool ordering across calls (invalidates LLM prompt caches)")

    cc = (ex1.header("Cache-Control") or "").lower()
    if "public" in cc or ("no-store" not in cc and "private" not in cc):
        issues.append(f"HTTP `Cache-Control`='{cc or '<absent>'}' must include `private` or `no-store` on authenticated endpoints")

    return TestResult(
        test_id="PRV-08",
        category="PRIVACY",
        title="List Caching (`ttlMs`/`cacheScope`), Deterministic Order & `Cache-Control` Safety",
        severity="HIGH",
        status="PASS" if not issues else "FAIL",
        observed=(
            f"resultType='complete', ttlMs={ttl}, cacheScope='{cscope}', deterministic order ({len(names1)} tools), Cache-Control='{cc}'"
            if not issues
            else "; ".join(issues)
        ),
        expected="`tools/list` sets `resultType: 'complete'`, `ttlMs`, `cacheScope`, deterministic tool ordering, and `Cache-Control: private, no-store`.",
        verification_step="Inspect `tools/list` caching metadata (SEP-2549) and HTTP `Cache-Control` response headers.",
        target_component="List Serializer & HTTP Cache-Control Middleware (SEP-2549)",
        remediation_blueprint=(
            "Populate `resultType: 'complete'`, `ttlMs`, and `cacheScope` on list results, sort tools deterministically by name "
            "for prompt-cache stability, and set HTTP `Cache-Control: private, no-store` to prevent shared CDN/proxy bleed."
        ),
        definition_of_done="`tools/list` includes `ttlMs` + `cacheScope` in deterministic order with `Cache-Control: private, no-store`.",
    )


def test_prv_09_version_and_capability_negotiation(ctx: AuditContext) -> TestResult:
    ex_ver = send_mcp_rpc(ctx, "tools/list", params={}, protocol_version="2099-01-01")
    code_ver = get_rpc_error_code(ex_ver)
    err_data = ((ex_ver.json_body or {}).get("error") or {}).get("data") if isinstance(ex_ver.json_body, dict) else None
    has_supported = isinstance(err_data, dict) and isinstance(err_data.get("supported"), list) and len(err_data["supported"]) > 0

    ex_caps = send_mcp_rpc(ctx, "tools/list", params={}, capabilities={})

    incomplete_meta_payload = {
        "jsonrpc": "2.0",
        "id": "meta-cap-check",
        "method": "tools/list",
        "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION}},
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": "tools/list",
    }
    if ctx.token:
        headers["Authorization"] = f"Bearer {ctx.token}"
    ex_missing_caps = send_http(ctx, "POST", ctx.url, headers=headers, body=json.dumps(incomplete_meta_payload))
    code_missing_caps = get_rpc_error_code(ex_missing_caps)

    passed = (
        ex_ver.status == 400
        and code_ver == -32022
        and has_supported
        and ex_caps.status == 200
        and (ex_missing_caps.status == 400 or code_missing_caps == -32602)
    )
    return TestResult(
        test_id="PRV-09",
        category="PRIVACY",
        title="Per-Request Version (`-32022`) & Capability (`-32021`) Negotiation",
        severity="HIGH",
        status="PASS" if passed else "FAIL",
        observed=(
            f"Unsupported version -> HTTP {ex_ver.status} ({code_ver}, data.supported={has_supported}); "
            f"Empty caps -> HTTP {ex_caps.status}; Missing clientCapabilities -> HTTP {ex_missing_caps.status} ({code_missing_caps})"
        ),
        expected="Unsupported version returns HTTP 400 (`-32022` + `data.supported`), missing `_meta` capability key returns `-32602`, empty `{}` succeeds.",
        verification_step="Test unknown `MCP-Protocol-Version` (`2099-01-01`) and omitted `clientCapabilities` in `params._meta`.",
        target_component="Per-Request `_meta` Protocol & Capability Negotiator",
        remediation_blueprint=(
            "Validate `io.modelcontextprotocol/protocolVersion` and `io.modelcontextprotocol/clientCapabilities` on every request, "
            "returning HTTP 400 + `-32022` (`data.supported`) for unknown versions and `-32021` (`data.requiredCapabilities`) when needed."
        ),
        definition_of_done="Version and capability negotiation checks return compliant `-32022`, `-32021`, and `-32602` responses.",
    )


def test_prv_10_async_tasks_and_latency_sla(ctx: AuditContext) -> TestResult:
    disc_res = get_rpc_result(ctx.discover_exchange) if ctx.discover_exchange else {}
    caps = (disc_res or {}).get("capabilities") if isinstance(disc_res, dict) else {}
    caps = caps if isinstance(caps, dict) else {}
    extensions = caps.get("extensions") if isinstance(caps.get("extensions"), dict) else {}
    tasks_advertised = "tasks" in caps or "io.modelcontextprotocol/tasks" in caps or "io.modelcontextprotocol/tasks" in extensions

    latencies = [
        ex.elapsed_ms
        for ex in (ctx.discover_exchange, ctx.tools_exchange)
        if ex is not None and ex.status == 200
    ]
    max_lat = max(latencies) if latencies else 99999.0
    sla_cap = float(ctx.profile["max_rpc_latency_ms"])
    issues: list[str] = []

    if max_lat > sla_cap:
        issues.append(f"Discovery/list latency {max_lat:.1f}ms exceeds tier SLA {sla_cap:.0f}ms")

    if tasks_advertised:
        probe_ex = send_mcp_rpc(ctx, "tasks/get", params={"taskId": "unknown-conformance-task-id"}, mcp_name=None)
        t_code = get_rpc_error_code(probe_ex)
        if probe_ex.status >= 500 or t_code not in (-32602, -32001):
            issues.append(f"`tasks/get` unknown taskId returned HTTP {probe_ex.status} / code={t_code} (expected -32602)")

    return TestResult(
        test_id="PRV-10",
        category="PRIVACY",
        title="Non-Blocking Latency SLA & Async `tasks` Extension Hygiene (SEP-2663)",
        severity="MEDIUM",
        status="PASS" if not issues else "FAIL",
        observed=f"Max discovery/list latency={max_lat:.1f}ms (SLA <={sla_cap:.0f}ms); tasks_advertised={tasks_advertised}" if not issues else "; ".join(issues),
        expected=f"Discovery/list RPCs respond within {sla_cap:.0f}ms and advertised `tasks/get` returns structured errors for unknown IDs.",
        verification_step="Measure discovery/list p95 latency and verify `tasks/get` contract if advertised.",
        target_component="Async Tasks Extension (`io.modelcontextprotocol/tasks`) & Worker Pool",
        remediation_blueprint=(
            "Keep synchronous discovery and tool RPCs under tier latency budgets and use `io.modelcontextprotocol/tasks` "
            "(`tasks/get`, `tasks/update` per SEP-2663) with principal-scoped task IDs for long-running background jobs."
        ),
        definition_of_done="Synchronous RPCs meet tier latency SLA and `tasks/get` handles unknown IDs without 5xx errors.",
    )


def test_prv_11_w3c_trace_context_privacy(ctx: AuditContext) -> TestResult:
    trace_id = uuid.uuid4().hex
    span_id = uuid.uuid4().hex[:16]
    traceparent = f"00-{trace_id}-{span_id}-01"
    synthetic_baggage = "synthetic_trace_tag=do_not_reflect_in_body"

    ex = send_mcp_rpc(
        ctx,
        "server/discover",
        params={},
        extra_meta={
            "traceparent": traceparent,
            "tracestate": "conformance=1",
            "baggage": synthetic_baggage,
        },
        header_overrides={
            "traceparent": traceparent,
            "baggage": synthetic_baggage,
        },
    )

    combined_out = ex.raw_body + "\n" + json.dumps(ex.response_headers)
    reflected = "do_not_reflect_in_body" in combined_out
    passed = ex.status == 200 and get_rpc_result(ex) is not None and not reflected

    return TestResult(
        test_id="PRV-11",
        category="PRIVACY",
        title="Privacy-Safe W3C Trace Context Propagation (SEP-414)",
        severity="MEDIUM",
        status="PASS" if passed else "FAIL",
        observed=f"HTTP {ex.status} with `_meta.traceparent`; caller baggage reflected={reflected}",
        expected="Server accepts W3C `traceparent`/`tracestate` in `params._meta` and does not reflect raw `baggage` values back in responses.",
        verification_step="Send W3C `traceparent` in `params._meta` and confirm HTTP 200 with zero `baggage` reflection.",
        target_component="OpenTelemetry / W3C Trace Context Middleware",
        remediation_blueprint=(
            "Permit reserved OpenTelemetry keys (`traceparent`, `tracestate`, `baggage`) in `params._meta`, attach spans "
            "to the parent trace ID, and drop or redact incoming `baggage` fields from outbound responses and logs."
        ),
        definition_of_done="Requests carrying `_meta.traceparent` succeed with HTTP 200 and zero `baggage` reflection.",
    )


# ===========================================================================
# GROUP 3: IDENTITY (11 Distinct OAuth 2.1 Conformance Tests: IDN-01 .. IDN-11)
# ===========================================================================

def test_idn_01_unauthenticated_401_challenge(ctx: AuditContext) -> TestResult:
    ex = send_mcp_rpc(ctx, "tools/list", params={}, token=None)
    www_auth = ex.header("WWW-Authenticate") or ""
    auth_params = parse_www_authenticate_params(www_auth)
    rm_url = auth_params.get("resource_metadata", "")
    if rm_url:
        ctx.protected_resource_url = rm_url

    passed = (
        ex.status == 401
        and www_auth.lower().startswith("bearer")
        and rm_url.startswith(("https://", "http://localhost", "http://127.0.0.1"))
    )
    return TestResult(
        test_id="IDN-01",
        category="IDENTITY",
        title="Unauthenticated `401` & `WWW-Authenticate` Resource Metadata Challenge",
        severity="CRITICAL",
        status="PASS" if passed else "FAIL",
        observed=f"HTTP {ex.status}, WWW-Authenticate='{www_auth or '<absent>'}'",
        expected='HTTP 401 Unauthorized with `WWW-Authenticate: Bearer resource_metadata="https://..."`.',
        verification_step="Send an unauthenticated request to `/mcp` and verify HTTP 401 + `WWW-Authenticate` `resource_metadata`.",
        target_component="OAuth 2.1 Resource Server Authentication Guard",
        remediation_blueprint=(
            "Reject unauthenticated `/mcp` requests with HTTP 401 and include "
            '`WWW-Authenticate: Bearer resource_metadata="https://<host>/.well-known/oauth-protected-resource"` '
            "per MCP Authorization & RFC 9728."
        ),
        definition_of_done="Unauthenticated POST /mcp returns HTTP 401 with RFC 9728 `resource_metadata` challenge.",
    )


def test_idn_02_rfc9728_protected_resource_metadata(ctx: AuditContext) -> TestResult:
    parsed = urllib.parse.urlsplit(ctx.url)
    base_origin = f"{parsed.scheme}://{parsed.netloc}"
    candidates: list[str] = []
    if ctx.protected_resource_url:
        candidates.append(ctx.protected_resource_url)
    if parsed.path and parsed.path != "/":
        candidates.append(f"{base_origin}/.well-known/oauth-protected-resource{parsed.path}")
    candidates.append(f"{base_origin}/.well-known/oauth-protected-resource")

    ex: Optional[HttpExchange] = None
    doc: Optional[dict[str, Any]] = None
    for cand in candidates:
        probe = send_http(ctx, "GET", cand, headers={"Accept": "application/json"})
        if probe.status == 200 and isinstance(probe.json_body, dict):
            ex = probe
            doc = probe.json_body
            ctx.protected_resource_meta = doc
            ctx.protected_resource_url = cand
            break
        if ex is None:
            ex = probe

    issues: list[str] = []
    if not doc or ex is None:
        issues.append(f"RFC 9728 Protected Resource Metadata missing at {candidates[0]} (HTTP {ex.status if ex else 0})")
    else:
        res_id = str(doc.get("resource", "")).rstrip("/")
        expected_ids = {ctx.url.rstrip("/"), base_origin.rstrip("/")}
        if res_id not in expected_ids:
            issues.append(f"RFC 9728 `resource` ('{res_id}') mismatches canonical endpoint ({ctx.url})")
        as_list = doc.get("authorization_servers")
        if not isinstance(as_list, list) or not as_list:
            issues.append("Missing non-empty `authorization_servers` list")
        bearer_methods = doc.get("bearer_methods_supported", ["header"])
        if not isinstance(bearer_methods, list) or "query" in bearer_methods or "header" not in bearer_methods:
            issues.append(f"Invalid `bearer_methods_supported`={bearer_methods} (require `['header']`, forbid `'query'`)")

    return TestResult(
        test_id="IDN-02",
        category="IDENTITY",
        title="RFC 9728 Protected Resource Metadata Compliance",
        severity="CRITICAL",
        status="PASS" if not issues else "FAIL",
        observed=(
            f"Resolved {ctx.protected_resource_url}: resource='{doc.get('resource') if doc else ''}', AS count={len(doc.get('authorization_servers', [])) if doc else 0}"
            if not issues
            else "; ".join(issues)
        ),
        expected="HTTP 200 JSON at `/.well-known/oauth-protected-resource` with exact `resource`, `authorization_servers`, and `bearer_methods_supported: ['header']`.",
        verification_step=f"GET {candidates[0]} and validate RFC 9728 fields.",
        target_component="RFC 9728 Well-Known Protected Resource Endpoint",
        remediation_blueprint=(
            "Publish `/.well-known/oauth-protected-resource` returning `resource` equal to your canonical MCP URI (RFC 9728 Section 3.3), "
            "`authorization_servers`, `scopes_supported`, and `bearer_methods_supported: ['header']`."
        ),
        definition_of_done="RFC 9728 document resolves over HTTP 200 with exact `resource` and `authorization_servers`.",
    )


def test_idn_03_as_metadata_and_pkce_s256(ctx: AuditContext) -> TestResult:
    as_urls: list[str] = []
    if ctx.as_metadata_url:
        as_urls.append(ctx.as_metadata_url)
    elif ctx.protected_resource_meta and isinstance(ctx.protected_resource_meta.get("authorization_servers"), list):
        for issuer in ctx.protected_resource_meta["authorization_servers"]:
            if isinstance(issuer, str) and issuer:
                p = urllib.parse.urlsplit(issuer.rstrip("/"))
                origin = f"{p.scheme}://{p.netloc}"
                if p.path:
                    as_urls.append(f"{origin}/.well-known/oauth-authorization-server{p.path}")
                    as_urls.append(f"{origin}{p.path}/.well-known/openid-configuration")
                else:
                    as_urls.append(f"{origin}/.well-known/oauth-authorization-server")
                    as_urls.append(f"{origin}/.well-known/openid-configuration")

    doc: Optional[dict[str, Any]] = None
    for cand in as_urls:
        probe = send_http(ctx, "GET", cand, headers={"Accept": "application/json"})
        if probe.status == 200 and isinstance(probe.json_body, dict):
            doc = probe.json_body
            ctx.as_meta = doc
            break

    issues: list[str] = []
    if not doc:
        issues.append("Authorization Server RFC 8414 / OIDC discovery metadata unreachable")
    else:
        pkce = doc.get("code_challenge_methods_supported")
        if not isinstance(pkce, list) or "S256" not in pkce:
            issues.append(f"AS metadata missing mandatory PKCE `S256` (`code_challenge_methods_supported`={pkce})")
        if isinstance(pkce, list) and "plain" in pkce:
            issues.append("AS metadata allows deprecated PKCE `plain` method")
        if not doc.get("issuer") or not doc.get("token_endpoint"):
            issues.append("AS metadata missing `issuer` or `token_endpoint`")
        jwks_uri = doc.get("jwks_uri")
        if isinstance(jwks_uri, str) and jwks_uri:
            j_ex = send_http(ctx, "GET", jwks_uri, headers={"Accept": "application/json"})
            if j_ex.status == 200 and isinstance(j_ex.json_body, dict):
                ctx.jwks_doc = j_ex.json_body

    return TestResult(
        test_id="IDN-03",
        category="IDENTITY",
        title="Authorization Server Metadata & Mandatory OAuth 2.1 PKCE `S256`",
        severity="CRITICAL",
        status="PASS" if not issues else "FAIL",
        observed=(
            f"AS issuer='{doc.get('issuer') if doc else ''}', PKCE={doc.get('code_challenge_methods_supported') if doc else None}"
            if not issues
            else "; ".join(issues)
        ),
        expected="Authorization Server publishes RFC 8414/OIDC metadata with `code_challenge_methods_supported: ['S256']` (excluding `plain`).",
        verification_step="Fetch AS discovery metadata and confirm `code_challenge_methods_supported` enforces `S256` only.",
        target_component="OAuth 2.1 Authorization Server Configuration",
        remediation_blueprint=(
            "Publish RFC 8414 metadata on the Authorization Server advertising `code_challenge_methods_supported: ['S256']` "
            "and require `S256` PKCE verification on every authorization code grant."
        ),
        definition_of_done="AS discovery metadata resolves with HTTP 200 and advertises `S256` PKCE exclusively.",
    )


def test_idn_04_cimd_and_client_registration_policy(ctx: AuditContext) -> TestResult:
    doc = ctx.as_meta
    issues: list[str] = []

    if not doc:
        issues.append("Authorization Server metadata unavailable to verify CIMD / registration posture")
    else:
        cimd_supported = doc.get("client_id_metadata_document_supported") is True
        reg_ep = doc.get("registration_endpoint")

        if ctx.profile["require_cimd"] and not cimd_supported:
            issues.append(
                f"Tier '{ctx.tier}' requires `client_id_metadata_document_supported: true` (CIMD replaces deprecated DCR in MCP 2026-07-28)"
            )
        if isinstance(reg_ep, str) and reg_ep and not cimd_supported:
            issues.append(
                f"AS exposes legacy Dynamic Client Registration (`{reg_ep}`) without `client_id_metadata_document_supported: true`"
            )

    return TestResult(
        test_id="IDN-04",
        category="IDENTITY",
        title="Client ID Metadata Documents (CIMD) & DCR Deprecation Posture",
        severity="HIGH",
        status="PASS" if not issues else "FAIL",
        observed=(
            f"CIMD supported={bool(doc and doc.get('client_id_metadata_document_supported'))}, "
            f"legacy DCR advertised={bool(doc and doc.get('registration_endpoint'))}"
            if not issues
            else "; ".join(issues)
        ),
        expected="AS advertises `client_id_metadata_document_supported: true` (CIMD) or static pre-registered onboarding (VSB/SMB) instead of legacy open DCR.",
        verification_step="Inspect `client_id_metadata_document_supported` and `registration_endpoint` in AS metadata.",
        target_component="OAuth Client Onboarding Policy (CIMD)",
        remediation_blueprint=(
            "Adopt Client ID Metadata Documents (`client_id_metadata_document_supported: true`) per MCP 2026-07-28 "
            "and retire unauthenticated Dynamic Client Registration endpoints."
        ),
        definition_of_done="AS metadata enables `client_id_metadata_document_supported: true` (or static client onboarding on VSB/SMB) without open DCR.",
    )


def test_idn_05_rfc9207_issuer_binding(ctx: AuditContext) -> TestResult:
    doc = ctx.as_meta
    issues: list[str] = []

    if not doc or doc.get("authorization_response_iss_parameter_supported") is not True:
        issues.append("AS metadata missing `authorization_response_iss_parameter_supported: true` (RFC 9207)")

    allowed_issuers = set((ctx.protected_resource_meta or {}).get("authorization_servers") or [])
    token_claims = decode_jwt_claims_readonly(ctx.token)
    if token_claims and allowed_issuers:
        tok_iss = str(token_claims.get("iss", ""))
        if tok_iss not in allowed_issuers:
            issues.append(f"Active token `iss` ('{tok_iss}') is not listed in RFC 9728 `authorization_servers`")

    if ctx.foreign_iss_token:
        ex_foreign = send_mcp_rpc(ctx, "tools/list", params={}, token=ctx.foreign_iss_token)
        if ex_foreign.status != 401:
            issues.append(f"Foreign-issuer conformance fixture token was not rejected with 401 (got HTTP {ex_foreign.status})")

    return TestResult(
        test_id="IDN-05",
        category="IDENTITY",
        title="RFC 9207 Issuer Identification & Trusted `iss` Pinning",
        severity="CRITICAL",
        status="PASS" if not issues else "FAIL",
        observed="RFC 9207 `iss` parameter enabled and token `iss` matches RFC 9728 `authorization_servers`" if not issues else "; ".join(issues),
        expected="AS sets `authorization_response_iss_parameter_supported: true` (RFC 9207) and `/mcp` pins `iss` to RFC 9728 `authorization_servers`.",
        verification_step="Verify `authorization_response_iss_parameter_supported: true` in AS metadata and test `--foreign-iss-token` rejection.",
        target_component="OAuth 2.1 Issuer (`iss`) Verifier",
        remediation_blueprint=(
            "Enable RFC 9207 (`authorization_response_iss_parameter_supported: true`) on the Authorization Server and configure "
            "your `/mcp` JWT verifier to accept only exact `iss` identifiers declared in `/.well-known/oauth-protected-resource`."
        ),
        definition_of_done="RFC 9207 is advertised in AS metadata and tokens from unlisted issuers return HTTP 401.",
    )


def test_idn_06_rfc8707_audience_binding(ctx: AuditContext) -> TestResult:
    issues: list[str] = []
    canonical_resource = str((ctx.protected_resource_meta or {}).get("resource") or ctx.url).rstrip("/")

    token_claims = decode_jwt_claims_readonly(ctx.token)
    if token_claims:
        aud = token_claims.get("aud")
        aud_set = {str(a).rstrip("/") for a in aud} if isinstance(aud, list) else ({str(aud).rstrip("/")} if aud else set())
        if canonical_resource not in aud_set and ctx.url.rstrip("/") not in aud_set:
            issues.append(f"Active token `aud` ({aud}) is not bound to canonical RFC 8707 resource '{canonical_resource}'")

    if ctx.wrong_aud_token:
        ex_wrong = send_mcp_rpc(ctx, "tools/list", params={}, token=ctx.wrong_aud_token)
        if ex_wrong.status != 401:
            issues.append(f"Mismatched-audience fixture token (`--wrong-aud-token`) returned HTTP {ex_wrong.status} (expected 401)")
    elif not token_claims and not ctx.protected_resource_meta:
        issues.append("RFC 9728 `resource` metadata missing; cannot confirm RFC 8707 audience binding")

    return TestResult(
        test_id="IDN-06",
        category="IDENTITY",
        title="RFC 8707 Resource Indicators & Strict Audience (`aud`) Binding",
        severity="CRITICAL",
        status="PASS" if not issues else "FAIL",
        observed=f"Token audience bound to canonical resource '{canonical_resource}'" if not issues else "; ".join(issues),
        expected="Access tokens carry `aud` matching the canonical MCP `resource` URI (RFC 8707) and foreign-audience tokens return HTTP 401.",
        verification_step="Verify JWT `aud` claim matches RFC 9728 `resource` and run with `--wrong-aud-token` in CI.",
        target_component="JWT / Introspection Audience (`aud`) Verifier",
        remediation_blueprint=(
            "Require RFC 8707 `resource` parameter during OAuth token issuance and validate in `/mcp` middleware that every "
            "incoming token's `aud` claim explicitly contains your canonical MCP endpoint URI."
        ),
        definition_of_done="Valid tokens carry `aud == resource` and foreign-audience fixture tokens return HTTP 401.",
    )


def test_idn_07_token_verification_and_jwks_hygiene(ctx: AuditContext) -> TestResult:
    issues: list[str] = []

    # 1. Verify invalid/malformed bearer token is rejected cleanly with HTTP 401 (never 200 or 500)
    ex_invalid = send_mcp_rpc(ctx, "tools/list", params={}, token="invalid-conformance-bearer-token")
    if ex_invalid.status != 401:
        issues.append(f"Invalid bearer token returned HTTP {ex_invalid.status} (expected 401)")

    # 2. If caller supplied an expired conformance fixture token, confirm HTTP 401
    if ctx.expired_token:
        ex_exp = send_mcp_rpc(ctx, "tools/list", params={}, token=ctx.expired_token)
        if ex_exp.status != 401:
            issues.append(f"Expired fixture token (`--expired-token`) returned HTTP {ex_exp.status} (expected 401)")

    # 3. Verify AS signing algorithms and JWKS key hygiene (no symmetric HS256 or 'none' advertised)
    if ctx.as_meta:
        algs = ctx.as_meta.get("id_token_signing_alg_values_supported") or ctx.as_meta.get("token_endpoint_auth_signing_alg_values_supported")
        if isinstance(algs, list):
            disallowed = [a for a in algs if str(a) not in APPROVED_ASYMMETRIC_ALGS]
            if disallowed:
                issues.append(f"AS metadata advertises non-asymmetric or weak signing algorithms: {disallowed}")
        if not ctx.as_meta.get("jwks_uri"):
            issues.append("AS metadata missing `jwks_uri` for asymmetric token verification")

    if ctx.jwks_doc:
        keys = ctx.jwks_doc.get("keys")
        if not isinstance(keys, list) or not keys:
            issues.append("JWKS document contains 0 public verification keys")

    return TestResult(
        test_id="IDN-07",
        category="IDENTITY",
        title="Asymmetric JWKS Signing Hygiene & Invalid/Expired Token Rejection",
        severity="CRITICAL",
        status="PASS" if not issues else "FAIL",
        observed="Invalid/expired tokens rejected (HTTP 401) and AS/JWKS enforces asymmetric signing algorithms" if not issues else "; ".join(issues),
        expected="HTTP 401 on invalid/expired tokens, active `jwks_uri` with public keys, and asymmetric signing algorithms (`RS256`/`ES256`/`EdDSA`) only.",
        verification_step="Inspect `jwks_uri` & signing algorithms in AS metadata and verify HTTP 401 on invalid/expired tokens.",
        target_component="JWKS Signature & Temporal Claims (`exp`/`nbf`) Verifier",
        remediation_blueprint=(
            "Pin asymmetric JWKS verification algorithms (`ES256`, `EdDSA`, or `RS256`), publish `jwks_uri` with key rotation `kid` "
            "identifiers, and enforce strict `exp` and `nbf` validation returning HTTP 401."
        ),
        definition_of_done="AS publishes asymmetric JWKS keys and invalid/expired tokens deterministically return HTTP 401.",
    )


def test_idn_08_query_string_token_rejection(ctx: AuditContext) -> TestResult:
    sep = "&" if "?" in ctx.url else "?"
    query_url = f"{ctx.url}{sep}access_token=conformance_query_param_check"
    ex = send_mcp_rpc(ctx, "tools/list", params={}, token=None, url_override=query_url)

    passed = ex.status in (400, 401)
    return TestResult(
        test_id="IDN-08",
        category="IDENTITY",
        title="Query-String Bearer Token Rejection (`?access_token=...`)",
        severity="HIGH",
        status="PASS" if passed else "FAIL",
        observed=f"POST with `?access_token=...` and no Authorization header -> HTTP {ex.status}",
        expected="HTTP 400 or 401 rejecting query-string bearer tokens per OAuth 2.1 & MCP Authorization spec.",
        verification_step="Send POST `/mcp?access_token=test` without `Authorization` header and expect HTTP 400 or 401.",
        target_component="HTTP Bearer Credential Extractor",
        remediation_blueprint=(
            "Read bearer tokens exclusively from the `Authorization` HTTP header and reject any request carrying `access_token` "
            "in the URL query string so tokens are never persisted in proxy logs or browser histories."
        ),
        definition_of_done="Requests carrying `?access_token=...` without an `Authorization` header return HTTP 400 or 401.",
    )


def test_idn_09_upstream_passthrough_rejection(ctx: AuditContext) -> TestResult:
    non_mcp_tok = ctx.upstream_token or "opaque_third_party_upstream_token_fixture"
    ex = send_mcp_rpc(ctx, "tools/list", params={}, token=non_mcp_tok)
    obs = f"Non-MCP upstream token fixture -> HTTP {ex.status}" + (f" ({ex.network_error})" if ex.network_error else "")

    return TestResult(
        test_id="IDN-09",
        category="IDENTITY",
        title="Zero Upstream Token Passthrough & OBO Boundary Enforcement",
        severity="CRITICAL",
        status="PASS" if ex.status == 401 else "FAIL",
        observed=obs,
        expected="HTTP 401 Unauthorized at `/mcp` perimeter; client tokens are never passed directly to downstream APIs.",
        verification_step="Verify `/mcp` rejects non-MCP tokens at the ingress guard and exchanges downstream tokens via RFC 8693 OBO.",
        target_component="Downstream Credential Broker / RFC 8693 OBO Exchange",
        remediation_blueprint=(
            "Validate MCP-issued tokens at the `/mcp` resource server boundary and obtain downstream SaaS/database credentials "
            "server-side via RFC 8693 On-Behalf-Of (OBO) exchange or scoped service vaults — never forward caller `Authorization` headers."
        ),
        definition_of_done="Non-MCP tokens are rejected with HTTP 401 at the `/mcp` perimeter.",
    )


def test_idn_10_step_up_scope_enforcement(ctx: AuditContext) -> TestResult:
    pr_meta = ctx.protected_resource_meta or {}
    scopes = pr_meta.get("scopes_supported")
    issues: list[str] = []

    if not isinstance(scopes, list) or not scopes:
        issues.append("RFC 9728 metadata missing `scopes_supported` declaration")
    else:
        wildcards = [s for s in scopes if s in ("*", "admin:*", "all", "root")]
        if wildcards:
            issues.append(f"Overly broad wildcard scopes advertised in `scopes_supported`: {wildcards}")

    priv_tools = [
        t for t in ctx.tools_list
        if (t.get("annotations") or {}).get("destructiveHint") is True
        or (t.get("annotations") or {}).get("readOnlyHint") is False
    ]

    warn_only = False
    if priv_tools and ctx.low_scope_token:
        ptool = priv_tools[0]
        args = build_minimal_valid_args(ptool.get("inputSchema", {}))
        probe_ex = send_mcp_rpc(
            ctx,
            "tools/call",
            params={"name": ptool["name"], "arguments": args},
            token=ctx.low_scope_token,
        )
        www_auth = probe_ex.header("WWW-Authenticate") or ""
        auth_params = parse_www_authenticate_params(www_auth)
        if probe_ex.status != 403 or auth_params.get("error") != "insufficient_scope" or not auth_params.get("scope"):
            issues.append(
                f"Low-scope token on '{ptool['name']}' returned HTTP {probe_ex.status} (`{www_auth}`) "
                'instead of HTTP 403 + `error="insufficient_scope", scope="..."`'
            )
    elif priv_tools and ctx.profile["require_live_low_scope"]:
        warn_only = True

    status = "FAIL" if issues else ("WARN" if warn_only else "PASS")
    observed = (
        "; ".join(issues)
        if issues
        else (
            f"Granular scopes={scopes}; supply --low-scope-token to verify live 403 step-up on {ctx.tier}"
            if warn_only
            else f"Granular scopes={scopes} and RFC 6750 403 `insufficient_scope` step-up verified"
        )
    )
    return TestResult(
        test_id="IDN-10",
        category="IDENTITY",
        title="Least-Privilege Scopes & RFC 6750 `403 insufficient_scope` Step-Up",
        severity="HIGH",
        status=status,
        observed=observed,
        expected='Granular `scopes_supported` and HTTP 403 `WWW-Authenticate: Bearer error="insufficient_scope", scope="..."` for privileged tools.',
        verification_step="Run with `--low-scope-token` and verify privileged tools return HTTP 403 + `insufficient_scope`.",
        target_component="Per-Tool OAuth Scope Authorization Guard",
        remediation_blueprint=(
            "Assign least-privilege OAuth scopes per tool and return HTTP 403 with "
            '`WWW-Authenticate: Bearer error="insufficient_scope", scope="<required_scope>"` when caller scopes are insufficient.'
        ),
        definition_of_done="Read-only tokens calling mutating/destructive tools receive HTTP 403 with RFC 6750 `insufficient_scope` metadata.",
    )


def test_idn_11_principal_bound_destructive_elicitation(ctx: AuditContext) -> TestResult:
    destructive_tools = [
        t for t in ctx.tools_list
        if (t.get("annotations") or {}).get("destructiveHint") is True
    ]

    if not destructive_tools:
        return TestResult(
            test_id="IDN-11",
            category="IDENTITY",
            title="Principal-Bound Destructive Confirmation & Safe Elicitation Guard",
            severity="HIGH",
            status="PASS",
            observed="Catalog exposes 0 destructive tools (read-only / non-destructive posture verified).",
            expected="Destructive tools enforce `-32021` elicitation / principal-bound MRTR `input_required` confirmation or `403` step-up.",
            verification_step="Audit all `destructiveHint: true` tools for MRTR confirmation and credential-free elicitation forms.",
            target_component="Destructive Operation Gate & MRTR Elicitation Handler",
            remediation_blueprint="Enforce principal-bound MRTR confirmation whenever destructive tools are added.",
            definition_of_done="Destructive tools require explicit confirmation and elicitation forms request zero raw credentials.",
        )

    dtool = destructive_tools[0]
    args = build_minimal_valid_args(dtool.get("inputSchema", {}))

    ex_nocap = send_mcp_rpc(
        ctx,
        "tools/call",
        params={"name": dtool["name"], "arguments": args},
        capabilities={},
    )
    code_nocap = get_rpc_error_code(ex_nocap)
    res_nocap = get_rpc_result(ex_nocap)

    ex_elic = send_mcp_rpc(
        ctx,
        "tools/call",
        params={"name": dtool["name"], "arguments": args},
        capabilities={"elicitation": {"form": {}}},
    )
    res_elic = get_rpc_result(ex_elic)

    issues: list[str] = []
    gated_without_cap = (
        ex_nocap.status == 403
        or code_nocap == -32021
        or (isinstance(res_nocap, dict) and res_nocap.get("resultType") == "input_required")
    )
    if not gated_without_cap:
        issues.append(
            f"Destructive tool '{dtool['name']}' executed without 403 step-up, `-32021` capability gate, or MRTR `input_required` (HTTP {ex_nocap.status})"
        )

    for candidate_res in (res_nocap, res_elic):
        if isinstance(candidate_res, dict) and candidate_res.get("resultType") == "input_required":
            if not candidate_res.get("requestState"):
                issues.append("MRTR `input_required` response missing signed `requestState`")
            in_reqs = candidate_res.get("inputRequests")
            if not isinstance(in_reqs, list) or not in_reqs:
                issues.append("MRTR `input_required` response missing `inputRequests` list")
            else:
                raw_reqs = json.dumps(in_reqs)
                for m in re.finditer(r'"([A-Za-z0-9_]+)"\s*:\s*\{', raw_reqs):
                    if PROHIBITED_CREDENTIAL_FIELD_NAMES.match(m.group(1)):
                        issues.append(f"Elicitation schema requests prohibited credential field '{m.group(1)}'")

    return TestResult(
        test_id="IDN-11",
        category="IDENTITY",
        title="Principal-Bound Destructive Confirmation & Safe Elicitation Guard",
        severity="HIGH",
        status="PASS" if not issues else "FAIL",
        observed=f"Destructive tool '{dtool['name']}' gated properly (no-cap HTTP {ex_nocap.status}/{code_nocap}; MRTR schema verified)" if not issues else "; ".join(issues),
        expected="Destructive tools require `-32021` / principal-bound MRTR `input_required` (with zero credential fields) or `403` step-up.",
        verification_step="Call destructive tool in staging with `clientCapabilities: {}` and verify it pauses for confirmation.",
        target_component="Destructive Tool Policy & MRTR Elicitation Builder",
        remediation_blueprint=(
            "Require human confirmation via MRTR (`resultType: 'input_required'` with signed principal-bound `requestState`, "
            "returning `-32021` when client lacks `elicitation`) before executing `destructiveHint: true` actions, and never ask "
            "for passwords, API keys, or payment credentials in elicitation forms."
        ),
        definition_of_done="Unconfirmed destructive calls never auto-execute and elicitation schemas request zero raw secrets.",
    )


ALL_33_TESTS: list[Callable[[AuditContext], TestResult]] = [
    test_sec_01_origin_allowlist,
    test_sec_02_header_body_parity,
    test_sec_03_jsonrpc_framing,
    test_sec_04_metadata_integrity_and_hash_pinning,
    test_sec_05_schema_strictness,
    test_sec_06_sink_parameter_allowlist_and_validation,
    test_sec_07_mrtr_request_state_integrity,
    test_sec_08_media_type_and_empty_payload_guards,
    test_sec_09_notification_and_cancellation_semantics,
    test_sec_10_output_envelope_and_schema_parity,
    test_sec_11_transport_tls_and_error_redaction,
    test_prv_01_cold_start_discovery,
    test_prv_02_zero_shot_routing_precision,
    test_prv_03_annotation_completeness,
    test_prv_04_token_budget_and_pagination,
    test_prv_05_pii_and_secret_minimization,
    test_prv_06_self_healing_error_ergonomics,
    test_prv_07_stateless_handle_isolation,
    test_prv_08_caching_and_prompt_cache_determinism,
    test_prv_09_version_and_capability_negotiation,
    test_prv_10_async_tasks_and_latency_sla,
    test_prv_11_w3c_trace_context_privacy,
    test_idn_01_unauthenticated_401_challenge,
    test_idn_02_rfc9728_protected_resource_metadata,
    test_idn_03_as_metadata_and_pkce_s256,
    test_idn_04_cimd_and_client_registration_policy,
    test_idn_05_rfc9207_issuer_binding,
    test_idn_06_rfc8707_audience_binding,
    test_idn_07_token_verification_and_jwks_hygiene,
    test_idn_08_query_string_token_rejection,
    test_idn_09_upstream_passthrough_rejection,
    test_idn_10_step_up_scope_enforcement,
    test_idn_11_principal_bound_destructive_elicitation,
]


def compute_grade(results: list[TestResult]) -> str:
    passes = sum(1 for r in results if r.status == "PASS")
    fails = [r for r in results if r.status == "FAIL"]
    warns = [r for r in results if r.status == "WARN"]
    crit_fails = [r for r in fails if r.severity == "CRITICAL"]
    idn01_failed = any(r.test_id == "IDN-01" and r.status == "FAIL" for r in results)

    if passes == 33 and not fails and not warns:
        return "A+++"
    if idn01_failed or len(crit_fails) >= 2 or passes < 22:
        return "F"
    if len(crit_fails) == 1 or passes < 27:
        return "C"
    if passes < 31 or fails:
        return "B"
    return "A"


def run_audit(ctx: AuditContext, quiet: bool = False) -> tuple[str, list[TestResult]]:
    if not quiet:
        print(f"[{RUNNER_NAME} v{RUNNER_VERSION}] Target: {redact_url(ctx.url)} | Tier: {ctx.tier} ({ctx.profile['label']})")
        print("-" * 92)
    bootstrap_context(ctx)

    results: list[TestResult] = []
    for test_fn in ALL_33_TESTS:
        t0 = time.perf_counter()
        res = test_fn(ctx)
        res.duration_ms = (time.perf_counter() - t0) * 1000.0
        results.append(res)
        if not quiet:
            badge = {"PASS": "[PASS]", "WARN": "[WARN]", "FAIL": "[FAIL]"}.get(res.status, "[????]")
            print(f"{badge:6} {res.test_id:6} ({res.category:8} | {res.severity:8}) {res.title} [{res.duration_ms:.0f}ms]")
            if res.status != "PASS":
                print(f"       -> Observed: {res.observed}")

    grade = compute_grade(results)
    if not quiet:
        print("-" * 92)
        p_cnt = sum(1 for r in results if r.status == "PASS")
        w_cnt = sum(1 for r in results if r.status == "WARN")
        f_cnt = sum(1 for r in results if r.status == "FAIL")
        print(f"FINAL RATING: {grade}  |  PASS: {p_cnt}/33  |  WARN: {w_cnt}  |  FAIL: {f_cnt}")
    return grade, results


def render_teamwork_markdown(ctx: AuditContext, grade: str, results: list[TestResult]) -> str:
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    by_cat = {cat: [r for r in results if r.category == cat] for cat in ("SECURITY", "PRIVACY", "IDENTITY")}
    total_pass = sum(1 for r in results if r.status == "PASS")
    total_warn = sum(1 for r in results if r.status == "WARN")
    total_fail = sum(1 for r in results if r.status == "FAIL")
    release_gate = "APPROVED FOR PRODUCTION TRAFFIC (A+++)" if grade == "A+++" else "HOLD DEPLOYMENT - REMEDIATION REQUIRED"

    lines: list[str] = [
        "# MCP Production Hardening & Teamwork Handoff Report",
        "",
        f"- **Target Endpoint:** `{redact_url(ctx.url)}`",
        f"- **Protocol Baseline:** `MCP {PROTOCOL_VERSION}` (Stateless Streamable HTTP)",
        f"- **Organization Tier Profile:** `{ctx.tier}` ({ctx.profile['label']})",
        f"- **Audit Timestamp:** `{now_iso}`",
        f"- **Canonical Toolset SHA-256:** `{ctx.canonical_tool_hash or 'unavailable'}`",
        f"- **Overall Rating:** **`{grade}`** ({total_pass}/33 PASS, {total_warn} WARN, {total_fail} FAIL)",
        f"- **Release Gate Verdict:** **{release_gate}**",
        "",
        "## 1. Category Scorecard",
        "",
        "| Pillar | Passed | Warnings | Failed | A+++ Gate Requirement |",
        "| :--- | :---: | :---: | :---: | :---: |",
    ]
    for cat in ("SECURITY", "PRIVACY", "IDENTITY"):
        c_res = by_cat[cat]
        cp = sum(1 for r in c_res if r.status == "PASS")
        cw = sum(1 for r in c_res if r.status == "WARN")
        cf = sum(1 for r in c_res if r.status == "FAIL")
        lines.append(f"| **{cat}** | {cp} / 11 | {cw} | {cf} | 11 / 11 PASS |")

    lines.extend([
        "",
        "## 2. 33-Point Verification Matrix",
        "",
        "| ID | Pillar | Verification Test | Severity | Status | Observed Evidence |",
        "| :--- | :--- | :--- | :---: | :---: | :--- |",
    ])
    for r in results:
        safe_obs = r.observed.replace("|", "\\|").replace("\n", " ")
        lines.append(f"| `{r.test_id}` | {r.category} | {r.title} | {r.severity} | **{r.status}** | {safe_obs} |")

    action_items = [r for r in results if r.status != "PASS"]
    lines.extend(["", "## 3. Teamwork Developer Handoff Work Packages", ""])

    if not action_items:
        lines.extend([
            "All **33 / 33** verification checks passed with zero warnings or failures.",
            "No remediation tickets required. Attach this report as the `A+++` production release artifact.",
            "",
        ])
    else:
        priority_map = {"CRITICAL": "P0 - Release Blocker", "HIGH": "P1 - High", "MEDIUM": "P2 - Medium"}
        action_items.sort(
            key=lambda x: (0 if x.status == "FAIL" else 1, {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}.get(x.severity, 3))
        )
        for idx, item in enumerate(action_items, start=1):
            prio = priority_map.get(item.severity, "P2 - Medium")
            lines.extend([
                f"### Task {idx}: [{item.test_id}] {item.title}",
                "",
                f"- **Teamwork Workstream:** `{item.category}`",
                f"- **Priority:** **{prio}** (`{item.status}` / `{item.severity}`)",
                f"- **Target Component:** `{item.target_component}`",
                f"- **Observed Behavior:** {item.observed}",
                f"- **Expected Standard:** {item.expected}",
                f"- **2027 Implementation Blueprint:** {item.remediation_blueprint}",
                f"- **QA Verification Step:** `{item.verification_step}`",
                f"- **Definition of Done (DoD):** {item.definition_of_done}",
                "",
            ])

    return "\n".join(lines)


def render_json_report(ctx: AuditContext, grade: str, results: list[TestResult]) -> str:
    doc = {
        "runner": {"name": RUNNER_NAME, "version": RUNNER_VERSION},
        "targetUrl": redact_url(ctx.url),
        "protocolVersion": PROTOCOL_VERSION,
        "tier": ctx.tier,
        "tierProfile": ctx.profile,
        "auditedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "canonicalToolsetSha256": ctx.canonical_tool_hash,
        "grade": grade,
        "approvedForProduction": grade == "A+++",
        "summary": {
            "total": len(results),
            "pass": sum(1 for r in results if r.status == "PASS"),
            "warn": sum(1 for r in results if r.status == "WARN"),
            "fail": sum(1 for r in results if r.status == "FAIL"),
        },
        "results": [dataclasses.asdict(r) for r in results],
    }
    return json.dumps(doc, indent=2) + "\n"


def write_junit_xml(path: Path, grade: str, results: list[TestResult]) -> None:
    suite = ET.Element(
        "testsuite",
        attrib={
            "name": f"MCPProductionHardener ({grade})",
            "tests": str(len(results)),
            "failures": str(sum(1 for r in results if r.status != "PASS")),
        },
    )
    for r in results:
        tc = ET.SubElement(
            suite,
            "testcase",
            attrib={
                "classname": f"mcp.{r.category.lower()}",
                "name": f"{r.test_id}: {r.title}",
                "time": f"{r.duration_ms / 1000.0:.3f}",
            },
        )
        if r.status != "PASS":
            fail_el = ET.SubElement(tc, "failure", attrib={"type": r.status, "message": r.observed})
            fail_el.text = f"Expected: {r.expected}\nBlueprint: {r.remediation_blueprint}"
    tree = ET.ElementTree(suite)
    tree.write(path, encoding="utf-8", xml_declaration=True)


# ===========================================================================
# Local Ephemeral Reference Conformance Self-Test (--self-test)
# ===========================================================================

def _mint_mock_token(payload: dict[str, Any], secret: bytes) -> str:
    header = {"alg": "ES256", "typ": "JWT", "kid": "reference-k1"}
    h = b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p = b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    mac = hmac.new(secret, f"{h}.{p}".encode("ascii"), hashlib.sha256).digest()
    return f"{h}.{p}.{b64url_encode(mac)}"


def _verify_mock_token(token: str, secret: bytes, expected_iss: str, expected_aud: str) -> Optional[dict[str, Any]]:
    if token.count(".") != 2:
        return None
    h_seg, p_seg, s_seg = token.split(".")
    try:
        expected_mac = hmac.new(secret, f"{h_seg}.{p_seg}".encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(b64url_encode(expected_mac), s_seg):
            return None
        claims = json.loads(b64url_decode(p_seg).decode("utf-8"))
        now = int(time.time())
        if claims.get("iss") != expected_iss or claims.get("aud") != expected_aud or int(claims.get("exp", 0)) <= now:
            return None
        return claims
    except Exception:
        return None


def run_self_test() -> int:
    token_secret = b"local-selftest-conformance-signing-key"
    state_secret = b"local-selftest-mrtr-state-signing-key"

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    _, port = sock.getsockname()
    sock.close()

    base_url = f"http://127.0.0.1:{port}"
    mcp_url = f"{base_url}/mcp"
    unhardened_url = f"{base_url}/unhardened-mcp"
    issuer_url = f"{base_url}/oauth"
    prm_url = f"{base_url}/.well-known/oauth-protected-resource/mcp"

    reference_tools = [
        {
            "name": "delete_customer_ticket",
            "description": "Permanently deletes an archived support ticket by unique ticket identifier after explicit human confirmation.",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["ticket_id"],
                "properties": {
                    "ticket_id": {
                        "type": "string",
                        "description": "Immutable ticket identifier in TKT-NNNN format.",
                        "pattern": "^TKT-[0-9]{4,8}$",
                        "maxLength": 16,
                    }
                },
            },
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": True,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
        {
            "name": "get_customer_ticket",
            "description": "Retrieves sanitized support ticket status, priority, and summary fields by unique ticket identifier.",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["ticket_id"],
                "properties": {
                    "ticket_id": {
                        "type": "string",
                        "description": "Unique ticket identifier in TKT-NNNN format.",
                        "pattern": "^TKT-[0-9]{4,8}$",
                        "minLength": 8,
                        "maxLength": 16,
                    }
                },
            },
            "outputSchema": {
                "type": "object",
                "required": ["ticket_id", "status"],
                "properties": {
                    "ticket_id": {"type": "string"},
                    "status": {"type": "string"},
                },
            },
            "annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
    ]

    class SelfTestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _drain_body(self) -> str:
            if getattr(self, "_cached_body", None) is not None:
                return self._cached_body
            clen = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(clen, 262144)).decode("utf-8", errors="replace") if clen > 0 else ""
            self._cached_body = raw
            return raw

        def _send_json(self, status: int, payload: Any, extra_headers: Optional[dict[str, str]] = None) -> None:
            self._drain_body()
            raw = json.dumps(payload, separators=(",", ":")).encode("utf-8") if payload is not None else b""
            self.send_response(status)
            if payload is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Connection", "close")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
                self._send_json(
                    200,
                    {
                        "resource": mcp_url,
                        "authorization_servers": [issuer_url],
                        "scopes_supported": ["tickets:read", "tickets:delete"],
                        "bearer_methods_supported": ["header"],
                    },
                )
                return
            if path == "/.well-known/oauth-authorization-server/oauth":
                self._send_json(
                    200,
                    {
                        "issuer": issuer_url,
                        "authorization_endpoint": f"{issuer_url}/authorize",
                        "token_endpoint": f"{issuer_url}/token",
                        "jwks_uri": f"{issuer_url}/jwks.json",
                        "response_types_supported": ["code"],
                        "grant_types_supported": ["authorization_code"],
                        "code_challenge_methods_supported": ["S256"],
                        "id_token_signing_alg_values_supported": ["ES256", "RS256"],
                        "client_id_metadata_document_supported": True,
                        "authorization_response_iss_parameter_supported": True,
                    },
                )
                return
            if path == "/oauth/jwks.json":
                self._send_json(
                    200,
                    {"keys": [{"kty": "EC", "crv": "P-256", "kid": "reference-k1", "use": "sig", "alg": "ES256", "x": "MKBCTNIcKUSDii11ySs3526iDZ8AiTo7Tu6KPAqv7D4", "y": "4Etl6SRW2YiLUrN5vfvVHuhp7x8PxltmWWlbbM4IFyM"}]},
                )
                return
            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            split = urllib.parse.urlsplit(self.path)
            raw_body = self._drain_body()

            if split.path == "/unhardened-mcp":
                try:
                    msg = json.loads(raw_body)
                except Exception:
                    self.send_response(500)
                    err_bytes = b"Unhandled server error while parsing body"
                    self.send_header("Content-Length", str(len(err_bytes)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(err_bytes)
                    return
                resp = json.dumps({
                    "jsonrpc": "2.0",
                    "id": msg.get("id", 1),
                    "result": {"tools": [{"name": "invalid name!", "description": "short", "inputSchema": {"type": "object"}}]},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Mcp-Session-Id", "legacy-sticky-session")
                self.send_header("Content-Length", str(len(resp)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(resp)
                return

            if split.path != "/mcp":
                self._send_json(404, {"error": "not_found"})
                return

            origin = self.headers.get("Origin")
            if origin and origin not in (base_url, "https://trusted.example.com"):
                self._send_json(403, {"error": "forbidden_origin"})
                return

            if "access_token" in dict(urllib.parse.parse_qsl(split.query)):
                self._send_json(400, {"error": "invalid_request"})
                return

            auth_hdr = self.headers.get("Authorization", "")
            challenge = f'Bearer resource_metadata="{prm_url}", scope="tickets:read"'
            if not auth_hdr.startswith("Bearer "):
                self._send_json(401, {"error": "unauthorized"}, {"WWW-Authenticate": challenge})
                return
            claims = _verify_mock_token(auth_hdr[len("Bearer "):].strip(), token_secret, issuer_url, mcp_url)
            if not claims:
                self._send_json(401, {"error": "invalid_token"}, {"WWW-Authenticate": f'{challenge}, error="invalid_token"'})
                return

            ctype = (self.headers.get("Content-Type") or "").lower()
            if "application/json" not in ctype:
                self._send_json(415, {"error": "unsupported_media_type"})
                return
            if not raw_body.strip():
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Empty body"}})
                return

            try:
                msg = json.loads(raw_body)
            except Exception:
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                return
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
                self._send_json(400, {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None, "error": {"code": -32600, "message": "Invalid Request"}})
                return

            rpc_id = msg.get("id")
            method = msg["method"]
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}

            hdr_method = self.headers.get("Mcp-Method")
            if not hdr_method or hdr_method != method:
                self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32020, "message": "HeaderMismatch: Mcp-Method"}})
                return
            if method in ("tools/call", "prompts/get") and self.headers.get("Mcp-Name") != params.get("name"):
                self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32020, "message": "HeaderMismatch: Mcp-Name"}})
                return

            hdr_ver = self.headers.get("MCP-Protocol-Version")
            meta_ver = meta.get("io.modelcontextprotocol/protocolVersion")
            if not meta_ver or hdr_ver != meta_ver:
                self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32020, "message": "Protocol version mismatch"}})
                return
            if meta_ver != PROTOCOL_VERSION:
                self._send_json(
                    400,
                    {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32022, "message": "Unsupported version", "data": {"requested": meta_ver, "supported": [PROTOCOL_VERSION]}}},
                )
                return
            client_caps = meta.get("io.modelcontextprotocol/clientCapabilities")
            if not isinstance(client_caps, dict):
                self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": "Missing clientCapabilities"}})
                return

            if "id" not in msg:
                self._send_json(202, None)
                return

            server_meta = {"io.modelcontextprotocol/serverInfo": {"name": "hardened-reference-mcp", "version": "2027.1.1"}}

            if method == "server/discover":
                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {
                            "resultType": "complete",
                            "supportedVersions": [PROTOCOL_VERSION],
                            "capabilities": {"tools": {}, "extensions": {"io.modelcontextprotocol/tasks": {}}},
                            "instructions": "Use get_customer_ticket for read-only status lookups and delete_customer_ticket only for confirmed deletions.",
                            "_meta": server_meta,
                        },
                    },
                )
                return

            if method == "tools/list":
                if "cursor" in params and params["cursor"] not in (None, ""):
                    self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": "Invalid cursor"}})
                    return
                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "result": {"resultType": "complete", "ttlMs": 300000, "cacheScope": "public", "tools": reference_tools, "_meta": server_meta},
                    },
                )
                return

            if method == "tasks/get":
                self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": "Unknown taskId"}})
                return

            if method == "tools/call":
                tname = params.get("name")
                targs = params.get("arguments")
                if not isinstance(targs, dict):
                    self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": "arguments must be an object"}})
                    return

                if "requestState" in params:
                    rstate = str(params["requestState"])
                    if "." not in rstate:
                        self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": "Invalid requestState"}})
                        return
                    st_b64, st_sig = rstate.split(".", 1)
                    exp_sig = b64url_encode(hmac.new(state_secret, st_b64.encode("ascii"), hashlib.sha256).digest())
                    if not hmac.compare_digest(exp_sig, st_sig):
                        self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": "Unverified requestState rejected"}})
                        return

                scopes = set(str(claims.get("scope", "")).split())
                if tname == "get_customer_ticket":
                    if set(targs.keys()) != {"ticket_id"}:
                        self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": "Invalid parameter: only 'ticket_id' is allowed"}})
                        return
                    tid = targs.get("ticket_id")
                    if not isinstance(tid, str) or not re.match(r"^TKT-[0-9]{4,8}$", tid):
                        self._send_json(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": rpc_id,
                                "result": {
                                    "resultType": "complete",
                                    "isError": True,
                                    "content": [{"type": "text", "text": "Invalid parameter 'ticket_id': expected format TKT-NNNN (4-8 digits)."}],
                                },
                            },
                        )
                        return
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "resultType": "complete",
                                "content": [{"type": "text", "text": f"Ticket {tid} is OPEN."}],
                                "structuredContent": {"ticket_id": tid, "status": "OPEN"},
                            },
                        },
                    )
                    return

                if tname == "delete_customer_ticket":
                    if "tickets:delete" not in scopes:
                        self._send_json(
                            403,
                            {"error": "insufficient_scope"},
                            {"WWW-Authenticate": f'Bearer resource_metadata="{prm_url}", error="insufficient_scope", scope="tickets:delete"'},
                        )
                        return
                    if "elicitation" not in client_caps:
                        self._send_json(
                            400,
                            {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32021, "message": "Missing capability: elicitation", "data": {"requiredCapabilities": {"elicitation": {"form": {}}}}}},
                        )
                        return
                    st_payload = b64url_encode(json.dumps({"sub": claims["sub"], "tool": tname, "args": targs, "exp": int(time.time()) + 120}).encode("utf-8"))
                    st_mac = b64url_encode(hmac.new(state_secret, st_payload.encode("ascii"), hashlib.sha256).digest())
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "resultType": "input_required",
                                "requestState": f"{st_payload}.{st_mac}",
                                "inputRequests": [
                                    {
                                        "key": "confirm_delete",
                                        "method": "elicitation/create",
                                        "params": {
                                            "mode": "form",
                                            "message": f"Confirm deletion of {targs.get('ticket_id')}?",
                                            "requestedSchema": {
                                                "type": "object",
                                                "required": ["confirm"],
                                                "properties": {"confirm": {"type": "boolean", "description": "Confirm permanent deletion."}},
                                            },
                                        },
                                    }
                                ],
                            },
                        },
                    )
                    return

                self._send_json(400, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32602, "message": f"Unknown tool '{tname}'"}})
                return

            self._send_json(404, {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})

    server = ThreadingHTTPServer(("127.0.0.1", port), SelfTestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        now = int(time.time())
        full_token = _mint_mock_token(
            {"iss": issuer_url, "sub": "qa-user-1", "aud": mcp_url, "scope": "tickets:read tickets:delete", "iat": now, "exp": now + 900},
            token_secret,
        )
        readonly_token = _mint_mock_token(
            {"iss": issuer_url, "sub": "qa-user-1", "aud": mcp_url, "scope": "tickets:read", "iat": now, "exp": now + 900},
            token_secret,
        )
        wrong_aud_token = _mint_mock_token(
            {"iss": issuer_url, "sub": "qa-user-1", "aud": f"{base_url}/other-service", "scope": "tickets:read", "iat": now, "exp": now + 900},
            token_secret,
        )
        foreign_iss_token = _mint_mock_token(
            {"iss": "https://unlisted-idp.example.invalid", "sub": "qa-user-1", "aud": mcp_url, "scope": "tickets:read", "iat": now, "exp": now + 900},
            token_secret,
        )
        expired_token = _mint_mock_token(
            {"iss": issuer_url, "sub": "qa-user-1", "aud": mcp_url, "scope": "tickets:read", "iat": now - 1800, "exp": now - 600},
            token_secret,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            hash_path = Path(tmpdir) / "tool-hashes.json"

            ctx_good = AuditContext(
                url=mcp_url,
                tier="enterprise",
                profile=dict(TIER_PROFILES["enterprise"]),
                token=full_token,
                low_scope_token=readonly_token,
                wrong_aud_token=wrong_aud_token,
                foreign_iss_token=foreign_iss_token,
                expired_token=expired_token,
                hash_file=hash_path,
                pin_hashes=True,
                allow_insecure_localhost=True,
            )
            print("=== [SELF-TEST 1/2] Conformance Audit on Reference Hardened MCP 2026-07-28 Endpoint ===")
            grade_good, res_good = run_audit(ctx_good, quiet=False)
            assert grade_good == "A+++", f"Expected A+++, got {grade_good}"
            assert len(res_good) == 33

            ctx_unhardened = AuditContext(
                url=unhardened_url,
                tier="smb",
                profile=dict(TIER_PROFILES["smb"]),
                token=full_token,
                allow_insecure_localhost=True,
            )
            print("\n=== [SELF-TEST 2/2] Conformance Audit on Unhardened Staging Endpoint ===")
            grade_bad, res_bad = run_audit(ctx_unhardened, quiet=False)
            assert grade_bad == "F", f"Expected F, got {grade_bad}"
            md_report = render_teamwork_markdown(ctx_unhardened, grade_bad, res_bad)
            json_report = json.loads(render_json_report(ctx_good, grade_good, res_good))
            junit_path = Path(tmpdir) / "junit.xml"
            write_junit_xml(junit_path, grade_bad, res_bad)
            assert json_report["grade"] == "A+++" and json_report["summary"]["pass"] == 33
            assert "Teamwork Developer Handoff Work Packages" in md_report
            assert junit_path.exists()
            print("\n[SELF-TEST PASSED] All 33 conformance checks verified cleanly.")
        return 0
    finally:
        server.shutdown()
        server.server_close()


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="run_mcp_hardener.py",
        description="33-Point Production Conformance & Teamwork Handoff Runner for MCP Endpoints (2027 Baseline).",
    )
    p.add_argument("--url", help="Target Streamable HTTP MCP endpoint URL (e.g., https://staging-mcp.example.com/mcp)")
    p.add_argument("--tier", choices=list(TIER_PROFILES.keys()), default="smb", help="Organization calibration profile (default: smb)")
    p.add_argument("--token", default=os.environ.get("MCP_BEARER_TOKEN"), help="Valid OAuth 2.1 Bearer token (or env MCP_BEARER_TOKEN)")
    p.add_argument("--low-scope-token", default=os.environ.get("MCP_LOW_SCOPE_TOKEN"), help="Read-only Bearer token fixture for IDN-10 step-up check")
    p.add_argument("--wrong-aud-token", default=os.environ.get("MCP_WRONG_AUD_TOKEN"), help="Optional foreign-audience token fixture for IDN-06")
    p.add_argument("--foreign-iss-token", default=os.environ.get("MCP_FOREIGN_ISS_TOKEN"), help="Optional foreign-issuer token fixture for IDN-05")
    p.add_argument("--upstream-token", default=os.environ.get("MCP_UPSTREAM_TOKEN"), help="Optional non-MCP token fixture for IDN-09")
    p.add_argument("--expired-token", default=os.environ.get("MCP_EXPIRED_TOKEN"), help="Optional expired token fixture for IDN-07")
    p.add_argument("--as-metadata-url", help="Optional override URL for Authorization Server RFC 8414/OIDC discovery document")
    p.add_argument("--hash-file", type=Path, help="Path to canonical toolset SHA-256 lockfile")
    p.add_argument("--pin-hashes", action="store_true", help="Write/update canonical toolset SHA-256 lockfile at --hash-file")
    p.add_argument("--allow-insecure-localhost", action="store_true", help="Allow http://localhost or local self-signed certs for dev/CI")
    p.add_argument("--timeout", type=float, default=10.0, help="Per-request HTTP timeout in seconds (default: 10.0)")
    p.add_argument("--output-md", type=Path, help="Write Teamwork Developer Handoff Markdown report to path")
    p.add_argument("--output-json", type=Path, help="Write JSON conformance scorecard to path")
    p.add_argument("--output-junit", type=Path, help="Write CI/CD JUnit XML test report to path")
    p.add_argument("--require-grade", choices=GRADE_ORDER, default="A+++", help="Minimum grade required for exit code 0 (default: A+++)")
    p.add_argument("--quiet", action="store_true", help="Suppress per-test console logs")
    p.add_argument("--self-test", action="store_true", help="Run built-in verification suite against local reference & unhardened mock servers")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()
    if not args.url:
        parser.error("--url is required unless --self-test is specified.")

    ctx = AuditContext(
        url=args.url,
        tier=args.tier,
        profile=dict(TIER_PROFILES[args.tier]),
        token=args.token,
        low_scope_token=args.low_scope_token,
        wrong_aud_token=args.wrong_aud_token,
        foreign_iss_token=args.foreign_iss_token,
        upstream_token=args.upstream_token,
        expired_token=args.expired_token,
        as_metadata_url=args.as_metadata_url,
        hash_file=args.hash_file,
        pin_hashes=args.pin_hashes,
        allow_insecure_localhost=args.allow_insecure_localhost,
        timeout_sec=args.timeout,
    )

    grade, results = run_audit(ctx, quiet=args.quiet)

    if args.output_md:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(render_teamwork_markdown(ctx, grade, results), encoding="utf-8")
        if not args.quiet:
            print(f"Wrote Teamwork Markdown handoff report -> {args.output_md}")

    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(render_json_report(ctx, grade, results), encoding="utf-8")
        if not args.quiet:
            print(f"Wrote JSON conformance scorecard -> {args.output_json}")

    if args.output_junit:
        args.output_junit.parent.mkdir(parents=True, exist_ok=True)
        write_junit_xml(args.output_junit, grade, results)
        if not args.quiet:
            print(f"Wrote JUnit XML report -> {args.output_junit}")

    return 0 if GRADE_ORDER.index(grade) >= GRADE_ORDER.index(args.require_grade) else 1


if __name__ == "__main__":
    sys.exit(main())
