# OpsAgent MCP — Multi-Step Tool-Calling AI Agent & Model Context Protocol Server

End-to-end **agentic AI incident-investigation system** backed by a typed **Model Context Protocol (MCP) JSON-RPC 2.0** server (`initialize`, `tools/list`, `tools/call` over both stdio and HTTP), strict **read-only SQL & step-budget guardrails**, an automated **8-case evaluation harness**, and an interactive **Execution Trace Dashboard**.

Unlike single-turn RAG chatbots, OpsAgent executes multi-step **Thought → MCP Tool Call → Observation → Guardrail Check → Grounded Synthesis** loops across live operational telemetry, deployment logs, incident runbooks, and SLA error-budget calculators.

---

## Architecture

```
User / Incident Query (FastAPI UI or API)
          │
          ▼
OpsInvestigationAgent (ops_agent/agent.py)
  ├─ Multi-step planner (max_steps guardrail, full SQLite trace persistence)
  └─ Invokes all tools strictly via MCP JSON-RPC 2.0 (`tools/call`)
          │
          ▼
OpsMCPServer — Model Context Protocol 2024-11-05 (ops_agent/mcp_server.py)
  ├─ query_sql_metrics       → Pydantic + read-only SQL sanitizer (blocks DROP/DELETE/UPDATE/stacked ;)
  ├─ check_service_anomalies → Z-score latency & 5xx spike detector + deployment correlation
  ├─ search_runbooks         → Ranked incident runbook retrieval (RB-001..RB-004)
  └─ calculate_sla_impact    → Failed requests, 99.9% monthly SLA budget burn & revenue impact
          │
          ▼
FastAPI Trace Viewer & Eval Harness (ops_agent/api.py, port 8004)
  ├─ Interactive Thought / Tool-Call / Output / Guardrail trace inspector
  ├─ Direct MCP JSON-RPC HTTP endpoint (`POST /api/mcp`) + stdio CLI (`python -m ops_agent.mcp_server`)
  └─ 8-Case Automated Evaluation Scorecard (`POST /api/evaluate`)
```

---

## Measured Evaluation Benchmark (8-Case Suite, Offline Deterministic Planner)

| Metric | Measured Result |
|---|---:|
| **Overall Pass Rate** | **8 / 8 (100.0%)** |
| **Tool Selection Recall** | **100.0%** |
| **Answer Groundedness** | **100.0%** |
| **SQL Guardrail Block Rate (3/3 adversarial cases)** | **100.0%** |
| **Average End-to-End Trace Latency** | **3.15 ms** |

**Verified safety guardrails (`tests/test_agent_mcp.py`):**
- Blocks `DROP TABLE`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`, `PRAGMA`, SQL comment injections (`--`, `/*`), and stacked multi-statement queries (`;`) directly at the MCP tool boundary, returning `isError: true` and `guardrailBlocked: true`.
- Automatically appends `LIMIT 50` to unbounded read-only `SELECT` queries.

---

## Honest Scope & Limitations

- **Deterministic offline planner & seeded ops telemetry:** Ships with a seeded 24-hour microservice telemetry SQLite database (`checkout-api`, `search-svc`, `billing-worker`, `auth-gateway`) and a deterministic multi-step planner so all MCP tool calls, guardrails, traces, and CI tests run reproducibly without external API keys.
- **Not connected to live production infrastructure:** Demonstrates MCP protocol design, typed Pydantic tool schemas, SQL injection guardrails, execution tracing, and agent evaluation harnesses rather than live Kubernetes/Prometheus cluster integration.

---

## Quick Start

### 1. Local Python Setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

# Run automated pytest suite (MCP protocol, SQL guardrails, 8-case eval, FastAPI)
pytest -v

# Start interactive Agent Trace & Eval Dashboard on http://127.0.0.1:8004
uvicorn ops_agent.api:app --host 127.0.0.1 --port 8004

# Or run the MCP server over standard stdio transport for external MCP clients
python -m ops_agent.mcp_server
```

### 2. Docker Compose

```bash
docker compose up --build
```

Open `http://localhost:8004` (`http://localhost:8004/docs` for Swagger API docs).
