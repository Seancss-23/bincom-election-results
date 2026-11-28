"""Database access.

Every query in this file is a constant string. Values are always passed
separately as parameters (%s placeholders), so nothing a user types is ever
pasted into SQL.
"""

import os

import pymysql
from flask import g, has_app_context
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
        # Only for a database on your own machine: skips the TLS handshake setup, which is
        # slow on Windows. Leave it unset for a remote database.
        ssl_disabled=os.environ.get("DB_SSL_DISABLED") == "1",
        # Strict mode: a bad value is an error, never silently clipped.
        init_command="SET SESSION sql_mode='STRICT_TRANS_TABLES'",
    )


def request_connection():
    """One connection shared by every query in a web request (None outside a request)."""
    if not has_app_context():
        return None
    if "db" not in g:
        g.db = get_connection()
    return g.db


def close_request_connection(error=None):
    """Called by Flask when the request ends."""
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def fetch_all(sql, params=()):
    """Run a read-only query and return every row as a dict."""
    shared = request_connection()
    conn = shared or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
    finally:
        if shared is None:
            conn.close()


def fetch_one(sql, params=()):
    """Run a read-only query and return the first row (or None)."""
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


# Data notes that shape the queries below (details are in the README):
# - polling_unit.uniqueid (int) matches announced_pu_results.polling_unit_uniqueid
#   (varchar). The varchar is cast to a number so the comparison is numeric and
#   there is no collation clash. polling_unit.polling_unit_id is a different
#   number and is never used for joins.
# - A ward belongs to an LGA through ward.lga_id = lga.lga_id, and a polling
#   unit belongs to a ward through polling_unit.uniquewardid = ward.uniqueid.
#   (polling_unit.ward_id is only a ward number inside its LGA.)
# - Results store party_abbreviation as CHAR(4), so LABOUR is saved as LABO.
#   The party table is matched on the first 4 characters of partyid.


def list_lgas():
    return fetch_all(
        "SELECT lga_id AS id, lga_name AS label FROM lga WHERE state_id = %s ORDER BY lga_name",
        (DELTA_STATE_ID,),
    )


def list_wards(lga_id):
    return fetch_all(
        "SELECT uniqueid AS id, ward_name AS label FROM ward WHERE lga_id = %s ORDER BY ward_name",
        (lga_id,),
    )


def list_polling_units(ward_id):
    """Polling units in a ward, with a flag for whether any result exists."""
    return fetch_all(
        """
        SELECT p.uniqueid AS id,
               COALESCE(CONCAT_WS(' - ', NULLIF(p.polling_unit_number, ''),
                                         NULLIF(p.polling_unit_name, '')),
                        CONCAT('Polling unit ', p.uniqueid)) AS label,
               EXISTS (SELECT 1 FROM announced_pu_results r
                       WHERE CAST(r.polling_unit_uniqueid AS UNSIGNED) = p.uniqueid) AS has_results
        FROM polling_unit p
        WHERE p.uniquewardid = %s
        ORDER BY p.polling_unit_number, p.uniqueid
        """,
        (ward_id,),
    )


def get_polling_unit(unique_id):
    """One polling unit with its ward and LGA names (None if it doesn't exist)."""
    return fetch_one(
        """
        SELECT p.uniqueid AS id, p.polling_unit_number AS number, p.polling_unit_name AS name,
               w.uniqueid AS ward_id, w.ward_name, l.lga_id, l.lga_name
        FROM polling_unit p
        LEFT JOIN ward w ON w.uniqueid = p.uniquewardid
        LEFT JOIN lga l ON l.lga_id = w.lga_id
        WHERE p.uniqueid = %s
        """,
        (unique_id,),
    )


class ResultError(Exception):
    """Something wrong with the submitted data; the message is safe to show to the user."""


def list_parties():
    return fetch_all("SELECT partyid, partyname FROM party ORDER BY id")


