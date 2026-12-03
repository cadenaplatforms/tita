"""Run an installed script with native responses replayed at the HTTP boundary."""
import json
from pathlib import Path
import runpy
import sys
from urllib.parse import urlsplit

recording, script = map(Path, sys.argv[1:3])
sys.argv = [str(script), *sys.argv[3:]]
routes = json.loads(recording.read_text(encoding="utf-8"))
sys.path.insert(0, str(script.parents[2] / "last30days/scripts"))
from lib import http


unexpected = []


def reject(event):
    unexpected.append(event)
    raise AssertionError(f"Unexpected I/O during offline replay: {event}")


def guard(event, args):
    if event == "subprocess.Popen":
        # This installation has no external source or credential tools.
        raise FileNotFoundError(args[0])
    if event in {"socket.connect", "socket.getaddrinfo"}:
        reject(event)


def replay(method, url, **kwargs):
    parsed = urlsplit(url)
    key = f"{method} {parsed.hostname}{parsed.path}"
    if key not in routes:
        reject(key)
    response = routes[key]
    if "status" in response:
        raise http.HTTPError(response["message"], status_code=response["status"])
    return response


sys.addaudithook(guard)
http.request = replay
try:
    runpy.run_path(str(script), run_name="__main__")
finally:
    # Adapters normally convert transport exceptions into source outcomes.
    if unexpected:
        raise AssertionError(f"Unexpected requests: {unexpected}")
