"""Signing a test client in, with a synthetic password."""

from fastapi.testclient import TestClient

PASSWORD = "synthetic test password"


def sign_in(client: TestClient) -> TestClient:
    client.app.state.auth.failure_delay = 0
    client.app.state.auth.set_password(PASSWORD)
    r = client.post("/sign-in", data={"password": PASSWORD}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return client
