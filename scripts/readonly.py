"""A DSQL connection for the checks. Every statement must be a SELECT, inside BEGIN READ ONLY.

The login is the cluster's admin (the only one there is), so both guards matter. Needs the AWS
CLI signed in (`aws login`).
"""

from __future__ import annotations

import ssl
import subprocess
import sys

import pg8000.native as pg


def connect(endpoint: str, region: str = "us-east-2"):
    """A function that runs one SELECT and returns its rows."""
    token = subprocess.run(
        ["aws", "dsql", "generate-db-connect-admin-auth-token", "--hostname", endpoint, "--region", region],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    conn = pg.Connection(user="admin", password=token, host=endpoint, port=5432, database="postgres",
                         ssl_context=ssl.create_default_context(), timeout=30)

    def query(sql: str):
        if not sql.lstrip().upper().startswith("SELECT") or ";" in sql:
            sys.exit("Refusing to run anything but a single SELECT")
        conn.run("BEGIN READ ONLY")
        try:
            return conn.run(sql)
        finally:
            conn.run("ROLLBACK")

    return query
