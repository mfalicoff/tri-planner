"""Signing in with the athlete's own identity provider (OpenID Connect): Authelia, Authentik, Pocket ID, Google…

Off unless the server's environment sets it up (`from_env`). One instance is one athlete's plan: everyone on the list
opens the same one, and an account at the provider is not enough. Who gets in is decided by `Config.allows`, from an ID
token `Provider._claims` has checked.

The flow is the authorization code flow with PKCE. Authlib builds the authorization address, redeems the code and
checks the ID token's claims; joserfc (Authlib's own JOSE library) checks its signature against the keys the provider
publishes. What this module adds is where requests may go (`_Limits`), and what ties an answer to the browser that
asked: a random cookie naming a pending sign-in kept in memory, used once and gone after `PENDING_LIFETIME`.

Nothing from the provider is stored. The log has the reason a sign-in failed, never a code, a token or who it was.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import requests
from authlib.integrations.base_client import OAuthError
from authlib.integrations.requests_client import OAuth2Session
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet
from joserfc.jws import JWSRegistry
from requests.adapters import HTTPAdapter

log = logging.getLogger(__name__)

PREFIX = "TRI_PLANNER_OIDC_"
PUBLIC_URL_ENV = "TRI_PLANNER_PUBLIC_URL"
PASSWORD_ENV = "TRI_PLANNER_PASSWORD_SIGN_IN"
START = "/sign-in/sso"
CALLBACK = "/sign-in/sso/callback"
# Google's ID tokens may leave https:// off its issuer (its OpenID Connect documentation). Nobody else's may.
GOOGLE = "https://accounts.google.com"
LOOPBACK = ("localhost", "127.0.0.1", "::1")

# Signatures made with a private key only the provider has. Never "none", nor HS256 and the like, whose key is shared.
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA")
CLOCK_SKEW = 60  # seconds the provider's clock may differ from this server's
PENDING_LIFETIME = 600  # seconds to sign in at the provider
MAX_PENDING = 1000  # anyone can start a sign-in, so the oldest goes when there are more
DISCOVERY_LIFETIME = 3600  # seconds the provider's configuration is kept; its keys are read at every sign-in
RETRY_AFTER = 10  # seconds before asking a provider that didn't answer again
TIMEOUT = 5  # seconds to connect, and between two parts of an answer
MAX_SECONDS = 10  # for a whole answer
MAX_BYTES = 256 * 1024

# OAuth's own error codes (RFC 6749, 5.2), safe to log: they tell a wrong client secret from a wrong redirect address.
KNOWN_ERRORS = ("invalid_request", "invalid_client", "invalid_grant", "unauthorized_client", "unsupported_grant_type")


class ConfigError(ValueError):
    """The server's settings don't add up. The message names the variable, never its value."""


class SignInFailed(Exception):
    """Nobody is signed in; the message is for the sign-in page."""


@dataclass(frozen=True)
class Config:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    public_url: str
    name: str
    subjects: frozenset[str]
    emails: frozenset[str]

    @property
    def redirect_uri(self) -> str:
        return self.public_url + CALLBACK

    @property
    def token_issuers(self) -> list[str]:
        """What an ID token may name as its issuer: the configured one, to the letter."""
        return [GOOGLE, "accounts.google.com"] if self.issuer == GOOGLE else [self.issuer]

    @property
    def https(self) -> bool:
        return self.public_url.startswith("https://")

    def allows(self, claims: Mapping) -> bool:
        """Whether this identity may open the plan: its ID is listed, or its email address is and the provider says
        it is verified (`true` itself, not a word for it). `claims` are a checked ID token's."""
        if claims.get("sub") in self.subjects:
            return True
        email = claims.get("email")
        return (
            claims.get("email_verified") is True
            and isinstance(email, str)
            and email.isascii()  # so that lower() can't turn another letter into a listed one
            and email.lower() in self.emails
        )

    def fingerprint(self) -> str:
        """Ties a session to the provider and the list it was let in by, so changing either ends it."""
        who = [self.issuer, self.client_id, sorted(self.subjects), sorted(self.emails)]
        return hashlib.sha256(json.dumps(who).encode()).hexdigest()[:16]


