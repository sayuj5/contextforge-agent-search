"""Serve the production UI and real API together on a separate local demo port."""

import argparse
import json
import threading
import time
import webbrowser
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import uvicorn
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

from app.config import CONTRACT_VERSION
from app.main import app as api
from app.main import lifespan

URL = "http://127.0.0.1:8788/"


def ready() -> bool:
    try:
        with urlopen(URL + "api/health", timeout=1) as response:
            return json.load(response) == {"status": "ok", "contract": CONTRACT_VERSION}
    except (OSError, URLError, ValueError):
        return False


def open_when_ready() -> None:
    for _ in range(50):
        if ready():
            webbrowser.open(URL)
            return
        time.sleep(0.2)


def create_demo() -> Starlette:
    dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        raise SystemExit("Build the UI first with npm --prefix frontend run build.")
    return Starlette(
        lifespan=lifespan,
        routes=[
            Mount("/api", app=api),
            Mount("/", app=StaticFiles(directory=dist, html=True)),
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true", help="Open the demo in your default browser.")
    args = parser.parse_args()
    print(f"ContextForge demo at {URL}", flush=True)
    if args.browser and ready():
        webbrowser.open(URL)
    else:
        demo = create_demo()
        if args.browser:
            threading.Thread(target=open_when_ready, daemon=True).start()
        uvicorn.run(demo, host="127.0.0.1", port=8788, access_log=False)
