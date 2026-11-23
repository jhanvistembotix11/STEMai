# =========================
# STEMbotix AI — page server
# Serves the HTML/JS/CSS and proxies /api/* and /auth/* to the FastAPI backend.
# =========================
import os
import re
import logging
from pathlib import Path

import requests as http_requests
from flask import Flask, render_template, send_from_directory, request, Response
from dotenv import load_dotenv

# Repo-root .env is shared by both services; a per-service .env overrides it.
# Neither overrides a real environment variable, so systemd Environment= and
# `FRONTEND_PORT=3001 python app.py` still win (staged cutovers rely on that).
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("stembotix.frontend")

app = Flask(__name__)
# Always re-read a template that changed on disk (one file-time check per render), so an edited
# page shows without restarting the server. Without it Flask keeps the page it first loaded.
app.config["TEMPLATES_AUTO_RELOAD"] = True


@app.url_defaults
def _static_version(endpoint, values):
    # nginx caches /static/ for 7 days; the file's mtime in the URL makes a deploy show at once.
    if endpoint == "static" and "filename" in values:
        path = os.path.join(app.static_folder, values["filename"])
        if os.path.isfile(path):
            values["v"] = int(os.path.getmtime(path))

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8123")
PROXY_TIMEOUT = int(os.getenv("PROXY_TIMEOUT_SECONDS", "120"))

# ── Desktop only ─────────────────────────────────────────────
# The app needs a real keyboard, a wide canvas (Blockzie, simulator, IDE) and
# a file picker, so phones and tablets get a notice instead of a broken layout.
_MOBILE_UA = re.compile(
    r"android|iphone|ipad|ipod|iemobile|blackberry|bb10|windows phone|"
    r"opera mini|mobile safari|silk|kindle|playbook|webos|palm|symbian",
    re.I,
)
_DESKTOP_OVERRIDE = re.compile(r"windows nt|macintosh|cros|x11", re.I)
DESKTOP_ONLY = os.getenv("DESKTOP_ONLY", "true").lower() == "true"


def _is_mobile(user_agent: str) -> bool:
    if not user_agent:
        return False
    # "Request desktop site" sends a desktop UA — those are let through on purpose.
    if _DESKTOP_OVERRIDE.search(user_agent) and not re.search(r"android", user_agent, re.I):
        return False
    return bool(_MOBILE_UA.search(user_agent))


@app.before_request
def block_mobile_devices():
    """Page loads from phones/tablets get the notice; APIs and assets are untouched."""
    if not DESKTOP_ONLY:
        return None
    path = request.path
    if path.startswith(("/api/", "/auth/", "/static/", "/blockzie/")):
        return None
    if _is_mobile(request.headers.get("User-Agent", "")):
        return render_template("desktop_only.html"), 200
    return None


# ── API proxy ────────────────────────────────────────────────
# nginx talks only to this service, so every /api/* and /auth/* call is
# forwarded to FastAPI from here — in production too, not just local dev.

# Hop-by-hop headers describe THIS connection and must not be relayed.
_HOP_BY_HOP = {
    "content-encoding", "content-length", "transfer-encoding", "connection",
    "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailers", "upgrade",
}


def _proxy(prefix: str, path: str) -> Response:
    """Forward the current request to the backend, streaming the response.

    Streaming matters: /api/lab/generate/stream is server-sent events. Reading
    resp.content here would buffer the whole answer and release it in one
    chunk, so the Programming Lab's token-by-token output would sit blank for
    the full generation and then appear at once.
    """
    headers = {k: v for k, v in request.headers if k.lower() != "host"}
    try:
        resp = http_requests.request(
            method=request.method,
            url=f"{BACKEND_URL}/{prefix}/{path}",
            headers=headers,
            data=request.get_data(),
            params=request.args,
            timeout=PROXY_TIMEOUT,
            allow_redirects=False,
            stream=True,
        )
    except http_requests.exceptions.ConnectionError:
        log.error("backend unreachable at %s", BACKEND_URL)
        return Response(
            '{"error": "Backend unreachable. Is the FastAPI server running?"}',
            502, {"Content-Type": "application/json"},
        )
    except http_requests.exceptions.Timeout:
        return Response(
            '{"error": "The backend took too long to respond."}',
            504, {"Content-Type": "application/json"},
        )

    out = {k: v for k, v in resp.headers.items() if k.lower() not in _HOP_BY_HOP}
    # Tell nginx not to buffer this response, or SSE stalls again at that hop.
    if resp.headers.get("Content-Type", "").startswith("text/event-stream"):
        out["X-Accel-Buffering"] = "no"
        out["Cache-Control"] = "no-cache"

    return Response(
        resp.iter_content(chunk_size=None),  # None => forward chunks as they land
        resp.status_code,
        out,
    )


@app.route("/api/<path:path>", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def proxy_api(path):
    return _proxy("api", path)


@app.route("/auth/<path:path>", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def proxy_auth(path):
    return _proxy("auth", path)


@app.route("/healthz")
def healthz():
    """Liveness for this service only.

    Deliberately does not touch the backend: deploy.sh checks the two services
    separately, and a health check that proxies would blame the frontend for a
    backend outage.
    """
    return {"ok": True, "service": "frontend"}


BLOCKZIE_DIR = os.path.join(os.path.dirname(__file__), "static", "blockzie")

# ── Pages ────────────────────────────────────────────────────

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/ide")
def ide():
    return render_template("ide.html")

@app.route("/dashboard")
def dashboard_page():
    return render_template("dashboard.html")

@app.route("/iot")
def iot_dashboard():
    return render_template("dashboard.html")

@app.route("/simulator")
def simulator_page():
    return render_template("simulator.html")

@app.route("/esp32-simulator")
def esp32_simulator_page():
    return render_template("Esp32 simulator.html")

@app.route("/blockzie")
def blockzie_app():
    # The built Blockzie SPA is not in git (see .gitignore) — it is copied onto
    # the server out of band. Say so instead of returning a bare 404 into the
    # iframe, which reads as "the app is broken".
    if not os.path.isfile(os.path.join(BLOCKZIE_DIR, "index.html")):
        log.warning("Blockzie bundle missing at %s", BLOCKZIE_DIR)
        return render_template("blockzie_missing.html", path=BLOCKZIE_DIR), 200
    return send_from_directory(BLOCKZIE_DIR, "index.html")

@app.route("/blockzie/<path:filename>")
def blockzie_static(filename):
    return send_from_directory(BLOCKZIE_DIR, filename)

@app.route("/blockzie_bridge")
def blockzie_bridge():
    return render_template("blockzie_bridge.html")

@app.route("/programming-lab")
def programming_lab():
    return render_template("programming_lab.html")

# ── Run ──────────────────────────────────────────────────────
if __name__ == "__main__":
    app.run(
        host=os.getenv("FRONTEND_HOST", "127.0.0.1"),
        port=int(os.getenv("FRONTEND_PORT", "3000")),
        debug=os.getenv("DEBUG", "false").lower() == "true",
    )