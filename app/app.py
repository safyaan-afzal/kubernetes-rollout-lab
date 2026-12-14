"""Tiny HTTP service used to practise Kubernetes rollouts, probes and metrics.

Standard library only, so the image stays small and the focus stays on the
platform rather than the app. Behaviour that matters to Kubernetes:

* /healthz  liveness: is the process alive?
* /readyz   readiness: should this pod receive traffic? Fails while shutting
            down, or when FAIL_READINESS=true (used to simulate a bad release).
* /metrics  Prometheus text format.
* SIGTERM   marks the pod not ready, waits briefly so the endpoint is removed
            from the Service, then exits (graceful shutdown during rollouts).
"""
import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = os.environ.get("APP_VERSION", "dev")
PORT = int(os.environ.get("PORT", "8080"))
KNOWN_PATHS = {"/", "/healthz", "/readyz", "/metrics"}

STARTED = time.time()
SHUTTING_DOWN = threading.Event()
_lock = threading.Lock()
_requests = {}  # (path, code) -> count


def fail_readiness() -> bool:
    return os.environ.get("FAIL_READINESS", "false").lower() == "true"


def record(path: str, code: int) -> None:
    label = path if path in KNOWN_PATHS else "other"  # keep label cardinality bounded
    with _lock:
        _requests[(label, code)] = _requests.get((label, code), 0) + 1


def render_metrics() -> str:
    lines = [
        "# HELP http_requests_total Total HTTP requests handled.",
        "# TYPE http_requests_total counter",
    ]
    with _lock:
        for (path, code), n in sorted(_requests.items()):
            lines.append(f'http_requests_total{{path="{path}",code="{code}"}} {n}')
    lines += [
        "# HELP app_info Build information.",
        "# TYPE app_info gauge",
        f'app_info{{version="{VERSION}"}} 1',
        "# HELP app_uptime_seconds Seconds since the process started.",
        "# TYPE app_uptime_seconds gauge",
        f"app_uptime_seconds {time.time() - STARTED:.0f}",
    ]
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    server_version = "rollout-lab"

    def _send(self, code: int, body: str, content_type: str = "text/plain; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        record(self.path.split("?")[0], code)

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        path = self.path.split("?")[0]
        if path == "/healthz":
            self._send(200, "ok\n")
        elif path == "/readyz":
            if SHUTTING_DOWN.is_set() or fail_readiness():
                self._send(503, "not ready\n")
            else:
                self._send(200, "ready\n")
        elif path == "/metrics":
            self._send(200, render_metrics(), "text/plain; version=0.0.4")
        elif path == "/":
            body = {
                "message": os.environ.get("GREETING", "hello"),
                "version": VERSION,
                "pod": os.environ.get("HOSTNAME", "unknown"),
                "api_token_configured": bool(os.environ.get("API_TOKEN")),  # never echo the value
            }
            self._send(200, json.dumps(body) + "\n", "application/json")
        else:
            self._send(404, "not found\n")

    def log_message(self, fmt, *args) -> None:  # structured logs to stdout
        print(json.dumps({"ts": round(time.time(), 3), "client": self.client_address[0],
                          "msg": fmt % args}), flush=True)


def create_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("0.0.0.0", port), Handler)


def main() -> None:
    server = create_server(PORT)
    delay = float(os.environ.get("SHUTDOWN_DELAY_SECONDS", "5"))

    def on_sigterm(signum, frame):
        SHUTTING_DOWN.set()  # readiness now fails, so the Service stops sending traffic

        def stop():
            time.sleep(delay)  # let endpoint removal propagate before closing the listener
            server.shutdown()

        threading.Thread(target=stop, daemon=True).start()

    signal.signal(signal.SIGTERM, on_sigterm)
    print(json.dumps({"event": "starting", "version": VERSION, "port": server.server_address[1]}), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    print(json.dumps({"event": "stopped"}), flush=True)
    sys.exit(0)


if __name__ == "__main__":
    main()