def create_polling_unit_with_results(lga_id, ward_id, number, name, entered_by, ip_address, scores):
    """Q3: add a polling unit and one result row per party, all in ONE transaction.

    scores maps partyid -> whole number. If anything fails, nothing is saved.
    Returns the new polling unit's uniqueid.
    """
    conn = get_connection()  # autocommit is off, so everything below is one transaction
    try:
        with conn.cursor() as cur:
            # Lock the ward row: two people adding to the same ward queue up here,
            # so the duplicate check below can't be beaten by a double submit.
            # Read the clock once (it is the database's NOW()) so every row of this
            # submission carries the identical timestamp.
            cur.execute("SELECT NOW() AS now")
            entered_at = cur.fetchone()["now"]

            cur.execute(
                "SELECT ward_id FROM ward WHERE uniqueid = %s AND lga_id = %s FOR UPDATE",
                (ward_id, lga_id),
            )
            ward = cur.fetchone()
            if ward is None:
                raise ResultError("That ward is not in the LGA you chose.")

            cur.execute(
                "SELECT 1 AS found FROM polling_unit WHERE uniquewardid = %s AND polling_unit_number = %s",
                (ward_id, number),
            )
            if cur.fetchone():
                raise ResultError("A polling unit with that number already exists in this ward.")

            # polling_unit_id is the unit's position inside its ward: next free number.
            cur.execute(
                "SELECT COALESCE(MAX(polling_unit_id), 0) + 1 AS next_id FROM polling_unit WHERE uniquewardid = %s",
                (ward_id,),
            )
            position = cur.fetchone()["next_id"]

            cur.execute(
                """
                INSERT INTO polling_unit
                    (polling_unit_id, ward_id, lga_id, uniquewardid, polling_unit_number,
                     polling_unit_name, entered_by_user, date_entered, user_ip_address)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (position, ward["ward_id"], lga_id, ward_id, number, name, entered_by, entered_at, ip_address),
            )
            unit_id = cur.lastrowid

            # party_abbreviation is CHAR(4), so LABOUR is stored as LABO like the existing rows.
            cur.executemany(
                """
                INSERT INTO announced_pu_results
                    (polling_unit_uniqueid, party_abbreviation, party_score,
                     entered_by_user, date_entered, user_ip_address)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                [
                    (str(unit_id), party_id[:4], score, entered_by, entered_at, ip_address)
                    for party_id, score in scores.items()
                ],
            )
        conn.commit()
        return unit_id
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_lga(lga_id):
    return fetch_one(
        "SELECT lga_id AS id, lga_name AS label FROM lga WHERE lga_id = %s AND state_id = %s",
        (lga_id, DELTA_STATE_ID),
    )


def get_lga_totals(lga_id):
    """Q2: score per party, summed over every polling unit in the LGA.

    Built only from announced_pu_results (never announced_lga_results).
    """
    return fetch_all(
        """
        SELECT COALESCE(pa.partyname, r.party_abbreviation) AS party,
               SUM(r.party_score) AS total
        FROM announced_pu_results r
        JOIN polling_unit p ON p.uniqueid = CAST(r.polling_unit_uniqueid AS UNSIGNED)
        LEFT JOIN party pa ON LEFT(pa.partyid, 4) = r.party_abbreviation
        WHERE p.lga_id = %s
        GROUP BY r.party_abbreviation, pa.id, pa.partyname
        ORDER BY pa.id
        """,
        (lga_id,),
    )


def get_lga_coverage(lga_id):
    """How many polling units the LGA has, and how many of them have results."""
    return fetch_one(
        """
        SELECT COUNT(*) AS total_units,
               COALESCE(SUM(EXISTS (SELECT 1 FROM announced_pu_results r
                                    WHERE CAST(r.polling_unit_uniqueid AS UNSIGNED) = p.uniqueid)), 0)
                   AS units_with_results
        FROM polling_unit p
        WHERE p.lga_id = %s
        """,
        (lga_id,),
    )


def get_multi_entry_units(lga_id):
    """Polling units in the LGA that have more than one result entry."""
    return fetch_all(
        """
        SELECT p.uniqueid AS id, COUNT(DISTINCT r.entered_by_user, r.date_entered) AS entries
        FROM polling_unit p
        JOIN announced_pu_results r ON CAST(r.polling_unit_uniqueid AS UNSIGNED) = p.uniqueid
        WHERE p.lga_id = %s
        GROUP BY p.uniqueid
        HAVING entries > 1
        ORDER BY p.uniqueid
        """,
        (lga_id,),
    )


def get_announced_lga_result(lga_id):
    """Comparison only: the official LGA figures. Not used for the Q2 totals.

    In announced_lga_results the column named lga_name actually holds the
    lga_id (as text), so that is what we match on.
    """
    return fetch_all(
        """
        SELECT COALESCE(pa.partyname, a.party_abbreviation) AS party, a.party_score AS score
        FROM announced_lga_results a
        LEFT JOIN party pa ON LEFT(pa.partyid, 4) = a.party_abbreviation
        WHERE a.lga_name = %s
        ORDER BY pa.id
        """,
        (str(lga_id),),
    )


def get_polling_unit_results(unique_id):
    """Every stored result row for a polling unit, in party-table order."""
    return fetch_all(
        """
        SELECT COALESCE(pa.partyname, r.party_abbreviation) AS party,
               r.party_score AS score,
               r.entered_by_user AS entered_by,
               r.date_entered AS entered_at
        FROM announced_pu_results r
        LEFT JOIN party pa ON LEFT(pa.partyid, 4) = r.party_abbreviation
        WHERE CAST(r.polling_unit_uniqueid AS UNSIGNED) = %s
        ORDER BY r.date_entered, r.entered_by_user, pa.id, r.result_id
        """,
        (unique_id,),
    )
