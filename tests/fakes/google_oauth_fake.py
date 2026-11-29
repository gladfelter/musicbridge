"""Google OAuth 2.0 device-flow fake (RFC 8628 + Google's JSON shapes, spec §5).

``POST /device/code`` issues a deterministic device code; ``POST /token`` walks a
scripted progression per device code so the client's polling state machine can be
driven without waiting on real approvals::

    fake.script(pending=2, slow_down=1, outcome="success")

Modelled on RFC 8628 §3.2/§3.4 (``authorization_pending``, ``slow_down``,
``access_denied``, ``expired_token``) and Google's device-flow documentation
(``verification_url``, form-encoded ``client_id``/``client_secret``). Token poll
failures return HTTP 400 with an ``error`` code; a bad client answers 401
``invalid_client``.
"""

from __future__ import annotations

import string
from typing import Any

from .server import Fake, FakeResponse, json_response

__all__ = ["GoogleOAuthFake"]

DEVICE_PATH = "/device/code"
TOKEN_PATH = "/token"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
DEFAULT_SCOPE = "https://www.googleapis.com/auth/youtube"
_OUTCOMES = ("success", "access_denied", "expired_token")


def _user_code(sequence: int) -> str:
    """Deterministic ``ABCD-EFGH`` style code (A-Z walk, wrapped)."""
    letters = string.ascii_uppercase
    start = (sequence - 1) * 8
    chars = [letters[(start + offset) % 26] for offset in range(8)]
    return "".join(chars[:4]) + "-" + "".join(chars[4:])


class GoogleOAuthFake(Fake):
    """Loopback device-flow endpoint pair with scriptable polling."""

    def __init__(
        self,
        *,
        client_id: str = "demo-google-client-id",
        client_secret: str = "demo-google-client-secret",
        interval: int = 1,
        expires_in: int = 1800,
        access_token_extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.client_id = client_id
        self.client_secret = client_secret
        self.interval = interval
        self.expires_in = expires_in
        self.access_token_extra = dict(access_token_extra or {})
        self._script: dict[str, Any] = {"pending": 1, "slow_down": 0, "outcome": "success"}
        self._device_codes: dict[str, dict[str, Any]] = {}
        self._refresh_tokens: set[str] = set()
        self._device_seq = 0
        self._access_seq = 0
        self._refresh_seq = 0

    # ------------------------------------------------------------------ #
    # Scripting
    # ------------------------------------------------------------------ #
    def script(
        self, *, pending: int = 0, slow_down: int = 0, outcome: str = "success"
    ) -> None:
        """Set the progression applied to device codes issued from now on."""
        if outcome not in _OUTCOMES:
            raise ValueError(f"outcome must be one of {_OUTCOMES}, got {outcome!r}")
        self._script = {"pending": pending, "slow_down": slow_down, "outcome": outcome}

    @property
    def poll_count(self) -> int:
        """How many device-code polls were served."""
        return sum(
            1
            for request in self.requests
            if request["path"].rstrip("/") == TOKEN_PATH
            and (request["form"] or {}).get("grant_type") == DEVICE_GRANT
        )

    # ------------------------------------------------------------------ #
    # Routing
    # ------------------------------------------------------------------ #
    def route(self, request: dict[str, Any]) -> FakeResponse:
        path = request["path"].rstrip("/") or "/"
        form = dict(request["form"] or {})
        if path == DEVICE_PATH:
            return self._device_code(form)
        if path == TOKEN_PATH:
            return self._token(form)
        return json_response({"error": "not_found"}, status=404)

    def _device_code(self, form: dict[str, str]) -> FakeResponse:
        client_id = form.get("client_id") or ""
        if client_id != self.client_id:
            return json_response({"error": "invalid_client"}, status=400)
        self._device_seq += 1
        device_code = f"dev-{self._device_seq}"
        self._device_codes[device_code] = {
            "pending": self._script["pending"],
            "slow_down": self._script["slow_down"],
            "outcome": self._script["outcome"],
            "device_code": device_code,
            "user_code": _user_code(self._device_seq),
            "scope": form.get("scope") or DEFAULT_SCOPE,
        }
        state = self._device_codes[device_code]
        return json_response(
            {
                "device_code": state["device_code"],
                "user_code": state["user_code"],
                "verification_url": "https://www.google.com/device",
                "expires_in": self.expires_in,
                "interval": self.interval,
            }
        )

    def _token(self, form: dict[str, str]) -> FakeResponse:
        if form.get("client_id") != self.client_id or form.get("client_secret") != self.client_secret:
            return json_response({"error": "invalid_client"}, status=401)
        grant = form.get("grant_type")
        if grant == DEVICE_GRANT:
            return self._device_poll(form)
        if grant == "refresh_token":
            return self._refresh(form)
        return json_response({"error": "unsupported_grant_type"}, status=400)

    def _device_poll(self, form: dict[str, str]) -> FakeResponse:
        device_code = form.get("device_code") or ""
        state = self._device_codes.get(device_code)
        if state is None:
            return json_response({"error": "expired_token"}, status=400)
        if state["pending"] > 0:
            state["pending"] -= 1
            return json_response({"error": "authorization_pending"}, status=400)
        if state["slow_down"] > 0:
            state["slow_down"] -= 1
            return json_response({"error": "slow_down"}, status=400)
        if state["outcome"] != "success":
            return json_response({"error": state["outcome"]}, status=400)
        return self._token_payload(state["scope"])

    def _refresh(self, form: dict[str, str]) -> FakeResponse:
        if form.get("refresh_token") not in self._refresh_tokens:
            return json_response({"error": "invalid_grant"}, status=400)
        return self._token_payload(DEFAULT_SCOPE, include_refresh=False)

    def _token_payload(self, scope: str, *, include_refresh: bool = True) -> FakeResponse:
        self._access_seq += 1
        payload: dict[str, Any] = {
            "access_token": f"goog-access-{self._access_seq}",
            "expires_in": 3599,
            "scope": scope,
            "token_type": "Bearer",
        }
        if include_refresh:
            self._refresh_seq += 1
            refresh = f"goog-refresh-{self._refresh_seq}"
            self._refresh_tokens.add(refresh)
            payload["refresh_token"] = refresh
        payload.update(self.access_token_extra)
        return json_response(payload)
