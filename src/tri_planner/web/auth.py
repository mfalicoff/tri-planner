"""Sign-in: one password per instance, a signed 30-day session cookie, and cross-site request protection.

Every page, form and API call needs a session, except the paths in ``Auth.open_prefixes``: ``/healthz``,
the sign-in page and its stylesheet, and endpoints that check their own token (the Health Auto Export
endpoint registers itself there). Until a password exists, the first-run setup is open too
(``Auth.open_until_password``), since its last step sets the password, and every other page leads
to it. Instead of the password, the app can trust a reverse proxy's
authenticated-user header (``TRI_PLANNER_TRUSTED_USER_HEADER``), for people who already put an
identity proxy in front of their services. Or the athlete signs in with their own identity provider
(`oidc`, off unless the server sets it up), whose sessions end when the list of who may sign in changes.

The password is stored as an Argon2 hash in the database. The key that signs session cookies is a
secret, so it lives in a file: ``TRI_PLANNER_SESSION_KEY_FILE``, or ``session.key`` next to the
database, created on first start.

``tri-planner set-password`` sets the password from the command line. The routes and sessions of `oidc.py` are here.
"""

from __future__ import annotations

import asyncio
import getpass
import hashlib
import logging
import os
import secrets
import sys
from datetime import timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeTimedSerializer

from ..storage.store import Store, default_db_path
from . import oidc

log = logging.getLogger(__name__)

COOKIE = "tri_planner_session"
SSO_COOKIE = "tri_planner_sso"  # ties the identity provider's answer to the browser that asked
SESSION_LIFETIME = timedelta(days=30)
MIN_PASSWORD_LENGTH = 12
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
WRONG_PASSWORD = "That password isn't right."
NO_PASSWORD = (
    "No password is set yet. Set one on the last step of the setup, or run tri-planner set-password on the server."
)
NO_PASSWORD_NO_SETUP = "No password is set yet. Run tri-planner set-password on the server to set one."
SETUP = "/setup"
PASSWORD_OFF = "Password sign-in is off on this server."


class Auth:
    def __init__(
        self,
        store: Store,
        key: bytes,
        trusted_user_header: str | None = None,
        sso: oidc.Provider | None = None,
        sso_problem: str | None = None,
    ) -> None:
        """``sso`` is the identity provider, when the server set one up properly; ``sso_problem`` why it isn't."""
        self.store = store
        self.hasher = PasswordHasher()
        self.signer = URLSafeTimedSerializer(key, salt="tri-planner-session")
        self.trusted_user_header = (trusted_user_header or "").strip().lower() or None
        # Paths that need no session. Endpoints that check their own token add their prefix here.
        self.open_prefixes: list[str] = ["/healthz", "/sign-in", "/static/"]
        # Paths that need no session while no password is set: the first-run setup, which sets it.
        self.open_until_password: list[str] = [SETUP]
        self.sso = sso
        self.sso_problem = sso_problem
        # Password sign-in can only be off while there is another way in.
        self.password_on = sso is None or not oidc.password_off()
        # Seconds to wait after a wrong password, to slow down guessing.
        self.failure_delay = 1.0

    # The password

    def has_password(self) -> bool:
        return self.store.password_hash() is not None

    def needs_password(self) -> bool:
        """Whether the setup's last step asks for a password."""
        return self.password_on and not self.has_password()

    def set_password(self, password: str) -> None:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"The password needs at least {MIN_PASSWORD_LENGTH} characters.")
        self.store.save_password_hash(self.hasher.hash(password))

    def check_password(self, password: str) -> bool:
        stored = self.store.password_hash()
        if stored is None:
            return False
        try:
            self.hasher.verify(stored, password)
        except (VerificationError, InvalidHashError):
            return False
        if self.hasher.check_needs_rehash(stored):
            self.store.save_password_hash(self.hasher.hash(password))
        return True

    # Sessions

    def _fingerprint(self) -> str:
        # Ties a session to the current password, so changing the password signs every browser out.
        return hashlib.sha256((self.store.password_hash() or "").encode()).hexdigest()[:16]

    def session_cookie(self, by_sso: bool = False) -> str:
        data = {"p": self._fingerprint()}
        if by_sso and self.sso:
            data["sso"] = self.sso.config.fingerprint()
        return self.signer.dumps(data)

    def signed_in(self, request: Request) -> bool:
        if self.trusted_user_header and request.headers.get(self.trusted_user_header, "").strip():
            return True
        cookie = request.cookies.get(COOKIE)
        if not cookie:
            return False
        try:
            data = self.signer.loads(cookie, max_age=int(SESSION_LIFETIME.total_seconds()))
        except BadSignature:
            return False
        if not isinstance(data, dict) or not secrets.compare_digest(str(data.get("p", "")), self._fingerprint()):
            return False
        if "sso" in data:
            # Let in by the identity provider: only while it is set up, with the same list as then.
            return self.sso is not None and secrets.compare_digest(str(data["sso"]), self.sso.config.fingerprint())
        return self.password_on and self.has_password()

    def is_open(self, path: str) -> bool:
        if _under(path, self.open_prefixes):
            return True
        return _under(path, self.open_until_password) and self.setup_open()

    def setup_open(self) -> bool:
        """Whether anyone may run the first-run setup: until a password exists, on a server without an identity
        provider. With one, even one set up wrong, the setup waits for a sign-in like every other page."""
        return not self.has_password() and self.sso is None and self.sso_problem is None

    def start_session(self, request: Request, response: Response, by_sso: bool = False) -> Response:
        """Sign this browser in: after the right password, after setting the first one, or (``by_sso``) after the
        identity provider said who it is and they are on the list."""
        response.set_cookie(
            COOKIE,
            self.session_cookie(by_sso),
            max_age=int(SESSION_LIFETIME.total_seconds()),
            httponly=True,
            samesite="lax",
            secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
            or (by_sso and self.sso is not None and self.sso.config.https),
        )
        return response


