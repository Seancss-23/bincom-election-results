# Delta State Election Results

My solution to the Bincom Dev Center "Preliminary Online Interview Test" (Python Developer Intern).
It reads the `bincom_test` MySQL database and has three pages:

| Page | What it does |
|---|---|
| **Polling Unit Result** (Q1) | Pick LGA → ward → polling unit (chained selects) and see that unit's score per party, with the total and the leading party highlighted. |
| **LGA Total** (Q2) | Pick an LGA and see each party's score summed over all its polling units, using `SUM ... GROUP BY` on `announced_pu_results`. It does **not** use `announced_lga_results` for the totals. |
| **Add New Result** (Q3) | Create a polling unit (LGA → ward, name, number) and enter a score for every party. Saved in one transaction. |

- Live app: https://bincom-election-results-ztjq.onrender.com (free hosting: after a quiet spell the first visit can take about a minute to wake up)
- Code: https://github.com/Seancss-23/bincom-election-results

**Why Flask and not Django:** the app is three pages and a few queries, so Flask is small, readable and the right fit.

## Run it locally

You need Python 3.10+ and a local MySQL or MariaDB.

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# create the database and load the dump from the test
mysql -u root -p -e "CREATE DATABASE bincom_test"
mysql -u root -p bincom_test < bincom_test.sql

copy .env.example .env            # then fill in your DB details and a SECRET_KEY
python app.py                     # http://127.0.0.1:5000
python -m pytest                  # tests (they use your local database)
```

The tests add rows and delete them again, and refuse to run unless `DB_HOST` is `localhost` or `127.0.0.1`.
Set `FLASK_DEBUG=1` only on your own machine; it is off by default.

## Things I found in the data (and what I did about each)

1. **`polling_unit.uniqueid` is an int, but `announced_pu_results.polling_unit_uniqueid` is a varchar.**
   I join them with `CAST(polling_unit_uniqueid AS UNSIGNED) = uniqueid`. Casting the other way
   (int to CHAR) fails with a collation error on newer servers. I never join on `polling_unit_id`, which is a different number
   (a unit's position inside its ward).
2. **`polling_unit.lga_id` joins to `lga.lga_id`**, not `lga.uniqueid`.
3. **Ward link:** `polling_unit.ward_id` is only a ward number inside its LGA, so it is not a key. A polling unit belongs to a ward
   through `polling_unit.uniquewardid = ward.uniqueid`, and a ward to an LGA through `ward.lga_id = lga.lga_id`.
4. **In `announced_lga_results`, the `lga_name` column really holds the `lga_id`.** It is only used for the optional comparison note on the LGA Total page.
5. **`party_abbreviation` is `CHAR(4)`, so LABOUR is stored as `LABO`.** I match the `party` table on the first 4 characters
   of `partyid` (`LEFT(partyid, 4)`), and new results are saved with the same 4-character code.
6. **Zero dates (`0000-00-00 00:00:00`)** exist in `lga`, `ward` and some `polling_unit` rows. The dump sets its own `SQL_MODE`
   so it imports cleanly, and the app never selects those columns. The connection runs in `STRICT_TRANS_TABLES` mode so bad values are errors, not silently clipped.
7. **Engines:** `party` and `agentname` are MyISAM and I left them alone (read-only here). `polling_unit` and `announced_pu_results`
   are already InnoDB, so the Q3 transaction really can roll back.
8. **Only 18 of the 272 polling units have results** (ids 8 to 27, minus 14 and 17), in 8 LGAs. Units without results are tagged "(no results yet)" in the list,
   and the pages say so clearly instead of showing an empty table. LGAs with none say "nothing to add up".
9. **170 of the 272 polling units are empty placeholder rows** (LGA 0, no name or ward). No LGA or ward leads to them, so they cannot be picked.
10. **Polling unit 10 has two different result entries** (different people, times and scores; the second looks like it was meant for unit 14, which has none).
    Q1 shows both entries. Q2 counts every stored row, which is what a plain `SUM` gives, and shows a note naming the unit.
11. **Polling unit 16 sits in LGA 7 by its own `lga_id`, but its ward belongs to LGA 6.** Q2 follows `polling_unit.lga_id`; the Q1 selects follow the ward.
12. **The tables are latin1**, so an emoji in a name would crash the insert. The form checks for that and shows a message.

## How each question is answered

- **Q1** `/polling-unit?pu=<uniqueid>`. Chained selects use `/api/wards?lga_id=` and `/api/polling-units?ward=` (here `ward` is `ward.uniqueid`).
- **Q2** `/lga-total?lga=<lga_id>`. Shows "based on 5 of 10 polling units". A collapsed "compare with the announced LGA result"
  section is a clearly labelled extra and is not used in the totals.
- **Q3** `/new-result`. One transaction: lock the ward row, check the ward is in the LGA, check the unit number is new in that ward,
  insert the polling unit, then one `announced_pu_results` row per party (`entered_by_user`, `date_entered = NOW()`, `user_ip_address`).
  Any failure rolls everything back. Scores must be whole numbers from 0 up, checked in the browser and again on the server.
  Double submits are stopped three ways: the button locks on click, each form has a one-time token (a repeat goes to the same success page),
  and the ward lock plus the duplicate-number check make the database refuse a second copy. The token also acts as CSRF protection.
  The success page links straight to the new unit's result in Q1.

## Code and security notes

- Every SQL statement is a constant string with `%s` parameters. No SQL is built from strings.
- Database details and `SECRET_KEY` come from environment variables (`.env` locally, git-ignored; `.env.example` is provided).
- No debug mode in production. Errors show friendly pages and the database being down shows a "try again" message.
- The client IP is read from `X-Forwarded-For` (set by the host's proxy), falling back to the socket address. It is only a log field, so I don't treat it as trusted.

## Assumptions

- All 25 LGAs are in Delta State (`state_id` 25).
- "Entered by" is typed on the form because there are no logins.
- The leading party is the highest score; ties all show as leading, and an all-zero entry has no leader.

## Deploying (free: Render + TiDB Cloud Starter)

PythonAnywhere's free plan has no MySQL, so the database is a free TiDB Cloud Starter cluster (MySQL-compatible) and the app runs on Render.

1. **Database:** create a TiDB Cloud Starter cluster, open *Connect*, and load `bincom_test.sql` into a database called `bincom_test`.
2. **Render:** New → Web Service → connect this GitHub repo. Build command `pip install -r requirements.txt`, start command `gunicorn app:app`.
3. **Environment variables** (Render dashboard): `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`, `SECRET_KEY`. Do not set `DB_SSL_DISABLED`; the connection uses TLS.
4. Deploy. Render's free service sleeps when idle, so the first visit after a quiet spell can take about a minute.