def from_env(env: Mapping[str, str] | None = None) -> Config | None:
    """The provider the server is set up with, or None when nothing about it is set. A setup that is incomplete or
    lists nobody is a `ConfigError`: the caller keeps it off and says why."""
    env = os.environ if env is None else env
    values = {k: v.strip() for k, v in env.items() if v.strip()}
    if not any(k.startswith(PREFIX) for k in values) and not password_off(env):
        return None

    def required(name: str) -> str:
        if name not in values:
            raise ConfigError(f"{name} is not set.")
        return values[name]

    issuer = required(PREFIX + "ISSUER")
    if not is_secure(issuer):
        raise ConfigError(f"{PREFIX}ISSUER must be an https:// address.")
    public_url = required(PUBLIC_URL_ENV).rstrip("/")
    if not is_secure(public_url) or urlsplit(public_url)[2:] != ("", "", ""):
        raise ConfigError(f"{PUBLIC_URL_ENV} must be an https:// address without a path.")
    client_id = required(PREFIX + "CLIENT_ID")
    secret_file = values.get(PREFIX + "CLIENT_SECRET_FILE")
    if PREFIX + "CLIENT_SECRET" not in values and secret_file:
        try:
            client_secret = Path(secret_file).read_text(encoding="utf-8").strip()
        except (OSError, ValueError) as e:
            raise ConfigError(f"{PREFIX}CLIENT_SECRET_FILE names a file that can't be read.") from e
        if not client_secret:
            raise ConfigError(f"{PREFIX}CLIENT_SECRET_FILE names an empty file.")
    else:
        client_secret = required(PREFIX + "CLIENT_SECRET")
    subjects = _listed(values.get(PREFIX + "ALLOWED_SUBJECTS", ""))
    emails = _listed(values.get(PREFIX + "ALLOWED_EMAILS", "").lower())
    if not subjects and not emails:
        raise ConfigError(f"nobody is listed in {PREFIX}ALLOWED_SUBJECTS or {PREFIX}ALLOWED_EMAILS.")
    name = values.get(PREFIX + "NAME") or urlsplit(issuer).hostname or issuer
    return Config(issuer, client_id, client_secret, public_url, name, subjects, emails)


def password_off(env: Mapping[str, str] | None = None) -> bool:
    """Whether the server asks for password sign-in to be off. It is only while the provider is properly set up."""
    env = os.environ if env is None else env
    return env.get(PASSWORD_ENV, "").strip().lower() in ("0", "false", "no", "off")


def _listed(value: str) -> frozenset[str]:
    return frozenset(item.strip() for item in value.split(",") if item.strip())