def _under(path: str, prefixes: list[str]) -> bool:
    return any(path == p.rstrip("/") or path.startswith(p.rstrip("/") + "/") for p in prefixes)


def same_origin(request: Request) -> bool:
    """False for a state-changing request another site's page made a browser send.

    Browsers send ``Sec-Fetch-Site`` (all current ones) or at least ``Origin`` on cross-site form posts
    and fetches. A request with neither comes from a script or app, which can't carry a browser's
    session cookie.
    """
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin is None:
        return True
    host = request.headers.get("x-forwarded-host", "").split(",")[0].strip() or request.headers.get("host", "")
    return origin != "null" and urlsplit(origin).netloc.lower() == host.lower()


def safe_next(target: str | None) -> str:
    """Only a path on this site, so the sign-in page can't be used to send someone elsewhere."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


def install(app: FastAPI, auth: Auth, templates: Jinja2Templates) -> None:
    """Add the session check, the cross-site check and the sign-in routes."""
    app.state.auth = auth

    @app.middleware("http")
    async def require_session(request: Request, call_next) -> Response:
        if request.method not in SAFE_METHODS and not same_origin(request):
            return PlainTextResponse("Cross-site request refused.", status_code=403)
        path = request.url.path
        if auth.is_open(path) or auth.signed_in(request):
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Sign in first."}, status_code=401)
        if auth.setup_open():
            # A new instance: the setup chooses the password.
            return RedirectResponse(SETUP, status_code=303)
        target = path + (f"?{request.url.query}" if request.url.query else "")
        next_param = "" if target == "/" else f"?next={quote(target, safe='')}"
        return RedirectResponse(f"/sign-in{next_param}", status_code=303)

    def page(
        request: Request,
        next_path: str,
        error: str | None = None,
        status: int = 200,
        sso_error: str | None = None,
    ):
        response = templates.TemplateResponse(
            request,
            "sign_in.html",
            {
                "next": next_path,
                "error": error,
                "sso_error": sso_error,
                "sso_name": auth.sso.config.name if auth.sso else None,
                "sso_problem": auth.sso_problem,
                # Without a provider the password field always shows, as its error says how to set one.
                "password": auth.sso is None or (auth.password_on and auth.has_password()),
            },
            status_code=status,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    def no_password() -> str:
        return NO_PASSWORD if auth.setup_open() else NO_PASSWORD_NO_SETUP

    @app.get("/sign-in")
    def sign_in_page(request: Request, next: str | None = None):
        target = safe_next(next)
        if auth.signed_in(request):
            return RedirectResponse(target, status_code=303)
        return page(request, target, None if auth.has_password() or auth.sso else no_password())

    @app.post("/sign-in")
    async def sign_in(request: Request):
        form = await request.form()
        target = safe_next(str(form.get("next") or ""))
        password = str(form.get("password") or "")
        if not auth.password_on:
            return page(request, target, status=403, sso_error=PASSWORD_OFF)
        if not auth.has_password():
            return page(request, target, no_password(), status=409)
        if not auth.check_password(password):
            await asyncio.sleep(auth.failure_delay)
            return page(request, target, WRONG_PASSWORD, status=401)
        return auth.start_session(request, RedirectResponse(target, status_code=303))

    # A POST, so the cross-site check above keeps another site from starting a sign-in.
    @app.post(oidc.START)
    def sso_start(request: Request, next: Annotated[str, Form()] = "/"):
        target = safe_next(next)
        if auth.sso is None:
            return RedirectResponse("/sign-in", status_code=303)
        try:
            url, browser = auth.sso.start(target)
        except oidc.SignInFailed as e:
            return page(request, target, status=503, sso_error=str(e))
        response = RedirectResponse(url, status_code=303)
        response.headers["Cache-Control"] = "no-store"
        response.set_cookie(
            SSO_COOKIE,
            browser,
            max_age=oidc.PENDING_LIFETIME,
            path=oidc.START,
            httponly=True,
            samesite="lax",  # not strict: the provider sends the browser back from its own site
            secure=auth.sso.config.https,
        )
        return response

    @app.get(oidc.CALLBACK)
    def sso_callback(request: Request):
        if auth.sso is None:
            return RedirectResponse("/sign-in", status_code=303)
        try:
            target = auth.sso.finish(request.cookies.get(SSO_COOKIE, ""), request.query_params)
        except oidc.SignInFailed as e:
            response = page(request, "/", status=403, sso_error=str(e))
        else:
            response = auth.start_session(request, RedirectResponse(target, status_code=303), by_sso=True)
        response.delete_cookie(SSO_COOKIE, path=oidc.START)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"  # this address holds the provider's code
        return response

    @app.post("/sign-out")
    def sign_out() -> RedirectResponse:
        response = RedirectResponse("/sign-in", status_code=303)
        response.delete_cookie(COOKIE)
        return response


def sso_from_env() -> tuple[oidc.Provider | None, str | None]:
    """The identity provider the server is set up with, or why the one it names can't be used (single sign-on then
    stays off, and the password on). Asks nothing of the provider."""
    try:
        config = oidc.from_env()
    except oidc.ConfigError as e:
        log.warning("Single sign-on is off: %s", e)
        return None, str(e)
    return (oidc.Provider(config) if config else None), None


def session_key(db_path: str | Path) -> bytes:
    """The cookie-signing key: from ``TRI_PLANNER_SESSION_KEY_FILE``, else ``session.key`` next to the database."""
    configured = os.environ.get("TRI_PLANNER_SESSION_KEY_FILE")
    if configured:
        key = Path(configured).read_bytes().strip()
        if len(key) < 32:
            raise ValueError("The session key file needs at least 32 bytes.")
        return key
    if str(db_path) == ":memory:":
        return secrets.token_bytes(32)
    path = Path(db_path).parent / "session.key"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_bytes().strip()
    key = secrets.token_hex(32).encode()
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def set_password_command(argv: list[str]) -> int:
    """``tri-planner set-password [--stdin]``: set or change the password. Signs every browser out."""
    store = Store(default_db_path())
    auth = Auth(store, b"unused")
    if "--stdin" in argv:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("New password: ")
        if getpass.getpass("Again: ") != password:
            print("The passwords don't match.", file=sys.stderr)
            return 1
    try:
        auth.set_password(password)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        store.close()
    print("Password set. Every browser that was signed in has to sign in again.")
    if oidc.password_off():
        print(f"Password sign-in is off on this server. To use it, remove {oidc.PASSWORD_ENV} and restart the app.")
    return 0
