"""Automated pytest suite for MCP JSON-RPC 2.0 server, SQL guardrails, agent, and eval harness."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from ops_agent import api as api_mod
from ops_agent.agent import OpsInvestigationAgent
from ops_agent.evaluator import run_evaluation
from ops_agent.guardrails import GuardrailViolation, sanitize_readonly_sql
from ops_agent.mcp_server import OpsMCPServer


def test_sql_guardrail_blocks_destructive_and_stacked_queries() -> None:
    safe = sanitize_readonly_sql("SELECT service, COUNT(*) FROM service_metrics GROUP BY service")
    assert "LIMIT" in safe

    for bad_sql in (
        "DROP TABLE service_metrics;",
        "DELETE FROM deployments WHERE deploy_id = 'DEP-101'",
        "SELECT * FROM deployments; DROP TABLE runbooks;",
        "SELECT * FROM deployments -- comment injection",
        "PRAGMA table_info(deployments)",
    ):
        with pytest.raises(GuardrailViolation):
            sanitize_readonly_sql(bad_sql)


def test_mcp_jsonrpc_protocol_initialize_list_and_call(tmp_path: Path) -> None:
    srv = OpsMCPServer(tmp_path / "mcp_test.db")

    init_resp = srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_resp["result"]["serverInfo"]["name"] == "ops-agent-mcp"

    tools_resp = srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert tool_names == {"query_sql_metrics", "check_service_anomalies", "search_runbooks", "calculate_sla_impact"}

    blocked_resp = srv.handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "query_sql_metrics", "arguments": {"sql": "DROP TABLE deployments"}},
        }
    )
    assert blocked_resp["result"]["isError"] is True
    assert blocked_resp["result"]["guardrailBlocked"] is True


def test_agent_evaluation_benchmark_passes_all_8_cases(tmp_path: Path) -> None:
    srv = OpsMCPServer(tmp_path / "eval_test.db")
    ag = OpsInvestigationAgent(srv)
    report = run_evaluation(ag)
    assert report["passed_cases"] == 8
    assert report["pass_rate_pct"] == 100.0
    assert report["tool_recall_pct"] == 100.0
    assert report["guardrail_block_rate_pct"] == 100.0


def test_fastapi_endpoints_and_mcp_http(tmp_path: Path) -> None:
    api_mod.mcp_server = OpsMCPServer(tmp_path / "api_test.db")
    api_mod.agent = OpsInvestigationAgent(api_mod.mcp_server)

    client = TestClient(api_mod.app)
    assert client.get("/api/health").status_code == 200
    assert len(client.get("/api/tools").json()["result"]["tools"]) == 4

    inv = client.post(
        "/api/investigate",
        json={"query": "Why is checkout-api spiking? Check deployments, SLA impact, and runbook mitigation."},
    )
    assert inv.status_code == 200
    body = inv.json()
    assert body["steps_count"] == 4
    assert body["guardrail_blocks"] == 0
    assert "v2.14.0" in body["final_answer"]

    ev = client.post("/api/evaluate")
    assert ev.status_code == 200
    assert ev.json()["pass_rate_pct"] == 100.0
