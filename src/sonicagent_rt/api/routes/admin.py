"""Operator sign-in for the Voice Studio: check and reveal the service API key.

Hugging Face stores Space secrets write-only, so an operator who has lost
``SONIC_API_KEY`` cannot read it back from the Space settings. This router lets
the operator sign in with a *separate* secret, ``SONIC_ADMIN_PASSWORD``, and
reveal the key that the running service actually uses.

Safeguards:

* Off unless ``SONIC_ADMIN_PASSWORD`` is set to at least 16 characters. When it
  is off every admin route answers 404, as if it did not exist.
* The password is compared in constant time. Failed sign-ins are rate limited
  per client and globally, with a lockout.
* A successful sign-in creates a short-lived session (default 10 minutes) held
  in memory only. The browser gets it as an ``HttpOnly``, ``Secure``,
  ``SameSite=Strict`` cookie scoped to ``/admin``; JavaScript never sees it.
* Cross-site and cross-origin requests are refused.
* The key is returned only by an explicit reveal request, with ``no-store``.
  Sign-ins, failures and reveals are logged without any secret.
"""

from __future__ import annotations

from collections import defaultdict, deque
import hashlib
import hmac
import logging
import os
import secrets
from threading import Lock
import time
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from sonicagent_rt.auth.service_token import _INSECURE_API_KEYS

logger = logging.getLogger("sonicagent.admin")
router = APIRouter(prefix="/admin", tags=["admin"], include_in_schema=False)

COOKIE = "sonic_admin"
# Inside the Hugging Face page the Space runs in a cross-site iframe, where
# browsers drop or withhold its cookies. The page therefore also keeps the
# session token in memory and sends it in this header. A custom header cannot
# be sent cross-site without a CORS preflight, which this app never allows.
HEADER = "X-Sonic-Admin-Session"
MIN_PASSWORD_CHARS = 16
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _password() -> str:
    return os.environ.get("SONIC_ADMIN_PASSWORD", "").strip()


def admin_enabled() -> bool:
    return len(_password()) >= MIN_PASSWORD_CHARS


def _session_ttl() -> int:
    try:
        return max(60, min(int(os.environ.get("SONIC_ADMIN_SESSION_SEC", "600")), 3600))
    except ValueError:
        return 600


class SignInLimiter:
    """At most 5 failed sign-ins per client and 20 overall per 15 minutes."""

    def __init__(self, per_client: int = 5, overall: int = 20, window: float = 900.0):
        self.per_client = per_client
        self.overall = overall
        self.window = window
        self.failures: dict[str, deque[float]] = defaultdict(deque)
        self.all_failures: deque[float] = deque()
        self.lock = Lock()

    def _trim(self, bucket: deque[float], now: float) -> None:
        while bucket and now - bucket[0] >= self.window:
            bucket.popleft()

    def check(self, client: str) -> None:
        with self.lock:
            now = time.monotonic()
            bucket = self.failures[client]
            self._trim(bucket, now)
            self._trim(self.all_failures, now)
            if len(bucket) >= self.per_client or len(self.all_failures) >= self.overall:
                raise HTTPException(
                    429,
                    "Too many failed sign-ins. Try again in 15 minutes.",
                    headers={"Retry-After": str(int(self.window))},
                )

    def fail(self, client: str) -> None:
        with self.lock:
            now = time.monotonic()
            self.failures[client].append(now)
            self.all_failures.append(now)

    def reset(self) -> None:
        with self.lock:
            self.failures.clear()
            self.all_failures.clear()


class Sessions:
    """In-memory admin sessions; a restart signs everyone out."""

    def __init__(self) -> None:
        self._sessions: dict[str, float] = {}
        self.lock = Lock()

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def create(self, ttl: int) -> str:
        token = secrets.token_urlsafe(32)
        with self.lock:
            now = time.monotonic()
            self._sessions = {k: v for k, v in self._sessions.items() if v > now}
            self._sessions[self._digest(token)] = now + ttl
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        with self.lock:
            expires = self._sessions.get(self._digest(token))
            return expires is not None and expires > time.monotonic()

    def drop(self, token: str | None) -> None:
        if token:
            with self.lock:
                self._sessions.pop(self._digest(token), None)

    def clear(self) -> None:
        with self.lock:
            self._sessions.clear()


