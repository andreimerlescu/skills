# MCP Production Hardener (`mcp-production-hardener`)

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![MCP Spec](https://img.shields.io/badge/MCP_Spec-2026--07--28_(Stateless)-purple.svg)](https://modelcontextprotocol.io)
[![Verification Suite](https://img.shields.io/badge/Verifications-33_Checks_(A+++)-brightgreen.svg)](#the-33-point-verification-matrix)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B_(Zero_Deps)-yellow.svg)](#automated-cli--cicd-test-runner)

Battle-test, audit, and production-harden any Model Context Protocol (`/mcp`) Streamable HTTP endpoint across **33 deterministic verification tests** spanning **Security**, **Privacy & Autonomous Agentic Effectiveness**, and **Identity**.

Hosted at: [`andreimerlescu/skills/mcp-production-hardener`](https://github.com/andreimerlescu/skills/tree/main/mcp-production-hardener)

---

## Overview

As organizations expose `/mcp` servers to live production traffic and autonomous coding/operations agents, ad-hoc smoke testing is no longer sufficient. `mcp-production-hardener` provides both:

1. **`SKILL.md`**: An Agent Skills specification that turns any compatible AI coding agent (Claude Code, Gemini CLI, Cursor, Windsurf, Codex, etc.) into a Principal MCP Security Auditor capable of performing white-box + black-box audits and emitting **Teamwork-ready developer work packages**.
2. **`scripts/run_mcp_hardener.py`**: A zero-dependency Python 3.10+ conformance & hardening runner designed for local developer verification and CI/CD release gating (`--require-grade "A+++"`).

Built for **2027 Enterprise Agentic Security Standards** and the **Stateless Streamable HTTP MCP Specification (`2026-07-28`)**, this skill scales cleanly from **Very Small Businesses (VSB)** up to **Large Regulated Enterprises**.

---

## Repository Structure

```text
mcp-production-hardener/
├── README.md                     # Documentation, usage, and CI/CD integration guide
├── SKILL.md                      # Autonomous coding agent instructions & Teamwork handoff template
└── scripts/
    └── run_mcp_hardener.py       # Zero-dependency 33-point verification & CI/CD runner
```

---

## Quick Start

### 1. Install the Skill for Your Coding Agent

Clone the repository or copy `mcp-production-hardener` directly into your agent's skills directory:

```bash
# Clone the skills repository
git clone https://github.com/andreimerlescu/skills.git

# Install into Claude Code / standard Agent Skills directory
mkdir -p ~/.claude/skills
cp -R skills/mcp-production-hardener ~/.claude/skills/

# Or install directly into your project workspace
mkdir -p .agents/skills
cp -R skills/mcp-production-hardener .agents/skills/
```

### 2. Invoke via Coding Agent

Prompt your coding agent in natural language:

> *"Use `mcp-production-hardener` to battle-test `https://staging-api.example.com/mcp` for an `smb` tier deployment. Verify all 33 checks and generate the Teamwork developer handoff tasks for anything blocking an `A+++` rating."*

### 3. Run the Standalone Python Verification Suite

Because `run_mcp_hardener.py` relies exclusively on the Python 3.10+ standard library, you can run it anywhere without `pip install`:

```bash
# Verify the runner locally against its built-in reference (A+++) & unhardened (F) mock servers
python3 mcp-production-hardener/scripts/run_mcp_hardener.py --self-test
```

Run against a live or staging `/mcp` endpoint:

```bash
export MCP_BEARER_TOKEN="<valid-oauth21-access-token>"
export MCP_LOW_SCOPE_TOKEN="<readonly-oauth21-access-token>"

python3 mcp-production-hardener/scripts/run_mcp_hardener.py \
  --url https://staging-mcp.example.com/mcp \
  --tier smb \
  --pin-hashes \
  --hash-file .mcp-tool-hashes.json \
  --output-md artifacts/teamwork-handoff.md \
  --output-json artifacts/mcp-scorecard.json \
  --output-junit artifacts/mcp-junit.xml \
  --require-grade "A+++"
```

---

## Organizational Tier Calibration

Use `--tier` (or specify your organization size to the coding agent) to calibrate latency SLAs, token budgets, HSTS thresholds, and lockfile gates without sacrificing core security:

| Profile Flag | Organization Size | Max Catalog Footprint | Latency SLA | CIMD Required | Hash Lockfile Gate |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `vsb` | **Very Small Business** (1–20 staff) | $\le 10,000$ tokens | $\le 4000\text{ ms}$ | Optional (Managed IdP OK) | Optional |
| `smb` | **Small-to-Medium Business** (20–200 staff) | $\le 8,000$ tokens | $\le 2500\text{ ms}$ | Optional (Managed IdP OK) | Recommended |
| `mid-market` | **Mid-Market / Growth** (200–2,000 staff) | $\le 6,000$ tokens | $\le 1500\text{ ms}$ | **Required** | Recommended |
| `enterprise` | **Large Regulated Enterprise** (2,000+ staff) | $\le 5,000$ tokens | $\le 1000\text{ ms}$ | **Required** | **Mandatory** |

---

## The 33-Point Verification Matrix

To achieve an **`A+++` Certification Rating**, the target `/mcp` endpoint must pass **33 / 33** checks across three equal pillars (`0 FAIL`, `0 WARN`).

### Pillar 1: `SECURITY` (11 Production Hardness & Transport Checks)

| ID | Verification Check | Standard / Threat Mitigated |
| :--- | :--- | :--- |
| `SEC-01` | **Origin Allowlist & DNS Rebinding Defense** | Rejects untrusted `Origin` headers (`403`) and blocks wildcard CORS reflection. |
| `SEC-02` | **Header-to-Body Parity (`-32020 HeaderMismatch`)** | Prevents WAF/gateway smuggling between `Mcp-Method` / `Mcp-Name` headers and JSON-RPC body (SEP-2243). |
| `SEC-03` | **Strict JSON-RPC 2.0 Framing** | Enforces `-32700` parse errors, `-32600` envelope checks, batch rejection, and `404` / `-32601` unknown methods. |
| `SEC-04` | **Tool Poisoning Scan & Canonical SHA-256 Pinning** | Detects covert prompt-override directives, invisible bidi Unicode, ShareLock split payloads, and rug-pull schema drift. |
| `SEC-05` | **JSON Schema `2020-12` Strictness** | Enforces `additionalProperties: false`, bounded string lengths/patterns, and runtime rejection (`-32602`) of extra fields. |
| `SEC-06` | **SSRF, Path Traversal & Sink Allowlisting** | Verifies strict regex/enum allowlists and server-side rejection on URL, filesystem, shell, and query parameters. |
| `SEC-07` | **MRTR `requestState` Tamper & Replay Resistance** | Ensures Multi Round-Trip Request (`SEP-2322`) `requestState` envelopes are cryptographically authenticated (HMAC/AEAD). |
| `SEC-08` | **Media-Type (`415`), Payload & Nesting DoS Guards** | Enforces `Content-Type: application/json`, body size caps (`413`), and JSON recursion depth bounds. |
| `SEC-09` | **Notification (`202 Accepted`) & Cancellation Hygiene** | Confirms JSON-RPC notifications return `202 Accepted` and stream disconnects abort downstream workers cleanly. |
| `SEC-10` | **Output Envelope Integrity & Sanitization** | Validates `resultType: "complete"`, `outputSchema` parity on `structuredContent`, and active script sanitization. |
| `SEC-11` | **TLS 1.2+/1.3 Hardening, HSTS & Error Redaction** | Requires HTTPS, `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, and zero stack-trace leakage. |

### Pillar 2: `PRIVACY` (11 Data Governance & Autonomous Agentic Effectiveness Checks)

| ID | Verification Check | Autonomous Agent / Privacy Measurement |
| :--- | :--- | :--- |
| `PRV-01` | **Cold-Start Discovery (`server/discover`)** | Measures single-RTT autonomous orientation (`supportedVersions`, `capabilities`, `serverInfo`, concise `instructions`). |
| `PRV-02` | **Zero-Shot Tool Routing Precision** | Audits tool/parameter description completeness and pairwise Jaccard similarity ($< 0.75$) to prevent agent tool collisions. |
| `PRV-03` | **Behavioral Safety Annotation Fidelity** | Verifies explicit, non-contradictory boolean `readOnlyHint`, `destructiveHint`, `idempotentHint`, and `openWorldHint` flags. |
| `PRV-04` | **Context-Window Token Efficiency & Pagination** | Enforces tier token budgets on discovery catalogs and `-32602` validation on malformed pagination cursors. |
| `PRV-05` | **Outbound PII / Secret Redaction & Minimization** | Scans responses for leaked credentials/PII and forbids raw password/secret/SSN fields in LLM tool input schemas. |
| `PRV-06` | **Self-Healing Error Ergonomics (`isError: true`)** | Verifies domain/validation errors name the offending field and expected constraint so agents self-correct autonomously. |
| `PRV-07` | **Stateless Execution & Tenant Handle Isolation** | Confirms deprecated `Mcp-Session-Id` sticky sessions are removed (`SEP-2567`) and state handles are tenant-isolated. |
| `PRV-08` | **List Caching (`ttlMs`/`cacheScope`) & Determinism** | Validates `SEP-2549` cache metadata, deterministic tool ordering (for LLM prompt-cache hits), and `Cache-Control: private, no-store`. |
| `PRV-09` | **Per-Request Version (`-32022`) & Capability (`-32021`) Fallback** | Confirms headless agents without UI capabilities fail cleanly (`-32021`) rather than hanging on unsupported prompts. |
| `PRV-10` | **Non-Blocking Latency SLA & Async `tasks` (`SEP-2663`)** | Measures synchronous RPC p95 latency against tier SLAs and verifies `io.modelcontextprotocol/tasks` contract hygiene. |
| `PRV-11` | **Privacy-Safe W3C Trace Context (`SEP-414`)** | Confirms `_meta.traceparent` propagation works without echoing sensitive caller `baggage` PII back in responses. |

### Pillar 3: `IDENTITY` (11 OAuth 2.1 & Zero-Trust Validation Checks)

| ID | Verification Check | Specification / Security Control |
| :--- | :--- | :--- |
| `IDN-01` | **Unauthenticated `401` & `WWW-Authenticate` Challenge** | Emits RFC 6750 / RFC 9728 `Bearer resource_metadata="https://..."` challenge on unauthenticated calls. |
| `IDN-02` | **RFC 9728 Protected Resource Metadata** | Serves valid `/.well-known/oauth-protected-resource` matching canonical `/mcp` `resource` and header-only bearer support. |
| `IDN-03` | **Authorization Server Discovery & PKCE `S256`** | Verifies RFC 8414 / OIDC discovery metadata enforcing mandatory OAuth 2.1 `S256` PKCE (forbidding `plain`). |
| `IDN-04` | **Client ID Metadata Documents (CIMD) Posture** | Confirms `client_id_metadata_document_supported: true` adoption over deprecated open Dynamic Client Registration (DCR). |
| `IDN-05` | **RFC 9207 Issuer (`iss`) Mix-Up Defense** | Verifies `authorization_response_iss_parameter_supported: true` and strict `iss` allowlisting against RFC 9728 metadata. |
| `IDN-06` | **RFC 8707 Audience (`aud`) Resource Binding** | Rejects valid IdP tokens minted for sibling services (`aud != canonical_mcp_resource`) with HTTP `401`. |
| `IDN-07` | **Asymmetric JWKS Hygiene & Expiry Enforcement** | Audits asymmetric JWKS signing algorithms (`ES256`/`EdDSA`/`RS256`) and rejects invalid/expired tokens (`401`). |
| `IDN-08` | **Query-String Bearer Token Rejection** | Rejects `?access_token=...` URI credentials (`400`/`401`) so tokens never leak into proxy logs or `Referer` headers. |
| `IDN-09` | **Zero Token Passthrough & OBO Boundary** | Ensures non-MCP upstream SaaS tokens are rejected at `/mcp` (`401`) in favor of server-side RFC 8693 OBO exchange. |
| `IDN-10` | **Least-Privilege Scopes & `403` Step-Up Flow** | Verifies granular `scopes_supported` and RFC 6750 `403 insufficient_scope` step-up challenges on privileged tools. |
| `IDN-11` | **Subject-Bound Destructive Elicitation** | Requires principal-bound MRTR confirmation (`input_required` / `-32021`) with credential-free forms on `destructiveHint: true` tools. |

---

## Grading Rubric

| Rating | Requirement | Production Release Verdict |
| :---: | :--- | :--- |
| **`A+++`** | **33 / 33 `PASS`** (`0 WARN`, `0 FAIL`) + canonical SHA-256 toolset digest recorded | **APPROVED FOR PRODUCTION TRAFFIC** |
| **`A`** | 31–32 `PASS`, `0 FAIL` (minor tier warnings only; zero critical/high security or identity gaps) | Staging / Pre-Production Sign-off Only |
| **`B`** | 27–30 `PASS` (core auth & transport intact; moderate schema, privacy, or ergonomics debt) | Hold Release — Complete Sprint Remediation |
| **`C`** | 22–26 `PASS` or 1 `CRITICAL` failure | **BLOCK PRODUCTION TRAFFIC** |
| **`F`** | $< 22$ `PASS`, failed `IDN-01`, or $\ge 2$ `CRITICAL` failures | **QUARANTINE ENDPOINT IMMEDIATELY** |

---

## Teamwork Engineering Handoff Output

Every invocation produces a sanitized **Teamwork Handoff Report** (`--output-md teamwork-handoff.md`) designed to be imported or copied directly into Teamwork Projects task lists. All live bearer credentials and query secrets are automatically scrubbed (`<REDACTED>`).

Each failing check generates a self-contained engineering work package containing:
* **Teamwork Workstream & Priority** (`P0 - Release Blocker`, `P1 - High`, `P2 - Medium`)
* **Target Component / Code Location**
* **Observed Evidence vs. Expected 2027 MCP Standard**
* **Step-by-Step Implementation Blueprint**
* **QA Verification Command & Definition of Done (DoD)**

---

## Automated CLI & CI/CD Test Runner

### CLI Flags Reference

| Flag | Environment Variable | Description |
| :--- | :--- | :--- |
| `--url` | — | Target Streamable HTTP `/mcp` endpoint URL |
| `--tier` | — | Calibration tier: `vsb`, `smb` *(default)*, `mid-market`, `enterprise` |
| `--token` | `MCP_BEARER_TOKEN` | Valid OAuth 2.1 Bearer token scoped for target `/mcp` |
| `--low-scope-token` | `MCP_LOW_SCOPE_TOKEN` | Read-only Bearer token fixture for `IDN-10` `403` step-up verification |
| `--wrong-aud-token` | `MCP_WRONG_AUD_TOKEN` | Foreign-audience token fixture for `IDN-06` RFC 8707 check |
| `--foreign-iss-token` | `MCP_FOREIGN_ISS_TOKEN` | Foreign-issuer token fixture for `IDN-05` RFC 9207 check |
| `--expired-token` | `MCP_EXPIRED_TOKEN` | Expired token fixture for `IDN-07` temporal verification |
| `--upstream-token` | `MCP_UPSTREAM_TOKEN` | Non-MCP upstream token fixture for `IDN-09` passthrough check |
| `--as-metadata-url` | — | Optional explicit override for RFC 8414 / OIDC discovery URL |
| `--hash-file` | — | Path to canonical toolset SHA-256 lockfile (`.mcp-tool-hashes.json`) |
| `--pin-hashes` | — | Write/update canonical toolset SHA-256 baseline at `--hash-file` |
| `--allow-insecure-localhost` | — | Permit `http://localhost` / `127.0.0.1` during local development & CI |
| `--output-md` | — | Emit Teamwork Developer Handoff Markdown report |
| `--output-json` | — | Emit machine-readable JSON conformance scorecard |
| `--output-junit` | — | Emit JUnit XML report for GitHub Actions / GitLab CI / Jenkins |
| `--require-grade` | — | Minimum passing grade for exit code `0` (`F`, `C`, `B`, `A`, `A+++` *(default)*) |
| `--self-test` | — | Run built-in local verification suite against reference & unhardened mock servers |

### GitHub Actions Release Gate Example

```yaml
name: MCP Production Hardening Gate

on:
  pull_request:
  workflow_dispatch:

jobs:
  mcp-a-plus-plus-plus-gate:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout Repository
        uses: actions/checkout@v4

      - name: Fetch MCP Production Hardener Skill
        run: |
          git clone --depth 1 https://github.com/andreimerlescu/skills.git /tmp/skills

      - name: Set Up Python 3.12
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Execute 33-Point MCP Hardening Suite
        env:
          MCP_BEARER_TOKEN: ${{ secrets.MCP_STAGING_TOKEN }}
          MCP_LOW_SCOPE_TOKEN: ${{ secrets.MCP_STAGING_READONLY_TOKEN }}
          MCP_WRONG_AUD_TOKEN: ${{ secrets.MCP_STAGING_WRONG_AUD_TOKEN }}
        run: |
          python3 /tmp/skills/mcp-production-hardener/scripts/run_mcp_hardener.py \
            --url "${{ vars.MCP_STAGING_URL }}" \
            --tier enterprise \
            --hash-file .mcp-tool-hashes.json \
            --output-md artifacts/teamwork-handoff.md \
            --output-json artifacts/mcp-scorecard.json \
            --output-junit artifacts/mcp-junit.xml \
            --require-grade "A+++"

      - name: Upload Teamwork Handoff & Audit Artifacts
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: mcp-hardening-audit-artifacts
          path: artifacts/
```

---

## Safety & Operational Guardrails

* **Non-Destructive Conformance:** Both `SKILL.md` and `run_mcp_hardener.py` are strictly engineered for defensive verification. Schema boundary tests execute only against tools explicitly annotated with `readOnlyHint: true`, while `destructiveHint: true` tools are tested solely for unconfirmed capability/scope gating (`-32021` / `403` / `input_required`) without confirming destructive state mutations.
* **Zero Credential Leakage:** Bearer headers and sensitive URL query parameters are automatically redacted across all Markdown, JSON, and JUnit XML outputs.

---

## License

Licensed under the [Apache License, Version 2.0](https://www.apache.org/licenses/Apache-2.0).