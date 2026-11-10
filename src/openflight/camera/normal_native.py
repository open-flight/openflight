"""Normal kiosk cold-start controls for the single pristine native owner."""

import json
import threading
import uuid

from flask import Flask, jsonify, request, send_from_directory
from werkzeug.serving import make_server


class NormalNativeStartup:
    """Keep physical confirmations and measured setup ahead of every RF attempt."""

    def __init__(self, files, setup_reader):
        self.files = files
        self.setup_reader = setup_reader
        self.lock = threading.RLock()
        self.phase = "loading"
        self.token = uuid.uuid4().hex
        self.accepted = None
        self.reassembled = False
        self.capture_reserved = False

    def _change(self, phase):
        self.phase, self.token = phase, uuid.uuid4().hex

    def loaded(self):
        with self.lock:
            self._change("reassemble")

    def close(self):
        with self.lock:
            self._change("closed")

    def _setup(self):
        service = self.setup_reader()
        return service.native_admission() if service is not None else None

    def require_ready(self, *, reserve=False):
        with self.lock:
            if (
                self.phase != "ready"
                or not self.reassembled
                or self.accepted is None
                or self._setup() != self.accepted
            ):
                raise RuntimeError("Complete fresh measured setup and accept it before Prepare")
            if reserve:
                self.setup_reader().reserve_native(
                    self.accepted, lambda: setattr(self, "capture_reserved", True)
                )

    def status(self):
        with self.lock:
            phase, token = self.phase, self.token
            if phase == "loading":
                state = self.files.state
                phase, token = state.get("phase", phase), state.get("phase_token", token)
            try:
                setup = self._setup() if self.reassembled else None
            except (ValueError, RuntimeError):
                setup = None
            if phase == "ready" and setup != self.accepted:
                phase = "setup"
            return {
                "enabled": phase not in {"ready", "closed"},
                "session_mode": "normal_native",
                "phase": phase,
                "phase_token": token,
                "setup_required": self.accepted is None or setup != self.accepted,
                "can_accept_setup": self.reassembled and setup is not None,
                "message": self.files.state.get("message")
                if self.phase == "loading"
                else {
                    "reassemble": "Reassemble and position the unit, then confirm.",
                    "setup": "Complete fresh measured setup, then accept it.",
                    "ready": "Setup accepted. Use Prepare for each attempt.",
                }.get(phase, "Native startup stopped."),
            }

    def action(self, action, token):
        with self.lock:
            state = self.status()
            if self.phase == "closed":
                raise RuntimeError("Native startup is closed; start a new run")
            if not isinstance(token, str) or token != state["phase_token"]:
                raise RuntimeError("Startup phase changed; refresh first")
            if action in {"switches_set", "reset_pressed"}:
                expected = {"switches": "switches_set", "reset": "reset_pressed"}
                if self.phase != "loading" or expected.get(state["phase"]) != action:
                    raise RuntimeError("Physical confirmation does not match the current phase")
                path = self.files.folder / ("startup-action-" + token + ".json")
                with path.open("x", encoding="utf-8") as stream:
                    json.dump({"command": action, "phase_token": token}, stream)
                with (self.files.folder / "commands.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"command": action, "phase_token": token}) + "\n")
            elif action == "reassembled" and self.phase == "reassemble":
                service = self.setup_reader()
                if service is None:
                    raise RuntimeError("Wait for the camera and setup service to initialize")
                cleared = service.box("clear")
                if not cleared.get("ok"):
                    raise RuntimeError(cleared.get("reason") or "Fresh setup invalidation failed")
                self.reassembled = True
                self._change("setup")
            elif action == "accept_setup" and self.phase in {"setup", "ready"}:
                accepted = self._setup()
                if accepted is None:
                    raise RuntimeError("Wait for measured setup to initialize")
                from openflight.camera.enclosure_startup import write_json

                write_json(self.files.folder / "normal-setup-admission.json", accepted)
                self.accepted = accepted
                self._change("ready")
            else:
                raise RuntimeError("Action does not match the current startup phase")
            return self.status()

    def register(self, app):
        @app.route("/api/normal-native/startup", methods=["GET", "POST"])
        def startup():
            if request.method == "GET":
                return jsonify(self.status())
            payload = request.get_json(silent=True) or {}
            try:
                if not isinstance(payload, dict):
                    raise ValueError("Expected a startup action")
                return jsonify(self.action(payload.get("action"), payload.get("phase_token")))
            except (ValueError, RuntimeError, OSError) as error:
                return jsonify({"error": str(error)}), 409

    def serve_bootstrap(self, host, port, directory):
        """Expose confirmations before collector initialization blocks on the operator."""
        app = Flask(__name__, static_folder=str(directory), static_url_path="")
        self.register(app)

        @app.get("/")
        def index():
            return send_from_directory(directory, "index.html")

        http = make_server(host, port, app, threaded=True)
        worker = threading.Thread(target=http.serve_forever, daemon=True, name="native-bootstrap")
        worker.start()
        return http
