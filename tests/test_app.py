"""Tests for the three pages. They run against a LOCAL copy of the bincom_test database.

The Add New Result tests write rows and then delete them again.
"""

import os
import re

import pymysql
import pytest
from dotenv import load_dotenv

load_dotenv()
if os.environ.get("DB_HOST") not in ("127.0.0.1", "localhost"):
    pytest.exit("These tests write to the database: point DB_HOST at a local copy.", returncode=2)

import db  # noqa: E402  (needs the environment loaded first)
from app import create_app  # noqa: E402

ROW = re.compile(r'<td>([A-Z]+)(?:<span class="badge">Leading</span>)?</td>\s*<td class="num">([\d,]+)</td>')


@pytest.fixture()
def client():
    app = create_app()
    app.config.update(TESTING=True)
    return app.test_client()


@pytest.fixture()
def clean_db():
    """Remove any polling unit (and its results) that a test added."""
    newest = db.fetch_one("SELECT MAX(uniqueid) AS id FROM polling_unit")["id"]
    yield
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM announced_pu_results WHERE CAST(polling_unit_uniqueid AS UNSIGNED) > %s",
                (newest,),
            )
            cur.execute("DELETE FROM polling_unit WHERE uniqueid > %s", (newest,))
        conn.commit()
    finally:
        conn.close()


def scores_on_page(html):
    """Party -> score for the first results table on the page."""
    table = html.split("</table>")[0]
    return {party: int(score.replace(",", "")) for party, score in ROW.findall(table)}


def row_counts():
    units = db.fetch_one("SELECT COUNT(*) AS n FROM polling_unit")["n"]
    results = db.fetch_one("SELECT COUNT(*) AS n FROM announced_pu_results")["n"]
    return units, results


# Q1: result for one polling unit

def test_polling_unit_8_shows_the_known_scores(client):
    page = client.get("/polling-unit?pu=8")
    assert page.status_code == 200
    assert scores_on_page(page.get_data(as_text=True)) == {
        "PDP": 802, "DPP": 719, "ACN": 416, "PPA": 939, "CDC": 394, "JP": 99,
    }


def test_leading_party_is_highlighted_and_total_shown(client):
    html = client.get("/polling-unit?pu=8").get_data(as_text=True)
    assert re.search(r'<tr class="leading">\s*<td>PPA', html)
    assert "3,369" in html  # 802 + 719 + 416 + 939 + 394 + 99


def test_polling_unit_without_results_says_so(client):
    page = client.get("/polling-unit?pu=14")
    assert page.status_code == 200
    assert "No results have been recorded" in page.get_data(as_text=True)


def test_polling_unit_with_two_entries_shows_both(client):
    html = client.get("/polling-unit?pu=10").get_data(as_text=True)
    assert "2 separate result entries" in html
    assert html.count('class="results"') == 2


@pytest.mark.parametrize("value", ["999999", "abc", "-1", "1e3"])
def test_unknown_polling_unit_gets_a_friendly_404(client, value):
    page = client.get("/polling-unit?pu=" + value)
    assert page.status_code == 404
    assert "couldn&#39;t find that polling unit" in page.get_data(as_text=True)


def test_chained_select_endpoints(client):
    wards = client.get("/api/wards?lga_id=22").get_json()
    assert "Effurun I" in [ward["label"] for ward in wards]

    units = {unit["id"]: unit for unit in client.get("/api/polling-units?ward=224").get_json()}
    assert units[15]["has_results"] is True
    assert any(not unit["has_results"] and "(no results yet)" in unit["label"] for unit in units.values())


@pytest.mark.parametrize("url", ["/api/wards?lga_id=abc", "/api/wards", "/api/polling-units?ward=-3"])
def test_chained_select_endpoints_reject_bad_input(client, url):
    assert client.get(url).status_code == 400


# Q2: summed totals for an LGA

def manual_sum_for_lga(lga_id):
    """Add up the stored rows with plain queries, one polling unit at a time."""
    totals = {}
    for unit in db.fetch_all("SELECT uniqueid FROM polling_unit WHERE lga_id = %s", (lga_id,)):
        rows = db.fetch_all(
            "SELECT party_abbreviation, party_score FROM announced_pu_results WHERE polling_unit_uniqueid = %s",
            (str(unit["uniqueid"]),),
        )
        for row in rows:
            totals[row["party_abbreviation"]] = totals.get(row["party_abbreviation"], 0) + row["party_score"]
    return totals


@pytest.mark.parametrize("lga_id", [22, 19, 6])  # Uvwie, Ughelli North (has a doubled unit), Ethiope West
def test_lga_total_matches_a_manual_sum(client, lga_id):
    html = client.get(f"/lga-total?lga={lga_id}").get_data(as_text=True)
    on_page = {party[:4]: score for party, score in scores_on_page(html).items()}
    assert on_page == manual_sum_for_lga(lga_id)


def test_lga_total_says_how_many_units_it_is_based_on(client):
    html = client.get("/lga-total?lga=22").get_data(as_text=True)
    assert "<strong>5 of 10</strong>" in html


def test_lga_total_does_not_use_the_announced_lga_table(client, monkeypatch):
    sent = []
    real_fetch_all = db.fetch_all

    def record(sql, params=()):
        sent.append(sql)
        return real_fetch_all(sql, params)

    monkeypatch.setattr(db, "fetch_all", record)
    db.get_lga_totals(22)
    assert len(sent) == 1 and "announced_pu_results" in sent[0]
    assert "announced_lga_results" not in sent[0]

    html = client.get("/lga-total?lga=22").get_data(as_text=True)
    assert "For comparison only" in html  # the announced figures are only a labelled extra