limiter = SignInLimiter()
sessions = Sessions()


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _guard(request: Request) -> None:
    if not admin_enabled():
        raise HTTPException(404, "Not Found")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Cross-site requests are refused")
    origin = request.headers.get("origin")
    if origin:
        parsed = urlparse(origin)
        if parsed.scheme not in {"http", "https"} or parsed.netloc != request.headers.get("host"):
            raise HTTPException(403, "Cross-origin requests are refused")


def _session_token(request: Request) -> str | None:
    return request.headers.get(HEADER) or request.cookies.get(COOKIE)


def _require_session(request: Request) -> None:
    _guard(request)
    if not sessions.valid(_session_token(request)):
        raise HTTPException(401, "Sign in as admin first", headers=NO_STORE)


def _secure_cookie(request: Request) -> bool:
    # Hugging Face terminates TLS in front of the Space and forwards the scheme.
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = (request.url.hostname or "").lower()
    return proto == "https" or host not in {"localhost", "127.0.0.1", "testserver"}


def key_status(api_key: str, strong_required: bool) -> dict[str, object]:
    """Whether the configured key can authenticate at all, without the key."""
    minimum = 24 if strong_required else 16
    key = api_key.strip()
    problems = []
    if not key:
        problems.append("SONIC_API_KEY is not set")
    else:
        if len(key) < minimum:
            problems.append(f"shorter than the {minimum}-character minimum for this deployment")
        if " " in key:
            problems.append("contains a space")
        if key.lower() in _INSECURE_API_KEYS:
            problems.append("is a known placeholder value")
    return {
        "configured": bool(key),
        "length": len(key),
        "minimum_length": minimum,
        "usable": not problems,
        "problems": problems,
    }


class SignIn(BaseModel):
    password: str


@router.get("/status")
async def admin_status(request: Request) -> JSONResponse:
    _guard(request)
    signed_in = sessions.valid(_session_token(request))
    body: dict[str, object] = {"enabled": True, "signed_in": signed_in}
    if signed_in:
        settings = request.app.state.settings
        body["api_key"] = key_status(settings.api_key, settings.requires_strong_api_key())
    return JSONResponse(body, headers=NO_STORE)


@router.post("/login")
async def admin_login(request: Request, body: SignIn) -> JSONResponse:
    _guard(request)
    client = _client(request)
    limiter.check(client)
    presented = hashlib.sha256(body.password.encode("utf-8")).digest()
    expected = hashlib.sha256(_password().encode("utf-8")).digest()
    if not hmac.compare_digest(presented, expected):
        limiter.fail(client)
        logger.warning("admin sign-in failed client=%s", client)
        raise HTTPException(401, "Wrong admin password", headers=NO_STORE)
    ttl = _session_ttl()
    token = sessions.create(ttl)
    logger.info("admin signed in client=%s ttl=%ss", client, ttl)
    response = JSONResponse({"signed_in": True, "expires_in": ttl, "session": token}, headers=NO_STORE)
    response.set_cookie(
        COOKIE,
        token,
        max_age=ttl,
        path="/admin",
        httponly=True,
        secure=_secure_cookie(request),
        samesite="strict",
    )
    return response


@router.post("/logout")
async def admin_logout(request: Request) -> JSONResponse:
    _guard(request)
    sessions.drop(request.headers.get(HEADER))
    sessions.drop(request.cookies.get(COOKIE))
    response = JSONResponse({"signed_in": False}, headers=NO_STORE)
    response.delete_cookie(COOKIE, path="/admin")
    return response


@router.post("/api-key/reveal")
async def reveal_api_key(request: Request) -> JSONResponse:
    _require_session(request)
    settings = request.app.state.settings
    logger.info("admin revealed the service API key client=%s", _client(request))
    return JSONResponse(
        {
            "api_key": settings.api_key.strip(),
            "status": key_status(settings.api_key, settings.requires_strong_api_key()),
        },
        headers=NO_STORE,
    )
