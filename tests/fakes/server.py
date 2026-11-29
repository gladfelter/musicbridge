"""Loopback HTTP harness shared by the backend fakes (spec §6).

Every HTTP-level fake (Spotify, last.fm, Google OAuth) implements
:meth:`Fake.route` and is served by :class:`FakeServer` on an ephemeral
``127.0.0.1`` port. The harness owns only transport concerns: request logging,
JSON responses, keep-alive, threading and shutdown. Contract logic lives in the
individual fakes.

Standard library only (the tests themselves use ``httpx``/``pytest``).
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator, Mapping

__all__ = [
    "ENV_VARS",
    "Fake",
    "FakeResponse",
    "FakeServer",
    "fake_env",
    "json_response",
]

#: Environment variables the client resolves its endpoints from (spec §6).
ENV_VARS = (
    "MUSICBRIDGE_SPOTIFY_API_BASE",
    "MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE",
    "MUSICBRIDGE_LASTFM_BASE",
    "MUSICBRIDGE_GOOGLE_DEVICE_URL",
    "MUSICBRIDGE_GOOGLE_TOKEN_URL",
)

JSON_TYPE = "application/json"


@dataclass(frozen=True)
class FakeResponse:
    """A canned HTTP response produced by a fake."""

    status: int = 200
    body: bytes = b"{}"
    headers: Mapping[str, str] = field(default_factory=dict)


def json_response(
    payload: Any, status: int = 200, headers: Mapping[str, str] | None = None
) -> FakeResponse:
    """Encode ``payload`` as UTF-8 JSON with ``Content-Type: application/json``."""
    merged = {"Content-Type": JSON_TYPE}
    merged.update(headers or {})
    return FakeResponse(status=status, body=json.dumps(payload).encode("utf-8"), headers=merged)


def _query_dict(raw_query: str) -> dict[str, str]:
    parsed = urllib.parse.parse_qs(raw_query, keep_blank_values=True)
    return {key: values[-1] for key, values in parsed.items()}


class Fake:
    """Base class for HTTP-level fakes: request log, fault injection, dispatch.

    Subclasses implement :meth:`route` and get, for free:

    * ``self.requests`` — one dict per received request with
      ``{method, path, query, headers, body, json, form}`` so a test can assert
      "the client POSTed 100 uris, then 100, then 50".
    * :meth:`inject` / :meth:`fail_next` — the fault knobs from spec §2.6.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.requests: list[dict[str, Any]] = []
        self._faults: list[dict[str, Any]] = []
        self._server: "FakeServer | None" = None

    # -- server wiring ----------------------------------------------------- #
    @property
    def server(self) -> "FakeServer | None":
        return self._server

    @server.setter
    def server(self, server: "FakeServer | None") -> None:
        self._server = server

    @property
    def base_url(self) -> str:
        """Absolute base URL of the loopback server serving this fake."""
        if self._server is None:
            raise RuntimeError(
                "this fake is not being served yet; use `with FakeServer(fake)` or `fake_env(...)`"
            )
        return self._server.base_url

    # -- transport --------------------------------------------------------- #
    def handle(
        self,
        method: str,
        path: str,
        query: dict[str, str],
        headers: dict[str, str],
        body: bytes,
    ) -> FakeResponse:
        """Log the request, apply injected faults, then dispatch to :meth:`route`."""
        record = _record_request(method, path, query, headers, body)
        with self._lock:
            self.requests.append(record)
        delay, injected = self._apply_faults(record)
        if delay:
            time.sleep(delay)
        if injected is not None:
            return injected
        return self.route(record)

    def route(self, request: dict[str, Any]) -> FakeResponse:
        """Produce the response for a logged request. Implemented by each fake."""
        raise NotImplementedError

    # -- fault injection ---------------------------------------------------- #
    def inject(
        self,
        *,
        path_prefix: str = "",
        status: int | None = None,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        delay: float | None = None,
        times: int | None = None,
        method: str | None = None,
    ) -> None:
        """Inject a fault for requests whose path starts with ``path_prefix``.

        ``times`` limits how many matching requests are affected (``None`` = forever).
        A fault with ``status``/``body`` replaces the response; a fault with only
        ``delay`` adds latency and lets the request through. Faults are applied in
        insertion order, so earlier faults win.
        """
        fault = {
            "path_prefix": path_prefix,
            "method": method.upper() if method else None,
            "status": status,
            "body": body,
            "headers": dict(headers or {}),
            "delay": delay,
            "times": times,
        }
        with self._lock:
            self._faults.append(fault)

    def fail_next(self, count: int = 1, status: int = 500, message: str = "Injected failure") -> None:
        """Convenience: the next ``count`` requests fail with ``status``."""
        payload = json.dumps({"error": {"status": status, "message": message}}).encode("utf-8")
        fault = {
            "path_prefix": "",
            "method": None,
            "status": status,
            "body": payload,
            "headers": {"Content-Type": JSON_TYPE},
            "delay": None,
            "times": count,
        }
        with self._lock:
            self._faults.insert(0, fault)

    def clear_faults(self) -> None:
        """Drop every queued fault."""
        with self._lock:
            self._faults.clear()

    def _apply_faults(self, record: dict[str, Any]) -> tuple[float, FakeResponse | None]:
        delay = 0.0
        response: FakeResponse | None = None
        with self._lock:
            for fault in list(self._faults):
                if not self._fault_matches(fault, record):
                    continue
                delay += fault["delay"] or 0.0
                consumed = True
                if fault["status"] is not None or fault["body"] is not None:
                    response = FakeResponse(
                        status=int(fault["status"] or 200),
                        body=fault["body"] if fault["body"] is not None else b"",
                        headers=dict(fault["headers"]),
                    )
                if fault["times"] is not None:
                    fault["times"] -= 1
                    consumed = fault["times"] <= 0
                if response is not None:
                    if consumed:
                        self._faults.remove(fault)
                    break
                if consumed:
                    self._faults.remove(fault)
        return delay, response

    @staticmethod
    def _fault_matches(fault: dict[str, Any], record: dict[str, Any]) -> bool:
        if fault["times"] is not None and fault["times"] <= 0:
            return False
        if fault["method"] and fault["method"] != record["method"]:
            return False
        return record["path"].startswith(fault["path_prefix"])


