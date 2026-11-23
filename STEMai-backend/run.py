import os
import sys
import asyncio
from pathlib import Path

from dotenv import load_dotenv

# Repo-root .env is shared by both services; a per-service .env overrides it.
# Neither overrides a real environment variable, so systemd Environment= and
# `FRONTEND_PORT=3001 python app.py` still win (staged cutovers rely on that).
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
load_dotenv()

# Logs contain emoji and non-Latin text; cp1252 stdout on Windows would raise
# UnicodeEncodeError mid-request.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

PORT = int(os.getenv("BACKEND_PORT", "8123"))
HOST = os.getenv("BACKEND_HOST", "127.0.0.1")

if sys.platform == "win32":
    # Playwright needs the Proactor loop for subprocesses on Windows.
    from uvicorn import Config
    from uvicorn.server import Server

    class ProactorServer(Server):
        def run(self, sockets=None):
            loop = asyncio.ProactorEventLoop()
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self.serve(sockets=sockets))

    ProactorServer(config=Config(app="app.app:app", host=HOST, port=PORT, reload=False)).run()
else:
    import uvicorn

    uvicorn.run("app.app:app", host=HOST, port=PORT, reload=False)
