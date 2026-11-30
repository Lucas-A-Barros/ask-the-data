import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from askdata.sources.google_auth import SHEETS_SCOPE, google_credentials, token_path

OAUTH_CLIENT = {"installed": {"client_id": "abc.apps.googleusercontent.com", "client_secret": "shh",
                              "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                              "token_uri": "https://oauth2.googleapis.com/token",
                              "redirect_uris": ["http://localhost"]}}


def _write(path: Path, content: dict) -> str:
    path.write_text(json.dumps(content), encoding="utf-8")
    return str(path)


def test_the_token_sits_next_to_the_client_file():
    assert token_path("C:/secrets/google-client.json") == Path("C:/secrets/google-client-token.json")


def test_an_oauth_client_without_a_saved_login_says_how_to_log_in(tmp_path):
    client = _write(tmp_path / "google-client.json", OAUTH_CLIENT)
    with pytest.raises(ValueError, match="scripts/google_login.py"):
        google_credentials(client)


def test_an_oauth_client_with_a_saved_login_is_used(tmp_path):
    client = _write(tmp_path / "google-client.json", OAUTH_CLIENT)
    _write(tmp_path / "google-client-token.json", {
        "token": "t", "refresh_token": "r", "client_id": "abc.apps.googleusercontent.com",
        "client_secret": "shh", "token_uri": "https://oauth2.googleapis.com/token", "scopes": [SHEETS_SCOPE]})
    credentials = google_credentials(client)
    assert credentials.refresh_token == "r"
    assert credentials.scopes == [SHEETS_SCOPE]


def test_a_service_account_file_still_works(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    account = _write(tmp_path / "robot.json", {
        "type": "service_account", "client_email": "robot@example.iam.gserviceaccount.com",
        "private_key": pem, "private_key_id": "1", "token_uri": "https://oauth2.googleapis.com/token"})
    credentials = google_credentials(account)
    assert credentials.service_account_email == "robot@example.iam.gserviceaccount.com"


def test_an_unknown_file_is_refused(tmp_path):
    other = _write(tmp_path / "other.json", {"hello": "world"})
    with pytest.raises(ValueError, match="neither"):
        google_credentials(other)
