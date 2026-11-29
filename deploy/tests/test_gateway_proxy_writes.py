"""Only the backend may write to the gateway; every caller may call models and read.

Runs the gateway's own proxy configuration (deploy/compose/gateway-proxy.cfg)
in HAProxy in front of a stand-in gateway that answers every request, and
sends requests the way each caller does. Which network a request comes from is
the client's address against GATEWAY_APP_SUBNET / GATEWAY_APP_HOST, so the
three cases below are three proxies started with different values: one where
127.0.0.1 is the backend on the app network, one where it is a caller from
elsewhere (a sandbox, the metering proxy, a shell through 172.17.0.1:4000), and
one where it is the host's own address on the app network.

HAProxy is the binary on PATH, or the pinned image when HAPROXY_IMAGE is set
(CI), run on the host network.
"""

import http.client
import http.server
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "deploy/compose/gateway-proxy.cfg"

# What a caller from outside the app network sends and must keep getting.
MODEL_CALLS = [
    ("POST", "/v1/messages"),
    ("POST", "/v1/messages/count_tokens"),
    ("POST", "/v1/chat/completions"),
    ("POST", "/chat/completions"),
    ("POST", "/v1/responses"),
    ("POST", "/v1/embeddings"),
    ("POST", "/v1/audio/transcriptions"),
    ("POST", "/v1beta/models/gemini-4-argon:generateContent"),
    ("POST", "/api/event_logging/batch"),
    ("POST", "/v1/search/tavily"),
]
READS = [
    ("GET", "/v1/models"),
    ("GET", "/model/info"),
    ("GET", "/key/info"),
    ("GET", "/health/readiness"),
]
# Management writes: routes, prices, credentials, keys, budgets, settings.
WRITES = [
    ("POST", "/model/new"),
    ("POST", "/model/update"),
    ("PATCH", "/model/0abe7ce7-c6a5-4798-a1ad-4e1de47fb6df/update"),
    ("POST", "/model/delete"),
    ("POST", "/model/block"),
    ("POST", "/model/unblock"),
    ("POST", "/config/update"),
    ("POST", "/config/field/update"),
    ("PATCH", "/config/cost_margin_config"),
    ("POST", "/credentials"),
    ("POST", "/key/generate"),
    ("POST", "/key/update"),
    ("POST", "/key/delete"),
    ("POST", "/user/new"),
    ("POST", "/team/new"),
    ("POST", "/budget/new"),
    ("POST", "/fallback"),
    ("POST", "/cache/flushall"),
    ("POST", "/reload/model_cost_map"),
    # Registered only on first use in the pinned LiteLLM.
    ("POST", "/config_overrides/hashicorp_vault"),
    ("POST", "/v1/mcp/server"),
    ("POST", "/access_group/new"),
    # Begins like a model call (/search) and is not one.
    ("POST", "/search_tools"),
    ("DELETE", "/search_tools/tavily"),
    # The same write spelled so that only decoding shows what it is.
    ("POST", "/model%2Fnew"),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Gateway(http.server.ThreadingHTTPServer):
    """Answers 200 to everything and remembers what reached it."""

    daemon_threads = True

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

        gateway = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                if length:
                    self.rfile.read(length)
                if self.path != "/health/liveliness":
                    gateway.seen.append((self.command, self.path))
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = _answer

            def log_message(self, *args) -> None:
                pass

        super().__init__(("127.0.0.1", _free_port()), Handler)


class _Proxy:
    """gateway-proxy.cfg, listening on a free port in front of ``gateway``."""

    def __init__(self, gateway: _Gateway, *, subnet: str, host: str) -> None:
        self.dir = tempfile.TemporaryDirectory()
        here = Path(self.dir.name)
        # The proxy's own user in the image must be able to create its socket.
        here.chmod(0o777)
        self.port = _free_port()
        upstream = gateway.server_address[1]
        text = CONFIG.read_text()
        # The listener, the colors' port and the two paths are the box's; the
        # rules under test are left exactly as they are.
        for old, new in (
            ("bind :4000", f"bind 127.0.0.1:{self.port}"),
            (':4000"', f':{upstream}"'),
            ("/tmp/gateway-proxy.sock", f"{here}/proxy.sock"),
            ("/var/lib/gateway-proxy/servers.state", f"{here}/servers.state"),
        ):
            assert old in text, old
            text = text.replace(old, new)
        config = here / "haproxy.cfg"
        config.write_text(text)
        config.chmod(0o644)
        env = {
            "GATEWAY_BLUE_ADDR": "127.0.0.1",
            "GATEWAY_GREEN_ADDR": "127.0.0.1",
            "GATEWAY_APP_SUBNET": subnet,
            "GATEWAY_APP_HOST": host,
        }
        image = os.environ.get("HAPROXY_IMAGE")
        if image:
            command = ["docker", "run", "--rm", "--network", "host", "-v", f"{here}:{here}"]
            for name, value in env.items():
                command += ["-e", f"{name}={value}"]
            command += [image, "haproxy", "-db", "-f", str(config)]
            run_env = None
        else:
            command = ["haproxy", "-db", "-f", str(config)]
            run_env = {**os.environ, **env}
        self.process = subprocess.Popen(
            command, env=run_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
        # Both colors start down (init-state) and come up after two checks.
        deadline = time.monotonic() + 60
        while True:
            if self.process.poll() is not None:
                raise AssertionError(self.process.stdout.read().decode())
            try:
                if self.request("GET", "/health/liveliness")[0] == 200:
                    return
            except OSError:
                pass
            if time.monotonic() > deadline:
                self.close()
                raise AssertionError("the proxy never sent a request to the gateway")
            time.sleep(0.3)

    def request(self, method: str, path: str) -> tuple[int, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(
                method, path, body=b"{}", headers={"Authorization": "Bearer sk-test"}
            )
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def close(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()
        self.dir.cleanup()


class GatewayProxyWritesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.gateway = _Gateway()
        threading.Thread(target=self.gateway.serve_forever, daemon=True).start()
        self.addCleanup(self.gateway.server_close)
        self.addCleanup(self.gateway.shutdown)

    def proxy(self, *, subnet: str, host: str) -> _Proxy:
        proxy = _Proxy(self.gateway, subnet=subnet, host=host)
        self.addCleanup(proxy.close)
        return proxy

    def test_a_caller_outside_the_app_network_calls_models_and_reads_but_never_writes(self):
        proxy = self.proxy(subnet="10.255.255.0/24", host="10.255.255.1")
        for method, path in MODEL_CALLS + READS:
            with self.subTest(method=method, path=path):
                status, _ = proxy.request(method, path)
                self.assertEqual(status, 200)
                self.assertIn((method, path), self.gateway.seen)
        for method, path in WRITES:
            with self.subTest(method=method, path=path):
                status, body = proxy.request(method, path)
                self.assertEqual(status, 403)
                self.assertIn(b"admin models page", body)
                self.assertNotIn((method, path), self.gateway.seen)

    def test_the_backend_on_the_app_network_writes(self):
        proxy = self.proxy(subnet="127.0.0.0/8", host="127.255.255.254")
        for method, path in WRITES + MODEL_CALLS + READS:
            with self.subTest(method=method, path=path):
                self.assertEqual(proxy.request(method, path)[0], 200)
                self.assertIn((method, path), self.gateway.seen)

    def test_the_host_reaching_the_app_network_address_does_not_write(self):
        proxy = self.proxy(subnet="127.0.0.0/8", host="127.0.0.1")
        for method, path in WRITES:
            with self.subTest(method=method, path=path):
                self.assertEqual(proxy.request(method, path)[0], 403)
                self.assertNotIn((method, path), self.gateway.seen)
        self.assertEqual(proxy.request("POST", "/v1/messages")[0], 200)


if __name__ == "__main__":
    unittest.main()