def is_secure(url: str) -> bool:
    """HTTPS, or plain HTTP that never leaves this machine (a provider under development)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if not parts.hostname or "@" in parts.netloc:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK)


class _Limits(HTTPAdapter):
    """Every request to the provider passes here: HTTPS only, no redirects, and an answer of limited size and time."""

    def send(self, request, stream=False, timeout=None, **kwargs):
        if not is_secure(request.url):
            raise requests.exceptions.InvalidURL("not an https:// address")
        response = super().send(request, stream=True, timeout=TIMEOUT, **kwargs)
        try:
            if response.is_redirect:
                raise requests.exceptions.TooManyRedirects("the provider redirects")
            deadline = time.monotonic() + MAX_SECONDS
            body = bytearray()
            while part := response.raw.read1(64 * 1024, decode_content=True):
                body += part
                if len(body) > MAX_BYTES or time.monotonic() > deadline:
                    raise requests.exceptions.ConnectionError("the answer is too long or too slow")
        finally:
            response.raw.close()
        response.raw = io.BytesIO(bytes(body))
        return response


@dataclass(frozen=True)
class _Pending:
    """A sign-in on its way through the provider."""

    state: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    nonce: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    next: str = "/"
    started: float = field(default_factory=time.time)


class Provider:
    def __init__(self, config: Config) -> None:
        self.config = config
        self._pending: dict[str, _Pending] = {}
        self._pending_lock = threading.Lock()
        self._discovery: dict = {}
        self._discovered = self._failed = float("-inf")
        self._discovery_lock = threading.Lock()

    def start(self, next_path: str) -> tuple[str, str]:
        """The provider's page to send the browser to, and the value of the cookie that ties the answer to it."""
        discovery = self._configuration()
        pending = _Pending(next=next_path)
        with self._client() as client:
            url, _ = client.create_authorization_url(
                discovery["authorization_endpoint"],
                state=pending.state,
                nonce=pending.nonce,
                code_verifier=pending.verifier,
            )
        browser = secrets.token_urlsafe(32)
        with self._pending_lock:
            while len(self._pending) >= MAX_PENDING:
                del self._pending[next(iter(self._pending))]
            self._pending[browser] = pending
        return url, browser

    def finish(self, browser: str, answer: Mapping[str, str]) -> str:
        """The page to go to, now that the provider's answer proved who this is and they are on the list. Anything
        else is `SignInFailed`."""
        name = self.config.name
        with self._pending_lock:
            pending = self._pending.pop(browser, None)  # used once, whatever comes of it
        if (
            pending is None
            or time.time() - pending.started > PENDING_LIFETIME
            or not secrets.compare_digest(answer.get("state", "").encode(), pending.state.encode())
        ):
            raise SignInFailed("This sign-in ran out, or was started in another browser. Try again.")
        if "error" in answer or not answer.get("code"):
            raise SignInFailed(f"{name} didn't sign you in. Try again.")
        try:
            claims = self._claims(answer["code"], pending)
        except SignInFailed:
            raise
        except Exception as e:  # noqa: BLE001 - whatever is wrong with the answer, nobody gets in on it
            log.warning("Single sign-on: the provider's answer was refused (%s).", _reason(e))
            raise SignInFailed(f"{name}'s answer couldn't be checked. The server's log has the reason.") from None
        if not self.config.allows(claims):
            log.warning("Single sign-on: an account that isn't on the list was refused.")
            verified = " An email address counts only once it is verified there." if self.config.emails else ""
            raise SignInFailed(
                f"That {name} account isn't on this instance's list. Its ID is {claims['sub'][:255]}.{verified}"
            )
        return pending.next

    def _claims(self, code: str, pending: _Pending) -> CodeIDToken:
        """Who signed in: the claims of the ID token the code is worth, once its signature, issuer, audience,
        authorized party, expiry and nonce are checked."""
        discovery = self._configuration()
        with self._client(discovery) as client:
            try:
                token = client.fetch_token(
                    discovery["token_endpoint"],
                    grant_type="authorization_code",
                    code=code,
                    code_verifier=pending.verifier,
                )
                # Read at every sign-in, so a key the provider replaced is never trusted, nor a new one refused.
                keys = client.get(discovery["jwks_uri"], withhold_token=True)
                keys.raise_for_status()
            except requests.exceptions.RequestException as e:
                raise self._unreachable(e) from None
        checked = jwt.decode(
            token["id_token"],
            KeySet.import_key_set(keys.json()),
            registry=JWSRegistry(algorithms=ALGORITHMS, strict_check_header=False),
        )
        claims = CodeIDToken(
            checked.claims,
            checked.header,
            options={
                "iss": {"essential": True, "values": self.config.token_issuers},
                "aud": {"essential": True, "value": self.config.client_id},
                "sub": {"essential": True},
                "exp": {"essential": True},
                "nonce": {"essential": True, "value": pending.nonce},
            },
            params={
                "nonce": pending.nonce,
                "client_id": self.config.client_id,
                "access_token": token.get("access_token"),
            },
        )
        claims.validate(leeway=CLOCK_SKEW)
        return claims

    def _configuration(self) -> dict:
        """The provider's own description of its addresses (OpenID Connect Discovery), read when first needed."""
        with self._discovery_lock:
            now = time.time()
            if now - self._discovered < DISCOVERY_LIFETIME:
                return self._discovery
            if now - self._failed < RETRY_AFTER:
                raise SignInFailed(self._unreachable_message())
            self._failed = now  # until it has answered well
            try:
                with self._client() as client:
                    address = self.config.issuer.rstrip("/") + "/.well-known/openid-configuration"
                    response = client.get(address, withhold_token=True)
                    response.raise_for_status()
                    found = response.json()
                if found["issuer"] != self.config.issuer:
                    raise ConfigError("the provider's own issuer differs from TRI_PLANNER_OIDC_ISSUER")
                for endpoint in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                    if not is_secure(found[endpoint]):
                        raise ConfigError(f"the provider's {endpoint} is not an https:// address")
            except (requests.exceptions.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
                raise self._unreachable(e) from None
            self._discovery, self._discovered, self._failed = found, now, float("-inf")
            return found

    def _client(self, discovery: Mapping | None = None) -> OAuth2Session:
        methods = (discovery or {}).get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        client = OAuth2Session(
            self.config.client_id,
            self.config.client_secret,
            token_endpoint_auth_method=(
                "client_secret_basic" if "client_secret_basic" in methods else "client_secret_post"
            ),
            # The email address is asked for only when addresses are listed.
            scope="openid email" if self.config.emails else "openid",
            redirect_uri=self.config.redirect_uri,
            code_challenge_method="S256",
        )
        client.mount("https://", _Limits())
        client.mount("http://", _Limits())
        return client

    def _unreachable(self, e: Exception) -> SignInFailed:
        log.warning("Single sign-on: the provider can't be used (%s).", _reason(e))
        return SignInFailed(self._unreachable_message())

    def _unreachable_message(self) -> str:
        return f"{self.config.name} can't be reached right now. Try again in a few minutes."


def _reason(e: Exception) -> str:
    """What went wrong, for the log. Other exceptions' messages can carry an address, a token or a claim's value."""
    if isinstance(e, ConfigError):
        return str(e)
    if isinstance(e, OAuthError) and e.error in KNOWN_ERRORS:
        return e.error
    if isinstance(e, JoseError):
        return f"{type(e).__name__} {getattr(e, 'claim', '')}".strip()
    if isinstance(e, requests.exceptions.HTTPError) and e.response is not None:
        return f"HTTP {e.response.status_code}"
    return type(e).__name__