def test_lga_with_no_results_says_so(client):
    html = client.get("/lga-total?lga=1").get_data(as_text=True)  # Aniocha North
    assert "nothing to add up" in html


def test_unknown_lga_gets_a_friendly_404(client):
    assert client.get("/lga-total?lga=9999").status_code == 404


# Q3: store results for a new polling unit

def new_form_token(client):
    html = client.get("/new-result").get_data(as_text=True)
    return re.search(r'name="token" value="([0-9a-f]+)"', html).group(1)


def valid_form(token, **changes):
    form = {
        "token": token, "lga": "22", "ward": "224", "name": "Test Primary School",
        "number": "TEST-001", "entered_by": "Test User",
    }
    for index, party in enumerate(db.list_parties()):
        form["score_" + party["partyid"]] = str(index * 10 + 5)
    form.update(changes)
    return form


def test_new_result_is_saved_and_appears_in_q1(client, clean_db):
    before = row_counts()
    token = new_form_token(client)
    parties = db.list_parties()

    response = client.post("/new-result", data=valid_form(token))
    assert response.status_code == 302
    new_id = int(response.headers["Location"].rsplit("/", 1)[1])
    assert row_counts() == (before[0] + 1, before[1] + len(parties))

    success = client.get(response.headers["Location"]).get_data(as_text=True)
    assert f"/polling-unit?pu={new_id}" in success  # links straight to the Q1 result

    shown = scores_on_page(client.get(f"/polling-unit?pu={new_id}").get_data(as_text=True))
    assert {party[:4]: score for party, score in shown.items()} == {
        party["partyid"][:4]: index * 10 + 5 for index, party in enumerate(parties)
    }

    saved = db.fetch_all(
        "SELECT entered_by_user, user_ip_address, date_entered FROM announced_pu_results "
        "WHERE CAST(polling_unit_uniqueid AS UNSIGNED) = %s",
        (new_id,),
    )
    assert len(saved) == len(parties)
    assert len({row["date_entered"] for row in saved}) == 1  # one submission, one timestamp
    assert all(row["entered_by_user"] == "Test User" and row["user_ip_address"] and row["date_entered"] for row in saved)


@pytest.mark.parametrize("bad_score", ["-5", "1.5", "abc", "", "2147483648"])
def test_bad_score_is_rejected_and_nothing_is_saved(client, clean_db, bad_score):
    before = row_counts()
    token = new_form_token(client)
    response = client.post("/new-result", data=valid_form(token, score_PDP=bad_score))
    assert response.status_code == 400
    assert "Enter a whole number" in response.get_data(as_text=True)
    assert row_counts() == before


def test_missing_party_score_is_rejected(client, clean_db):
    before = row_counts()
    form = valid_form(new_form_token(client))
    del form["score_CPP"]
    assert client.post("/new-result", data=form).status_code == 400
    assert row_counts() == before


def test_emoji_in_a_name_is_a_friendly_error_not_a_crash(client, clean_db):
    before = row_counts()
    response = client.post("/new-result", data=valid_form(new_form_token(client), name="School \U0001F600"))
    assert response.status_code == 400
    assert row_counts() == before


def test_failure_part_way_through_rolls_everything_back(clean_db):
    before = row_counts()
    scores = {party["partyid"]: 1 for party in db.list_parties()}
    scores["CPP"] = 10**12  # too big for the INT column, so the last insert fails
    with pytest.raises(pymysql.err.DataError):
        db.create_polling_unit_with_results(22, 224, "TEST-ROLLBACK", "Rollback School", "Test User", "127.0.0.1", scores)
    assert row_counts() == before


def test_submitting_twice_saves_only_once(client, clean_db):
    before = row_counts()
    token = new_form_token(client)
    first = client.post("/new-result", data=valid_form(token))
    second = client.post("/new-result", data=valid_form(token))
    assert first.status_code == second.status_code == 302
    assert first.headers["Location"] == second.headers["Location"]
    assert row_counts() == (before[0] + 1, before[1] + len(db.list_parties()))


def test_same_number_twice_in_one_ward_is_rejected(client, clean_db):
    client.post("/new-result", data=valid_form(new_form_token(client)))
    before = row_counts()
    response = client.post("/new-result", data=valid_form(new_form_token(client)))
    assert response.status_code == 409
    assert "already exists" in response.get_data(as_text=True)
    assert row_counts() == before


def test_ward_must_belong_to_the_chosen_lga(client, clean_db):
    before = row_counts()
    response = client.post("/new-result", data=valid_form(new_form_token(client), ward="1"))
    assert response.status_code == 409
    assert row_counts() == before


def test_form_without_a_valid_token_is_refused(client, clean_db):
    before = row_counts()
    response = client.post("/new-result", data=valid_form("not-a-real-token"))
    assert response.status_code == 400
    assert "expired" in response.get_data(as_text=True)
    assert row_counts() == before


# When the database is down

def test_database_down_shows_a_friendly_message(client, monkeypatch):
    def refuse(*args, **kwargs):
        raise pymysql.err.OperationalError(2003, "Can't connect to MySQL server")

    monkeypatch.setattr(db, "get_connection", refuse)
    page = client.get("/polling-unit")
    assert page.status_code == 503
    assert "can&#39;t reach the database" in page.get_data(as_text=True)
    assert client.get("/api/wards?lga_id=22").status_code == 503
