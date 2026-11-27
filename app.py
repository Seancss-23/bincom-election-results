"""Flask routes for the Delta State election results app."""

import os

import pymysql
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException


def create_app():
    load_dotenv()
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ["SECRET_KEY"]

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

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
