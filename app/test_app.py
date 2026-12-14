import json
import os
import queue
import subprocess
import sys
import time
from pathlib import Path
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import app


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = app.create_server(0)  # port 0 = pick a free port
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=3) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_healthz_ok(self):
        self.assertEqual(self.get("/healthz")[0], 200)

    def test_ready_by_default(self):
        self.assertEqual(self.get("/readyz")[0], 200)

    def test_not_ready_when_flag_set(self):
        with mock.patch.dict("os.environ", {"FAIL_READINESS": "true"}):
            self.assertEqual(self.get("/readyz")[0], 503)

    def test_not_ready_while_shutting_down(self):
        app.SHUTTING_DOWN.set()
        try:
            self.assertEqual(self.get("/readyz")[0], 503)
            self.assertEqual(self.get("/healthz")[0], 200)  # still alive, just not ready
        finally:
            app.SHUTTING_DOWN.clear()

    def test_root_reports_version_and_never_leaks_token(self):
        with mock.patch.dict("os.environ", {"API_TOKEN": "super-secret"}):
            status, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertNotIn("super-secret", body)
        data = json.loads(body)
        self.assertTrue(data["api_token_configured"])
        self.assertIn("version", data)

    def test_metrics_counts_requests(self):
        self.get("/healthz")
        status, body = self.get("/metrics")
        self.assertEqual(status, 200)
        self.assertIn('http_requests_total{path="/healthz",code="200"}', body)
        self.assertIn("app_info{version=", body)

    def test_unknown_paths_share_one_label(self):
        self.get("/does-not-exist-1")
        self.get("/does-not-exist-2")
        _, body = self.get("/metrics")
        self.assertIn('path="other",code="404"', body)
        self.assertNotIn("does-not-exist", body)


class ShutdownTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "Requires POSIX SIGTERM")
    def test_sigterm_drains_then_exits(self):
        env = dict(os.environ, PORT="0", APP_VERSION="shutdown-test",
                   FAIL_READINESS="false", SHUTDOWN_DELAY_SECONDS="2")
        with subprocess.Popen([sys.executable, str(Path(app.__file__).resolve())],
                              env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) as child:
            try:
                lines = queue.Queue()
                threading.Thread(target=lambda: lines.put(child.stdout.readline()),
                                 daemon=True).start()
                started = json.loads(lines.get(timeout=5))
                base = f"http://127.0.0.1:{started['port']}"

                def status(path):
                    try:
                        with urllib.request.urlopen(base + path, timeout=1) as response:
                            return response.status
                    except urllib.error.HTTPError as error:
                        with error:
                            return error.code

                self.assertEqual(status("/readyz"), 200)
                child.terminate()
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    if status("/readyz") == 503:
                        break
                    time.sleep(0.02)
                else:
                    self.fail("SIGTERM did not fail readiness")
                self.assertEqual(status("/healthz"), 200)
                self.assertEqual(status("/"), 200)
                self.assertEqual(child.wait(timeout=5), 0)
                self.assertIn('"event": "stopped"', child.stdout.read())
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
