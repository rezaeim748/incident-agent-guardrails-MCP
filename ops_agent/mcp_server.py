"""Model Context Protocol (MCP) JSON-RPC 2.0 server exposing typed operational tools.

Supports:
  - Programmatic JSON-RPC dispatch (`handle_jsonrpc`) for in-process FastAPI / agent use
  - Standard MCP stdio transport (`python -m ops_agent.mcp_server`) for external MCP clients
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import sqlite3
import sys
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from ops_agent.config import DB_PATH
from ops_agent.guardrails import GuardrailViolation, sanitize_readonly_sql
from ops_agent.seed_data import ensure_seeded_db

MCP_PROTOCOL_VERSION = "2024-11-05"


class QuerySQLArgs(BaseModel):
    sql: str = Field(min_length=6, description="Read-only SELECT query over service_metrics, deployments, or runbooks.")


class CheckAnomaliesArgs(BaseModel):
    service: str | None = Field(default=None, description="Optional service name filter (e.g., checkout-api).")
    z_threshold: float = Field(default=2.2, ge=1.0, le=6.0)


class SearchRunbooksArgs(BaseModel):
    query: str = Field(min_length=2, description="Keywords describing symptoms or service name.")


class SLAImpactArgs(BaseModel):
    service: str = Field(min_length=2)
    error_rate_pct: float = Field(ge=0.0, le=100.0)
    duration_hours: float = Field(gt=0.0, le=168.0)
    avg_rps: float = Field(gt=0.0)
    revenue_per_request_eur: float = Field(default=0.18, ge=0.0)


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "query_sql_metrics",
        "description": "Execute a strictly read-only SQL SELECT query against ops telemetry tables (service_metrics, deployments, runbooks).",
        "inputSchema": QuerySQLArgs.model_json_schema(),
    },
    {
        "name": "check_service_anomalies",
        "description": "Detect latency and HTTP 5xx error-rate anomalies across microservices using Z-score baselines and correlate with recent deployments.",
        "inputSchema": CheckAnomaliesArgs.model_json_schema(),
    },
    {
        "name": "search_runbooks",
        "description": "Search operational incident runbooks by symptoms, error type, or service name.",
        "inputSchema": SearchRunbooksArgs.model_json_schema(),
    },
    {
        "name": "calculate_sla_impact",
        "description": "Calculate failed request count, SLA error-budget burn, and estimated revenue impact for an incident window.",
        "inputSchema": SLAImpactArgs.model_json_schema(),
    },
]


class OpsMCPServer:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = ensure_seeded_db(db_path)

    def list_tools(self) -> list[dict[str, Any]]:
        return TOOL_DEFINITIONS

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "query_sql_metrics":
            args = QuerySQLArgs.model_validate(arguments)
            safe_sql = sanitize_readonly_sql(args.sql)
            with sqlite3.connect(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                rows = [dict(r) for r in conn.execute(safe_sql).fetchall()]
            return {"sql_executed": safe_sql, "row_count": len(rows), "rows": rows}

        if name == "check_service_anomalies":
            args = CheckAnomaliesArgs.model_validate(arguments)
            with sqlite3.connect(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                if args.service:
                    metrics = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM service_metrics WHERE service = ? ORDER BY ts ASC",
                            (args.service,),
                        ).fetchall()
                    ]
                    deploys = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM deployments WHERE service = ? ORDER BY ts DESC",
                            (args.service,),
                        ).fetchall()
                    ]
                else:
                    metrics = [dict(r) for r in conn.execute("SELECT * FROM service_metrics ORDER BY ts ASC").fetchall()]
                    deploys = [dict(r) for r in conn.execute("SELECT * FROM deployments ORDER BY ts DESC").fetchall()]

            by_svc: dict[str, list[dict[str, Any]]] = {}
            for m in metrics:
                by_svc.setdefault(m["service"], []).append(m)

            anomalies = []
            for svc, series in by_svc.items():
                # Use first 12 hours as healthy baseline
                baseline = series[:12]
                if len(baseline) < 4:
                    continue
                b_lat = [r["p95_latency_ms"] for r in baseline]
                b_err = [r["error_rate_pct"] for r in baseline]
                lat_mean = sum(b_lat) / len(b_lat)
                lat_std = max(1.0, math.sqrt(sum((x - lat_mean) ** 2 for x in b_lat) / len(b_lat)))
                err_mean = sum(b_err) / len(b_err)
                err_std = max(0.05, math.sqrt(sum((x - err_mean) ** 2 for x in b_err) / len(b_err)))

                peak_row = max(series, key=lambda r: (r["p95_latency_ms"] - lat_mean) / lat_std)
                lat_z = (peak_row["p95_latency_ms"] - lat_mean) / lat_std
                err_z = (peak_row["error_rate_pct"] - err_mean) / err_std
                if lat_z >= args.z_threshold or err_z >= args.z_threshold:
                    anomalous_hours = sum(
                        1
                        for r in series
                        if ((r["p95_latency_ms"] - lat_mean) / lat_std) >= args.z_threshold
                        or ((r["error_rate_pct"] - err_mean) / err_std) >= args.z_threshold
                    )
                    svc_deploys = [d for d in deploys if d["service"] == svc]
                    anomalies.append(
                        {
                            "service": svc,
                            "severity": "CRITICAL" if (lat_z >= 5.0 or err_z >= 5.0) else "WARNING",
                            "anomalous_hours": anomalous_hours,
                            "peak_ts": peak_row["ts"],
                            "peak_p95_latency_ms": peak_row["p95_latency_ms"],
                            "baseline_p95_latency_ms": round(lat_mean, 1),
                            "latency_z_score": round(lat_z, 2),
                            "peak_error_rate_pct": peak_row["error_rate_pct"],
                            "error_z_score": round(err_z, 2),
                            "avg_rps": round(sum(r["rps"] for r in series) / len(series), 1),
                            "recent_deployments": svc_deploys[:2],
                        }
                    )

            anomalies.sort(key=lambda a: a["latency_z_score"], reverse=True)
            return {"anomalies_found": len(anomalies), "anomalies": anomalies}

        if name == "search_runbooks":
            args = SearchRunbooksArgs.model_validate(arguments)
            tokens = [t.lower() for t in args.query.replace("-", " ").split() if len(t) >= 2]
            with sqlite3.connect(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                all_rbs = [dict(r) for r in conn.execute("SELECT * FROM runbooks").fetchall()]

            scored = []
            for rb in all_rbs:
                blob = f"{rb['service']} {rb['title']} {rb['symptoms']} {rb['mitigation']}".lower()
                score = sum(2 if tok in rb["service"].lower() else (1 if tok in blob else 0) for tok in tokens)
                if score > 0:
                    scored.append((score, rb))
            scored.sort(key=lambda x: x[0], reverse=True)
            matches = [rb for _, rb in scored[:3]]
            return {"query": args.query, "match_count": len(matches), "runbooks": matches}

        if name == "calculate_sla_impact":
            args = SLAImpactArgs.model_validate(arguments)
            total_reqs = args.avg_rps * 3600.0 * args.duration_hours
            failed_reqs = int(round(total_reqs * (args.error_rate_pct / 100.0)))
            est_eur = round(failed_reqs * args.revenue_per_request_eur, 2)
            # Monthly 99.9% SLA allows 0.1% error budget across 720h
            monthly_budget_reqs = args.avg_rps * 3600.0 * 720.0 * 0.001
            budget_burn_pct = round((failed_reqs / max(1.0, monthly_budget_reqs)) * 100.0, 1)
            return {
                "service": args.service,
                "duration_hours": args.duration_hours,
                "estimated_failed_requests": failed_reqs,
                "monthly_999_sla_budget_burn_pct": budget_burn_pct,
                "estimated_revenue_impact_eur": est_eur,
            }

        raise ValueError(f"Unknown MCP tool: '{name}'")

    def handle_jsonrpc(self, request: dict[str, Any]) -> dict[str, Any]:
        """Handle a single MCP JSON-RPC 2.0 request object."""
        req_id = request.get("id")
        method = request.get("method", "")
        params = request.get("params") or {}

        try:
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "serverInfo": {"name": "ops-agent-mcp", "version": "1.0.0"},
                        "capabilities": {"tools": {}},
                    },
                }

            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.list_tools()}}

            if method == "tools/call":
                tool_name = str(params.get("name", ""))
                tool_args = params.get("arguments") or {}
                output = self.call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(output)}],
                        "structuredContent": output,
                        "isError": False,
                    },
                }

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except GuardrailViolation as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"GUARDRAIL_BLOCKED: {exc}"}],
                    "isError": True,
                    "guardrailBlocked": True,
                },
            }
        except (ValidationError, ValueError, sqlite3.Error) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"TOOL_ERROR: {exc}"}],
                    "isError": True,
                    "guardrailBlocked": False,
                },
            }


def run_stdio_server() -> None:
    """Run MCP JSON-RPC 2.0 server over stdin/stdout (newline-delimited JSON)."""
    server = OpsMCPServer(DB_PATH)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
        else:
            resp = server.handle_jsonrpc(req)
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_server()
