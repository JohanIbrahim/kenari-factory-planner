"""Authenticated HTTP access to the shared planning service."""

import hashlib
import hmac
import logging
import os
import sqlite3
from functools import wraps

from flask import Flask, Response, g, jsonify, render_template, request

from commit_journal import CommitJournal
from inbox_harness import LangChainExtractor
from planner_client import PlannerAPIError, PlannerClient
from replan_service import ReplanCoordinator, RequestRejected


def create_app(coordinator, planner_token, approver_token):
    if (not isinstance(planner_token, str) or not isinstance(approver_token, str)
            or min(len(planner_token), len(approver_token)) < 32 or planner_token == approver_token
            or any(char.isspace() for char in planner_token + approver_token)):
        raise ValueError("configure two distinct bearer tokens of at least 32 characters")
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 4096
    planner_digest = hashlib.sha256(planner_token.encode()).digest()
    approver_digest = hashlib.sha256(approver_token.encode()).digest()

    def authorize(*, approver_only=False):
        def wrap(handler):
            @wraps(handler)
            def invoke(*args, **kwargs):
                scheme, _, token = request.headers.get("Authorization", "").partition(" ")
                digest = hashlib.sha256(token.encode()).digest()
                planner = hmac.compare_digest(digest, planner_digest)
                approver = hmac.compare_digest(digest, approver_digest)
                if scheme.lower() != "bearer" or not (planner or approver):
                    return jsonify(error="unauthorized"), 401, {"WWW-Authenticate": "Bearer"}
                if approver_only and not approver:
                    return jsonify(error="approver_required"), 403
                g.planner_role = "approver" if approver else "planner"
                return handler(*args, **kwargs)
            return invoke
        return wrap

    @app.after_request
    def prevent_caching(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(RequestRejected)
    def rejected(exc):
        return jsonify(error=exc.code), exc.status

    @app.errorhandler(PlannerAPIError)
    @app.errorhandler(sqlite3.Error)
    def unavailable(exc):
        logging.getLogger(__name__).warning("planner_dependency_unavailable error_type=%s", type(exc).__name__)
        return jsonify(error="dependency_unavailable"), 503

    @app.get("/draft")
    @authorize()
    def draft():
        return jsonify(coordinator.view())

    @app.get("/")
    def workspace_shell():
        return render_template("planner.html")

    @app.get("/workspace")
    @authorize()
    def workspace():
        return jsonify(**coordinator.view(workspace=True), role=g.planner_role)

    @app.get("/updates")
    @authorize()
    def updates():
        def stream():
            for version in coordinator.updates():
                yield f"data: {version}\n\n" if version is not None else ": keepalive\n\n"
        return Response(stream(), mimetype="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @app.get("/metrics")
    @authorize()
    def metrics():
        return jsonify(coordinator.metrics())

    @app.post("/refresh")
    @authorize()
    def refresh():
        coordinator.request_refresh()
        return jsonify(accepted=True), 202

    def revision_body(fields):
        body = request.get_json(silent=True)
        if (not isinstance(body, dict) or set(body) != fields or not isinstance(body.get("revision"), str)
                or len(body["revision"]) != 32):
            raise RequestRejected("invalid_revision_request", 400)
        return body

    @app.post("/commit")
    @authorize(approver_only=True)
    def commit():
        body = revision_body({"revision"})
        result, status = coordinator.commit(body["revision"])
        return jsonify(result), status

    @app.post("/reject")
    @authorize(approver_only=True)
    def reject():
        body = revision_body({"revision"})
        return jsonify(coordinator.reject(body["revision"]))

    @app.post("/resolve-commit")
    @authorize(approver_only=True)
    def resolve_commit():
        body = revision_body({"revision", "outcome"})
        if body["outcome"] != "not_applied":
            raise RequestRejected("independent_verification_required", 400)
        return jsonify(coordinator.confirm_not_applied(body["revision"]))

    return app


ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def load_environment(path=ENV_FILE):
    """Read the project .env file if present. Variables already set in the process take precedence."""
    from dotenv import load_dotenv
    return load_dotenv(path, override=False)


def serve(*, bind, port, planner_token, approver_token):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    client = PlannerClient(os.getenv("SIMULATOR_URL", "http://127.0.0.1:8090"), timeout=2)
    journal = CommitJournal(os.getenv("PLANNER_STATE_DB", "planner-state.sqlite3"), client.base_url)
    model = None
    if os.getenv("PLANNER_ENABLE_MODEL") == "1":
        model = LangChainExtractor(os.getenv("OPENAI_API_KEY"), model=os.getenv("PLANNER_MODEL", "gpt-4o-mini"))
    coordinator = ReplanCoordinator(client, model=model, journal=journal)
    app = create_app(coordinator, planner_token, approver_token)
    coordinator.start()
    try:
        app.run(host=bind, port=port, threaded=True, use_reloader=False)
    finally:
        coordinator.stop()


def main():
    """Standalone Flask workspace. The Nuxt service uses planning_engine.py instead."""
    load_environment()
    serve(bind=os.getenv("PLANNER_BIND", "127.0.0.1"), port=int(os.getenv("PLANNER_PORT", "8091")),
          planner_token=os.getenv("PLANNER_TOKEN"), approver_token=os.getenv("APPROVER_TOKEN"))


if __name__ == "__main__":
    main()
