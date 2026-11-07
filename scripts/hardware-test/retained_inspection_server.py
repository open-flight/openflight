"""Loopback screen for a camera companion to an already running inspection owner."""

from __future__ import annotations

import argparse
import copy
import json
import re
import threading
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from flask import Flask, abort, jsonify, request, send_file
from werkzeug.serving import make_server

API = "/api/tester/internal-sync"
RADAR_FILES = frozenset(
    (
        "RESULT.json",
        "iwr-exchanges.json",
        "ball-evidence/reply.bin",
        "ball-evidence/exchange.json",
        "ball-evidence/decoded.json",
        "ball-evidence/coverage.json",
        "camera-evidence/manifest.json",
        "camera-evidence/frames.zip",
    )
)


class OwnerUnavailable(RuntimeError):
    """The retained owner can no longer be proven."""


class LoopbackOwner:
    """Only the existing status and explicit command endpoints are reachable."""

    def __init__(self):
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        self._opener = build_opener(ProxyHandler({}), NoRedirect())

    def _request(self, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        suffix = "" if payload is None else "/command"
        req = Request(
            "http://127.0.0.1:8765" + API + suffix,
            data=data,
            headers={"Content-Type": "application/json"},
        )
        try:
            with self._opener.open(req, timeout=2) as response:
                if response.geturl() != req.full_url:
                    raise OwnerUnavailable("Owner redirected; command outcome uncertain")
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.loads(error.read())
        except (URLError, TimeoutError, ValueError, OSError) as error:
            raise OwnerUnavailable("Owner response unavailable; do not repeat Prepare") from error

    def status(self):
        code, state = self._request()
        if code != 200 or not isinstance(state, dict):
            raise OwnerUnavailable("Original owner status unavailable")
        return state

    def command(self, payload):
        return self._request(payload)


class OwnerGuard:
    def __init__(self, owner, session_id, expected_next_number):
        self.owner = owner
        self.session_id = session_id
        self.started_at = None
        state = self.read()
        next_ready = (
            state.get("phase") == "next" and state.get("attempt_number") == expected_next_number
        )
        attempts = state.get("attempts", [])
        ids = [row.get("attempt_id") for row in attempts]
        retry_ready = (
            state.get("phase") == "paused"
            and state.get("retry_available") is True
            and state.get("attempt_number") in (expected_next_number - 1, expected_next_number)
            and len(attempts) + 1 == expected_next_number
            and all(
                row.get("name") == f"attempt-{number:03d}" for number, row in enumerate(attempts, 1)
            )
            and all(isinstance(identity, str) and identity for identity in ids)
            and len(set(ids)) == len(ids)
        )
        if not (next_ready or retry_ready):
            raise OwnerUnavailable(
                "Original owner is not at the expected Next or eligible Retry slot"
            )
        if not isinstance(state.get("phase_token"), str) or not state["phase_token"]:
            raise OwnerUnavailable("Original Next token unavailable")

    def read(self):
        state = self.owner.status()
        job = state.get("job") or {}
        if (
            state.get("session_id") != self.session_id
            or state.get("mode") != "ball_lock_inspection"
            or state.get("diagnostic") is not True
            or state.get("resources_released") is not False
            or job.get("action") != "internal_sync"
            or job.get("state") != "running"
            or not job.get("started_at")
            or (self.started_at is not None and job["started_at"] != self.started_at)
        ):
            raise OwnerUnavailable("Original inspection owner identity or live job changed")
        self.started_at = job["started_at"]
        return state


def contained_file(root, name):
    if (
        not isinstance(name, str)
        or "\\" in name
        or any(part in ("", ".", "..") for part in name.split("/"))
    ):
        return None
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    return path


def create_app(*, owner, controller, guard, source_session_dir, output_dir, screen_path):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 1024
    source = Path(source_session_dir).resolve()
    output = Path(output_dir).resolve()
    next_lock = threading.Lock()

    @app.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/")
    @app.get("/internal-sync.html")
    def screen():
        return send_file(screen_path)

    @app.get(API)
    def status():
        try:
            state = copy.deepcopy(guard.read())
        except OwnerUnavailable as error:
            return jsonify(error=str(error)), 409
        snapshot = controller.snapshot()
        state["retained_camera"] = snapshot
        state["start_available"] = False
        state["resume_available"] = False
        for attempt in state.get("attempts", []):
            for result in snapshot.get("results", []):
                number = result.get("attempt_number")
                if (
                    isinstance(number, int)
                    and attempt.get("name") == f"attempt-{number:03d}"
                    and result.get("attempt_id") == attempt.get("attempt_id")
                    and attempt.get("session_id") == guard.session_id
                ):
                    attempt["retained_camera"] = result
        return jsonify(state)

    @app.get(API + "/camera-preview.png")
    def camera_preview():
        preview = controller.preview()
        if preview is None:
            abort(404)
        png, _metadata = preview
        return app.response_class(png, mimetype="image/png")

    @app.post(API + "/command")
    def command():
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
            abort(403)
        payload = request.get_json(silent=True)
        if (
            not request.is_json
            or not isinstance(payload, dict)
            or set(payload) != {"command", "phase_token"}
            or payload["command"] not in ("next", "retry", "stop", "end")
            or not isinstance(payload["phase_token"], str)
            or not payload["phase_token"]
        ):
            return jsonify(
                error="Only explicit Next, Retry, Stop or End with the current token is allowed"
            ), 400
        try:
            state = guard.read()
            if state.get("phase_token") != payload["phase_token"]:
                return jsonify(error="Session changed; review current status"), 409
            if payload["command"] in ("stop", "end"):
                code, result = owner.command(payload)
                return jsonify(result), code
            if not next_lock.acquire(blocking=False):
                return jsonify(error="Prepare already pending; do not repeat"), 409
            try:
                expected_phase = "next" if payload["command"] == "next" else "paused"
                if (
                    state.get("phase") != expected_phase
                    or (payload["command"] == "retry" and state.get("retry_available") is not True)
                    or controller.snapshot().get("next_ready") is not True
                ):
                    return jsonify(error="Camera is not ready; Stop and End remain available"), 409
                controller.reserve_next(
                    guard.session_id, payload["phase_token"], command=payload["command"]
                )
                try:
                    code, result = owner.command(payload)
                except Exception:
                    controller.note_next_result("uncertain")
                    raise
                controller.note_next_result("accepted" if 200 <= code < 300 else "rejected")
                return jsonify(result), code
            finally:
                next_lock.release()
        except (OwnerUnavailable, RuntimeError) as error:
            return jsonify(error=str(error)), 409

    @app.get(API + "/file/<session_id>/<path:name>")
    def radar_file(session_id, name):
        if session_id != guard.session_id:
            abort(404)
        state = owner.status()
        if state.get("session_id") != guard.session_id:
            abort(404)
        allowed = {
            attempt.get("name", "") + "/" + artifact
            for attempt in state.get("attempts", [])
            for artifact in attempt.get("artifacts", [])
            if artifact in RADAR_FILES
        }
        path = contained_file(source, name) if name in allowed else None
        if path is None:
            abort(404)
        return send_file(path, as_attachment=True)

    @app.get(API + "/observer-file/<session_id>/<path:name>")
    def observer_file(session_id, name):
        if session_id != guard.session_id:
            abort(404)
        allowed = {
            result.get(key)
            for result in controller.snapshot().get("results", [])
            for key in ("manifest", "archive")
        }
        path = contained_file(output, name) if name in allowed else None
        if path is None:
            abort(404)
        return send_file(path, as_attachment=True)

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--expected-session", required=True)
    parser.add_argument("--expected-next-number", type=int, required=True)
    parser.add_argument("--source-session-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.execute:
        parser.error("--execute is required; no owner or camera was contacted")
    if (
        not re.fullmatch(r"[a-f0-9]{32}", args.expected_session)
        or not 1 <= args.expected_next_number <= 100
    ):
        parser.error("Exact session ID and positive expected Next number are required")
    source, output = args.source_session_dir.resolve(), args.output_dir.resolve()
    if not source.is_dir() or output.exists() or output.is_relative_to(source):
        parser.error("Use an existing source session and a separate new output directory")
    owner = LoopbackOwner()
    guard = OwnerGuard(owner, args.expected_session, args.expected_next_number)
    from retained_inspection_camera import RetainedInspectionCompanion

    controller = RetainedInspectionCompanion(
        source,
        output,
        args.expected_session,
        expected_attempt_number=args.expected_next_number,
        owner_status_reader=guard.read,
    )
    app = create_app(
        owner=owner,
        controller=controller,
        guard=guard,
        source_session_dir=source,
        output_dir=output,
        screen_path=Path(__file__).resolve().parents[2] / "ui/public/internal-sync.html",
    )
    http_server = None
    try:
        http_server = make_server("127.0.0.1", 8766, app, threaded=True)
        controller.start()
        http_server.serve_forever()
    finally:
        if http_server is not None:
            http_server.server_close()
        controller.close()


if __name__ == "__main__":
    main()
