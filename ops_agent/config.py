"""Configuration & guardrail limits for OpsAgent MCP."""

from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("OPSAGENT_DATA_DIR", str(ROOT_DIR / "data")))
DB_PATH = Path(os.getenv("OPSAGENT_DB_PATH", str(DATA_DIR / "ops_telemetry.db")))

MAX_AGENT_STEPS = int(os.getenv("OPSAGENT_MAX_STEPS", "5"))
MAX_SQL_ROWS = int(os.getenv("OPSAGENT_MAX_SQL_ROWS", "50"))

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite").strip()
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "").strip()
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "").strip()
