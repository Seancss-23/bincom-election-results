"""Flask routes for the Delta State election results app."""

import os
import re

import pymysql
from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

import db

NO_RESULTS_SUFFIX = " (no results yet)"


def parse_id(value):
    """Turn '12' into 12; anything else (blank, '-1', '1e3', letters) into None."""
    if value and re.fullmatch(r"[0-9]{1,9}", value.strip()):
        return int(value)
    return None


def mark_leaders(rows, score_key):
    """Copy rows, flagging the highest score as leading (ties all lead)."""
    top = max(row[score_key] for row in rows)
    return [{**row, "leading": row[score_key] == top and top > 0} for row in rows]


def group_entries(result_rows):
    """Split a polling unit's rows into separate entries (one per person and time)."""
    grouped = {}
    for row in result_rows:
        grouped.setdefault((row["entered_by"], row["entered_at"]), []).append(row)
    return [
        {
            "entered_by": entered_by or "unknown",
            "entered_at": entered_at,
            "rows": mark_leaders(rows, "score"),
            "total": sum(row["score"] for row in rows),
        }
        for (entered_by, entered_at), rows in grouped.items()
    ]


def compare_with_announced(totals, announced):
    """Pair our polling-unit sums with the official LGA figures, party by party."""
    sums = {row["party"]: row["total"] for row in totals}
    return [
        {"party": row["party"], "from_units": sums.get(row["party"], 0), "announced": row["score"]}
        for row in announced
    ]


def pretty_date(value):
    return value.strftime("%d %b %Y, %H:%M") if value else "an unknown date"


def with_status(polling_units):
    """Mark polling units that have no results so people don't pick them blindly."""
    return [
        {
            "id": unit["id"],
            "label": unit["label"] + ("" if unit["has_results"] else NO_RESULTS_SUFFIX),
            "has_results": bool(unit["has_results"]),
        }
        for unit in polling_units
    ]


def create_app():
    load_dotenv()
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ["SECRET_KEY"]
    app.jinja_env.filters["pretty_date"] = pretty_date

    def error_response(status, title, message):
        """JSON for /api/ calls, a normal page for everything else."""
        if request.path.startswith("/api/"):
            return jsonify(error=message), status
        return render_template("error.html", title=title, message=message), status

    @app.errorhandler(HTTPException)
    def handle_http_error(err):
        messages = {
            400: "That request wasn't valid. Please go back and try again.",
            404: "We couldn't find that page.",
            405: "That action isn't allowed here.",
        }
        message = messages.get(err.code, "Something went wrong.")
        return error_response(err.code, err.name, message)

    @app.errorhandler(pymysql.err.OperationalError)
    def handle_db_down(err):
        app.logger.error("Database unavailable: %s", err)
        return error_response(
            503,
            "Database unavailable",
            "We can't reach the database right now. Please try again in a minute.",
        )

    @app.errorhandler(Exception)
    def handle_unexpected_error(err):
        app.logger.exception("Unhandled error")
        return error_response(
            500, "Something went wrong", "Something went wrong on our side. Please try again."
        )

    @app.route("/")
    def index():
        return redirect(url_for("polling_unit_result"))

    # JSON endpoints used by the chained selects

    @app.route("/api/wards")
    def api_wards():
        lga_id = parse_id(request.args.get("lga_id"))
        if lga_id is None:
            return jsonify(error="lga_id must be a whole number."), 400
        return jsonify(db.list_wards(lga_id))

    @app.route("/api/polling-units")
    def api_polling_units():
        # "ward" is ward.uniqueid, the key that polling_unit.uniquewardid points to.
        ward_id = parse_id(request.args.get("ward"))
        if ward_id is None:
            return jsonify(error="ward must be a whole number."), 400
        return jsonify(with_status(db.list_polling_units(ward_id)))

    # Q1: result for one polling unit

    @app.route("/polling-unit")
    def polling_unit_result():
        page = {
            "lgas": db.list_lgas(),
            "wards": [],
            "polling_units": [],
            "selected_lga": None,
            "selected_ward": None,
            "selected_pu": None,
            "pu": None,
            "entries": [],
            "error": None,
        }
        status = 200
        requested = request.args.get("pu", "").strip()

        if requested:
            pu_id = parse_id(requested)
            pu = db.get_polling_unit(pu_id) if pu_id is not None else None
            if pu is None:
                page["error"] = "We couldn't find that polling unit. Please choose one from the list."
                status = 404
            else:
                page["pu"] = pu
                page["selected_pu"] = pu["id"]
                page["entries"] = group_entries(db.get_polling_unit_results(pu["id"]))
                if pu["ward_id"] is not None:
                    # Refill the selects so the page shows how to reach this unit.
                    page["selected_ward"] = pu["ward_id"]
                    page["selected_lga"] = pu["lga_id"]
                    page["wards"] = db.list_wards(pu["lga_id"])
                    page["polling_units"] = with_status(db.list_polling_units(pu["ward_id"]))

        return render_template("pu_result.html", **page), status

    # Q2: summed totals for one LGA

    @app.route("/lga-total")
    def lga_total():
        page = {
            "lgas": db.list_lgas(),
            "selected_lga": None,
            "lga": None,
            "rows": [],
            "grand_total": 0,
            "total_units": 0,
            "units_with_results": 0,
            "multi_entry_units": [],
            "comparison": [],
            "error": None,
        }
        status = 200
        requested = request.args.get("lga", "").strip()

        if requested:
            lga_id = parse_id(requested)
            lga = db.get_lga(lga_id) if lga_id is not None else None
            if lga is None:
                page["error"] = "We couldn't find that LGA. Please choose one from the list."
                status = 404
            else:
                totals = [
                    {"party": row["party"], "total": int(row["total"])}
                    for row in db.get_lga_totals(lga["id"])
                ]
                coverage = db.get_lga_coverage(lga["id"])
                page["lga"] = lga
                page["selected_lga"] = lga["id"]
                page["rows"] = mark_leaders(totals, "total") if totals else []
                page["grand_total"] = sum(row["total"] for row in totals)
                page["total_units"] = int(coverage["total_units"])
                page["units_with_results"] = int(coverage["units_with_results"])
                page["multi_entry_units"] = db.get_multi_entry_units(lga["id"])
                page["comparison"] = compare_with_announced(totals, db.get_announced_lga_result(lga["id"]))

        return render_template("lga_total.html", **page), status

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
