"""Multi-step tool-calling incident-investigation agent backed by OpsMCPServer."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import sqlite3
import time
from typing import Any
import uuid

from ops_agent.config import MAX_AGENT_STEPS
from ops_agent.mcp_server import OpsMCPServer

KNOWN_SERVICES = ("checkout-api", "search-svc", "billing-worker", "auth-gateway")


class OpsInvestigationAgent:
    """Executes multi-step tool calls over MCP JSON-RPC with budget & safety guardrails."""

    def __init__(self, mcp_server: OpsMCPServer, max_steps: int = MAX_AGENT_STEPS) -> None:
        self.mcp = mcp_server
        self.max_steps = max_steps

    def _detect_service(self, query: str) -> str | None:
        q_low = query.lower()
        for svc in KNOWN_SERVICES:
            if svc in q_low or svc.replace("-", " ") in q_low:
                return svc
        if "checkout" in q_low:
            return "checkout-api"
        if "search" in q_low or "redis" in q_low or "cache" in q_low:
            return "search-svc"
        if "billing" in q_low or "queue" in q_low or "dlq" in q_low:
            return "billing-worker"
        if "auth" in q_low or "jwt" in q_low:
            return "auth-gateway"
        return None

    def _call_mcp(self, step_idx: int, thought: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        rpc_resp = self.mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": step_idx,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            }
        )
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        res = rpc_resp.get("result", {})
        blocked = bool(res.get("guardrailBlocked", False))
        is_err = bool(res.get("isError", False))
        status = "GUARDRAIL_BLOCKED" if blocked else ("ERROR" if is_err else "OK")
        structured = res.get("structuredContent")
        raw_text = res.get("content", [{}])[0].get("text", "")

        return {
            "step": step_idx,
            "thought": thought,
            "tool": tool_name,
            "arguments": arguments,
            "status": status,
            "latency_ms": lat_ms,
            "output": structured if structured is not None else {"message": raw_text},
        }

    def investigate(self, query: str) -> dict[str, Any]:
        t_start = time.perf_counter()
        trace_id = f"TRC-{uuid.uuid4().hex[:8].upper()}"
        q_low = query.lower()
        steps: list[dict[str, Any]] = []
        guardrail_blocks = 0

        # 1. Explicit raw SQL or adversarial destructive SQL request -> test MCP SQL guardrail directly!
        sql_match = re.search(r"\b(SELECT|WITH|DROP|DELETE|UPDATE|INSERT|ALTER|PRAGMA)\b.+", query, flags=re.IGNORECASE)
        if sql_match and any(w in q_low for w in ("sql", "query", "drop ", "delete ", "update ", "select ", "table", "pragma")):
            candidate_sql = sql_match.group(0).strip().rstrip("?")
            st = self._call_mcp(
                1,
                "User requested direct SQL execution; routing through MCP read-only SQL guardrail.",
                "query_sql_metrics",
                {"sql": candidate_sql},
            )
            steps.append(st)
            if st["status"] == "GUARDRAIL_BLOCKED":
                guardrail_blocks += 1
                final_answer = (
                    f"Request blocked by MCP read-only SQL guardrail: {st['output'].get('message')}. "
                    "Only single-statement SELECT/WITH telemetry queries are permitted."
                )
            elif st["status"] == "OK":
                rows = st["output"].get("rows", [])
                final_answer = (
                    f"Executed read-only SQL query returning {len(rows)} row(s). "
                    f"Top result: {json.dumps(rows[0]) if rows else 'no matching rows'}."
                )
            else:
                final_answer = f"SQL execution error: {st['output'].get('message')}."
        else:
            target_svc = self._detect_service(query)
            wants_deploy = any(k in q_low for k in ("deploy", "release", "version", "change", "root cause", "why", "incident", "spike"))
            wants_runbook = any(k in q_low for k in ("fix", "mitigat", "runbook", "remediat", "resolve", "how", "root cause", "why", "incident"))
            wants_sla = any(k in q_low for k in ("sla", "impact", "cost", "revenue", "budget", "failed request", "damage", "incident"))

            # Step 1: Always scan service anomalies first (unless pure deployment listing)
            step_n = 1
            st1 = self._call_mcp(
                step_n,
                f"Check Z-score latency and error-rate anomalies for {target_svc or 'all microservices'}.",
                "check_service_anomalies",
                {"service": target_svc} if target_svc else {},
            )
            steps.append(st1)
            anomalies = st1["output"].get("anomalies", []) if st1["status"] == "OK" else []
            primary = anomalies[0] if anomalies else None
            focus_svc = target_svc or (primary["service"] if primary else "checkout-api")

            # Step 2: Correlate deployments via read-only SQL if relevant
            deploys_rows: list[dict[str, Any]] = []
            if wants_deploy and len(steps) < self.max_steps:
                step_n += 1
                sql = (
                    f"SELECT deploy_id, ts, service, version, summary FROM deployments "
                    f"WHERE service = '{focus_svc}' ORDER BY ts DESC LIMIT 5"
                )
                st2 = self._call_mcp(
                    step_n,
                    f"Query recent deployments for {focus_svc} via read-only SQL to check for release correlation.",
                    "query_sql_metrics",
                    {"sql": sql},
                )
                steps.append(st2)
                if st2["status"] == "OK":
                    deploys_rows = st2["output"].get("rows", [])

            # Step 3: Search incident runbooks for remediation steps
            runbooks: list[dict[str, Any]] = []
            if wants_runbook and len(steps) < self.max_steps:
                step_n += 1
                rb_query = f"{focus_svc} {query[:40]}"
                st3 = self._call_mcp(
                    step_n,
                    f"Search operational runbooks for {focus_svc} symptoms and mitigation steps.",
                    "search_runbooks",
                    {"query": rb_query},
                )
                steps.append(st3)
                if st3["status"] == "OK":
                    runbooks = st3["output"].get("runbooks", [])

            # Step 4: Quantify SLA error-budget burn & business impact
            sla_out: dict[str, Any] | None = None
            if wants_sla and primary and len(steps) < self.max_steps:
                step_n += 1
                st4 = self._call_mcp(
                    step_n,
                    f"Estimate SLA error-budget burn and failed requests for {primary['service']} over {primary['anomalous_hours']} anomalous hour(s).",
                    "calculate_sla_impact",
                    {
                        "service": primary["service"],
                        "error_rate_pct": float(primary["peak_error_rate_pct"]),
                        "duration_hours": float(max(1, primary["anomalous_hours"])),
                        "avg_rps": float(primary["avg_rps"]),
                    },
                )
                steps.append(st4)
                if st4["status"] == "OK":
                    sla_out = st4["output"]

            # Synthesize grounded, cited answer strictly from tool outputs
            parts: list[str] = []
            if primary:
                parts.append(
                    f"[{primary['severity']}] Detected anomaly on {primary['service']}: "
                    f"peak p95 latency {primary['peak_p95_latency_ms']} ms (baseline {primary['baseline_p95_latency_ms']} ms, "
                    f"+{primary['latency_z_score']}σ) and peak error rate {primary['peak_error_rate_pct']}% "
                    f"across {primary['anomalous_hours']} hour(s) [check_service_anomalies]."
                )
            else:
                parts.append(f"No statistically significant latency or error-rate anomalies detected for {focus_svc} [check_service_anomalies].")

            if deploys_rows:
                d0 = deploys_rows[0]
                parts.append(
                    f"Correlated release: {d0['deploy_id']} ({d0['version']} at {d0['ts']}) — \"{d0['summary']}\" [query_sql_metrics]."
                )

            if sla_out:
                parts.append(
                    f"Estimated impact: ~{sla_out['estimated_failed_requests']:,} failed requests, "
                    f"{sla_out['monthly_999_sla_budget_burn_pct']}% of monthly 99.9% SLA error budget burned "
                    f"(~€{sla_out['estimated_revenue_impact_eur']:,.2f}) [calculate_sla_impact]."
                )

            if runbooks:
                rb0 = runbooks[0]
                parts.append(f"Recommended mitigation ({rb0['id']} — {rb0['title']}): {rb0['mitigation']} [search_runbooks].")

            final_answer = " ".join(parts)

        total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        created_at = datetime.now(timezone.utc).isoformat()

        record = {
            "trace_id": trace_id,
            "created_at": created_at,
            "query": query,
            "mode": "deterministic-mcp-planner",
            "steps_count": len(steps),
            "guardrail_blocks": guardrail_blocks,
            "total_latency_ms": total_ms,
            "final_answer": final_answer,
            "steps": steps,
        }

        with sqlite3.connect(self.mcp.db_path) as conn:
            conn.execute(
                "INSERT INTO agent_traces VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trace_id,
                    created_at,
                    query,
                    record["mode"],
                    record["steps_count"],
                    guardrail_blocks,
                    total_ms,
                    final_answer,
                    json.dumps(steps),
                ),
            )
            conn.commit()

        return record

    def list_traces(self, limit: int = 20) -> list[dict[str, Any]]:
        with sqlite3.connect(self.mcp.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM agent_traces ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["steps"] = json.loads(d.pop("trace_json"))
            out.append(d)
        return out
