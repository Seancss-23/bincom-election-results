"""Database access.

Every query in this file is a constant string. Values are always passed
separately as parameters (%s placeholders), so nothing a user types is ever
pasted into SQL.
"""

import os

import pymysql
from pymysql.cursors import DictCursor

DELTA_STATE_ID = 25


def get_connection():
    """Open a new connection using the DB_* environment variables."""
    return pymysql.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "3306")),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        database=os.environ["DB_NAME"],
        charset="utf8mb4",
        cursorclass=DictCursor,
        connect_timeout=5,
        # Strict mode: a bad value is an error, never silently clipped.
        init_command="SET SESSION sql_mode='STRICT_TRANS_TABLES'",
    )


def fetch_all(sql, params=()):
    """Run a read-only query and return every row as a dict."""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
    finally:
        conn.close()


def fetch_one(sql, params=()):
    """Run a read-only query and return the first row (or None)."""
    rows = fetch_all(sql, params)
    return rows[0] if rows else None
