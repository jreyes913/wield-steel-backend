"""The few things test_real_dsql.py needs from a real Aurora DSQL connection."""

import ssl
import subprocess
import time

import pg8000.native as pg

from src.config import SERIALIZATION_FAILURE  # DSQL also uses it while a schema change settles
from src.db import pg_code


def connect(endpoint: str, region: str) -> pg.Connection:
    token = subprocess.run(
        ["aws", "dsql", "generate-db-connect-admin-auth-token", "--hostname", endpoint, "--region", region],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return pg.Connection(user="admin", password=token, host=endpoint, port=5432, database="postgres",
                         ssl_context=ssl.create_default_context(), timeout=30)


def ddl(conn, sql: str) -> None:
    """One schema statement (its own transaction), retried while DSQL catches up."""
    for attempt in range(1, 8):
        try:
            conn.run(sql)
            return
        except pg.DatabaseError as err:
            if pg_code(err) != SERIALIZATION_FAILURE or attempt == 7:
                raise
            time.sleep(attempt)


def tables(conn, schema: str) -> list[str]:
    rows = conn.run(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = :schema ORDER BY table_name",
        schema=schema,
    )
    return [r[0] for r in rows]
