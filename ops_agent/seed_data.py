"""Deterministic operational SQLite telemetry database and incident runbooks."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import random
import sqlite3

from ops_agent.config import DB_PATH

RUNBOOKS = [
    {
        "id": "RB-001",
        "service": "checkout-api",
        "title": "PostgreSQL Connection Pool Exhaustion After Deployment",
        "symptoms": "p95 latency > 800 ms, HTTP 5xx error rate > 5%, HikariCP / SQLAlchemy QueuePool timeout",
        "mitigation": (
            "1) Verify recent deployments on checkout-api. "
            "2) Roll back release if connection leak introduced, or increase pool_size from 10 to 40. "
            "3) Inspect idle-in-transaction queries via pg_stat_activity."
        ),
    },
    {
        "id": "RB-002",
        "service": "search-svc",
        "title": "Redis Cache Eviction & Latency Degradation",
        "symptoms": "Cache hit rate drops below 60%, p95 latency rises to 300-450 ms, elevated CPU",
        "mitigation": (
            "1) Check Redis memory fragmentation and eviction counters. "
            "2) Warm top-1000 query keys and restore TTL jitter to prevent thundering-herd expirations."
        ),
    },
    {
        "id": "RB-003",
        "service": "billing-worker",
        "title": "Dead-Letter Queue Backlog Recovery",
        "symptoms": "Queue depth > 500 messages, payment webhook retries increasing",
        "mitigation": (
            "1) Inspect DLQ error payload schema. "
            "2) Replay idempotent events in batches of 50 after upstream gateway recovers."
        ),
    },
    {
        "id": "RB-004",
        "service": "auth-gateway",
        "title": "JWT Signing Key Rotation Mismatch",
        "symptoms": "Spike in HTTP 401/403 responses across downstream APIs",
        "mitigation": (
            "1) Confirm JWKS endpoint publishes both previous and active kid keys during rotation window. "
            "2) Flush downstream JWKS caches."
        ),
    },
]


def ensure_seeded_db(db_path: Path = DB_PATH) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS service_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                service TEXT NOT NULL,
                p95_latency_ms REAL NOT NULL,
                error_rate_pct REAL NOT NULL,
                rps REAL NOT NULL,
                cpu_pct REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS deployments (
                deploy_id TEXT PRIMARY KEY,
                ts TEXT NOT NULL,
                service TEXT NOT NULL,
                version TEXT NOT NULL,
                author TEXT NOT NULL,
                summary TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS runbooks (
                id TEXT PRIMARY KEY,
                service TEXT NOT NULL,
                title TEXT NOT NULL,
                symptoms TEXT NOT NULL,
                mitigation TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS agent_traces (
                trace_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                query TEXT NOT NULL,
                mode TEXT NOT NULL,
                steps_count INTEGER NOT NULL,
                guardrail_blocks INTEGER NOT NULL,
                total_latency_ms REAL NOT NULL,
                final_answer TEXT NOT NULL,
                trace_json TEXT NOT NULL
            );
            """
        )

        existing = int(conn.execute("SELECT COUNT(*) FROM service_metrics").fetchone()[0])
        if existing == 0:
            rng = random.Random(20261229)
            base_ts = datetime(2026, 12, 29, 0, 0, 0)
            services = {
                "checkout-api": {"lat": 145.0, "err": 0.4, "rps": 320.0, "cpu": 44.0},
                "search-svc": {"lat": 92.0, "err": 0.3, "rps": 610.0, "cpu": 52.0},
                "billing-worker": {"lat": 115.0, "err": 0.2, "rps": 140.0, "cpu": 31.0},
                "auth-gateway": {"lat": 48.0, "err": 0.1, "rps": 890.0, "cpu": 38.0},
            }
            rows = []
            for h in range(24):
                ts_str = (base_ts + timedelta(hours=h)).isoformat()
                for svc, b in services.items():
                    lat = max(20.0, rng.gauss(b["lat"], b["lat"] * 0.06))
                    err = max(0.05, rng.gauss(b["err"], 0.1))
                    rps = max(50.0, rng.gauss(b["rps"], b["rps"] * 0.05))
                    cpu = min(98.0, max(10.0, rng.gauss(b["cpu"], 3.0)))

                    # Realistic production incident 1: checkout-api spike after v2.14.0 deploy at 18:00
                    if svc == "checkout-api" and h >= 18:
                        lat += 980.0 + (h - 18) * 65.0
                        err += 8.6 + (h - 18) * 0.8
                        cpu = min(97.0, cpu + 36.0)

                    # Realistic production incident 2: search-svc cache-eviction latency bump at 14:00-16:00
                    if svc == "search-svc" and 14 <= h <= 16:
                        lat += 265.0
                        cpu = min(95.0, cpu + 28.0)

                    rows.append((ts_str, svc, round(lat, 2), round(err, 2), round(rps, 1), round(cpu, 1)))

            conn.executemany(
                "INSERT INTO service_metrics (ts, service, p95_latency_ms, error_rate_pct, rps, cpu_pct) VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )

            deployments = [
                ("DEP-101", "2026-12-29T09:15:00", "auth-gateway", "v4.2.1", "ci-bot", "Rotate JWKS caching TTL"),
                ("DEP-102", "2026-12-29T13:50:00", "search-svc", "v3.8.0", "ci-bot", "Update Redis eviction policy to allkeys-lru"),
                ("DEP-103", "2026-12-29T17:55:00", "checkout-api", "v2.14.0", "ci-bot", "Refactor order DB session middleware (reduced pool_size=10)"),
                ("DEP-104", "2026-12-29T11:00:00", "billing-worker", "v1.19.3", "ci-bot", "Add idempotency key logging"),
            ]
            conn.executemany("INSERT OR REPLACE INTO deployments VALUES (?, ?, ?, ?, ?, ?)", deployments)

            conn.executemany(
                "INSERT OR REPLACE INTO runbooks VALUES (?, ?, ?, ?, ?)",
                [(r["id"], r["service"], r["title"], r["symptoms"], r["mitigation"]) for r in RUNBOOKS],
            )
            conn.commit()
    return db_path