def _record_request(
    method: str,
    path: str,
    query: dict[str, str],
    headers: dict[str, str],
    body: bytes,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "method": method.upper(),
        "path": path,
        "query": dict(query),
        "headers": dict(headers),
        "body": body,
        "json": None,
        "form": None,
    }
    content_type = headers.get("content-type", "")
    if body and "json" in content_type:
        try:
            record["json"] = json.loads(body.decode("utf-8"))
        except ValueError:
            record["json"] = None
    elif body and "x-www-form-urlencoded" in content_type:
        record["form"] = _query_dict(body.decode("utf-8"))
    return record


class _FakeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    fake: Fake


class _FakeRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FakeServer/1.0"
    sys_version = ""
    # Without TCP_NODELAY the loopback request/response pairs pay the 40 ms
    # delayed-ACK penalty, which alone would blow the §6 throughput budget.
    disable_nagle_algorithm = True

    def _dispatch(self) -> None:  # noqa: C901 - straight-line transport code
        parsed = urllib.parse.urlsplit(self.path)
        query = _query_dict(parsed.query)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        headers = {key.lower(): value for key, value in self.headers.items()}
        try:
            response = self.server.fake.handle(self.command, parsed.path, query, headers, body)
        except Exception as exc:  # pragma: no cover - defensive: never serve HTML
            response = json_response(
                {"error": {"status": 500, "message": f"fake raised {type(exc).__name__}: {exc}"}},
                status=500,
            )
        payload = response.body
        self.send_response(response.status)
        sent = {"Content-Type": JSON_TYPE}
        sent.update(response.headers)
        for key, value in sent.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    do_GET = _dispatch
    do_POST = _dispatch
    do_PUT = _dispatch
    do_PATCH = _dispatch
    do_DELETE = _dispatch
    do_HEAD = _dispatch

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        """Silence stderr access logging; ``FakeServer.requests`` is the log."""


class FakeServer:
    """``ThreadingHTTPServer`` on ``127.0.0.1:0`` serving one :class:`Fake`."""

    def __init__(self, fake: Fake, *, host: str = "127.0.0.1", port: int = 0) -> None:
        self.fake = fake
        self._host = host
        self._requested_port = port
        self._httpd: _FakeHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self._server().server_address[1]

    @property
    def base_url(self) -> str:
        """``http://127.0.0.1:<ephemeral port>`` (no trailing slash)."""
        return f"http://{self._host}:{self.port}"

    @property
    def requests(self) -> list[dict[str, Any]]:
        """The fake's request log."""
        return self.fake.requests

    def start(self) -> "FakeServer":
        httpd = _FakeHTTPServer((self._host, self._requested_port), _FakeRequestHandler)
        httpd.fake = self.fake
        self._httpd = httpd
        self.fake.server = self
        # A short poll interval keeps ``shutdown()`` (and therefore every test's
        # teardown) in the millisecond range instead of the 0.5 s default.
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.01},
            name="fake-server",
            daemon=True,
        )
        self._thread.start()
        return self

    def close(self) -> None:
        httpd, thread = self._httpd, self._thread
        self._httpd = None
        self._thread = None
        if self.fake.server is self:
            self.fake.server = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if thread is not None:
            thread.join(timeout=5)

    def _server(self) -> _FakeHTTPServer:
        if self._httpd is None:
            raise RuntimeError("FakeServer is not running; use it as a context manager or call start()")
        return self._httpd

    def __enter__(self) -> "FakeServer":
        return self.start()

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


@contextmanager
def fake_env(
    *,
    spotify: Fake | None = None,
    lastfm: Fake | None = None,
    google: Fake | None = None,
    monkeypatch: Any | None = None,
) -> Iterator[dict[str, str]]:
    """Serve the given fakes and yield the client env vars from spec §6.

    Fakes that are already served (``with FakeServer(fake)`` around the block) are
    reused; the servers started here are closed on exit. When ``monkeypatch`` is
    given the variables are also set in the process environment.
    """
    started: list[FakeServer] = []

    def ensure(fake: Fake) -> Fake:
        if fake.server is None:
            server = FakeServer(fake).start()
            started.append(server)
        return fake

    env: dict[str, str] = {}
    try:
        if spotify is not None:
            ensure(spotify)
            env["MUSICBRIDGE_SPOTIFY_API_BASE"] = spotify_api_base(spotify)
            env["MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE"] = spotify.base_url
        if lastfm is not None:
            ensure(lastfm)
            env["MUSICBRIDGE_LASTFM_BASE"] = f"{lastfm.base_url}/2.0/"
        if google is not None:
            ensure(google)
            env["MUSICBRIDGE_GOOGLE_DEVICE_URL"] = f"{google.base_url}/device/code"
            env["MUSICBRIDGE_GOOGLE_TOKEN_URL"] = f"{google.base_url}/token"
        if monkeypatch is not None:
            for key, value in env.items():
                monkeypatch.setenv(key, value)
        yield env
    finally:
        for server in started:
            server.close()


def spotify_api_base(fake: Fake) -> str:
    """The ``/v1`` base URL of a Spotify fake (prefix is per-instance)."""
    prefix = getattr(fake, "prefix", "/v1")
    return f"{fake.base_url}{prefix}"
