"""An OpenID Connect provider in the test process, on a loopback port, with keys made there. It checks what a real one
checks (client, redirect address, PKCE, a code used once), and a test changes any part of its answers."""

import base64
import hashlib
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from joserfc import jwt
from joserfc.jwk import RSAKey

CLIENT_ID = "tri-planner"
CLIENT_SECRET = "synthetic-client-secret"
SUBJECT = "athlete-0001"
EMAIL = "athlete@example.com"


def new_key(kid: str) -> RSAKey:
    return RSAKey.generate_key(2048, {"kid": kid, "use": "sig"})


class FakeProvider:
    def __init__(self) -> None:
        self.key = new_key("one")
        self.published = [self.key]
        self.claims: dict = {}  # over the right ones; None leaves a claim out
        self.discovery: dict = {}  # over the right ones
        self.sign = lambda claims: jwt.encode({"alg": "RS256", "kid": self.key.kid}, claims, self.key)
        self.answers: dict = {}  # path: (status, headers, body) instead of the right answer
        self.requests: list[str] = []
        self.codes: dict[str, dict] = {}
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                provider._answer(self, {})

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                provider._answer(self, {k: v[0] for k, v in parse_qs(body).items()})

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.thread.is_alive():
            self.server.shutdown()
            self.server.server_close()
            self.thread.join()

    def env(self, **changes: str) -> dict[str, str]:
        return {
            "TRI_PLANNER_OIDC_ISSUER": self.issuer,
            "TRI_PLANNER_OIDC_CLIENT_ID": CLIENT_ID,
            "TRI_PLANNER_OIDC_CLIENT_SECRET": CLIENT_SECRET,
            "TRI_PLANNER_OIDC_NAME": "Fake ID",
            "TRI_PLANNER_OIDC_ALLOWED_SUBJECTS": SUBJECT,
            "TRI_PLANNER_PUBLIC_URL": "https://tri.example.com",
            **{f"TRI_PLANNER_{k}": v for k, v in changes.items()},
        }

    def authorize(self, location: str) -> dict[str, str]:
        """The athlete signs in at the address the app sent the browser to: what comes back in the callback."""
        asked = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        assert location.startswith(f"{self.issuer}/authorize?")
        assert asked["response_type"] == "code" and asked["client_id"] == CLIENT_ID
        assert asked["code_challenge_method"] == "S256" and len(asked["code_challenge"]) == 43
        code = secrets.token_urlsafe(16)
        self.codes[code] = asked
        return {"code": code, "state": asked["state"]}

    def _answer(self, request: BaseHTTPRequestHandler, form: dict[str, str]) -> None:
        path = request.path
        self.requests.append(path)
        if path in self.answers:
            status, headers, body = self.answers[path]
        else:
            status, headers = 200, {}
            if path == "/.well-known/openid-configuration":
                body = {
                    "issuer": self.issuer,
                    "authorization_endpoint": f"{self.issuer}/authorize",
                    "token_endpoint": f"{self.issuer}/token",
                    "jwks_uri": f"{self.issuer}/jwks",
                    **self.discovery,
                }
            elif path == "/jwks":
                body = {"keys": [k.as_dict(private=False) for k in self.published]}
            elif path.startswith("/authorize?"):  # a browser: signed in already, straight back to the app
                answer = self.authorize(self.issuer + path)
                back = f"{self.codes[answer['code']]['redirect_uri']}?{urlencode(answer)}"
                status, headers, body = 302, {"Location": back}, {}
            elif path == "/token":
                status, body = self._token(request, form)
            else:
                status, body = 404, {}
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        request.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(data)), **headers}.items():
            request.send_header(name, value)
        request.end_headers()
        try:
            request.wfile.write(data)
        except OSError:
            pass  # the app hung up on an answer that is too long

    def _token(self, request: BaseHTTPRequestHandler, form: dict[str, str]) -> tuple[int, dict]:
        basic = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        posted = form.get("client_id") == CLIENT_ID and form.get("client_secret") == CLIENT_SECRET
        if request.headers.get("Authorization") != basic and not posted:
            return 401, {"error": "invalid_client"}
        asked = self.codes.pop(form.get("code", ""), None)
        digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if (
            asked is None
            or form["grant_type"] != "authorization_code"
            or form["redirect_uri"] != asked["redirect_uri"]
            or challenge != asked["code_challenge"]
        ):
            return 400, {"error": "invalid_grant"}
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "sub": SUBJECT,
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 300,
            "nonce": asked["nonce"],
            **self.claims,
        }
        claims = {k: v for k, v in claims.items() if v is not None}
        return 200, {"access_token": "synthetic-access", "token_type": "Bearer", "id_token": self.sign(claims)}
