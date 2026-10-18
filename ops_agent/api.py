"""FastAPI service & MCP JSON-RPC HTTP endpoint for OpsAgent MCP."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ops_agent.agent import OpsInvestigationAgent
from ops_agent.config import DB_PATH
from ops_agent.evaluator import run_evaluation
from ops_agent.mcp_server import OpsMCPServer

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="OpsAgent MCP — Multi-Step Tool-Calling AI Agent & Guardrails",
    version="1.0.0",
    description="Model Context Protocol (MCP) JSON-RPC 2.0 server, SQL read-only guardrails, multi-step incident-investigation agent, and automated evaluation suite.",
)

mcp_server = OpsMCPServer(DB_PATH)
agent = OpsInvestigationAgent(mcp_server)


class InvestigateRequest(BaseModel):
    query: str = Field(min_length=3, max_length=500)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "mcp_tools": len(mcp_server.list_tools()),
        "traces_logged": len(agent.list_traces(limit=100)),
    }


@app.get("/api/tools")
def list_tools() -> dict[str, Any]:
    return mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})


@app.post("/api/mcp")
def mcp_jsonrpc(payload: dict[str, Any]) -> dict[str, Any]:
    """Direct MCP JSON-RPC 2.0 HTTP endpoint (`initialize`, `tools/list`, `tools/call`)."""
    return mcp_server.handle_jsonrpc(payload)


@app.post("/api/investigate")
def investigate(req: InvestigateRequest) -> dict[str, Any]:
    return agent.investigate(req.query)


@app.post("/api/evaluate")
def evaluate() -> dict[str, Any]:
    return run_evaluation(agent)


@app.get("/api/traces")
def traces(limit: int = 15) -> list[dict[str, Any]]:
    return agent.list_traces(limit=limit)
