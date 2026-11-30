"""A read-only Google Sheets client.

The credentials ask only for the read-only Sheets scope. They come from one
of two kinds of file:
  - a service account key: a robot account the sheet is shared with
  - an OAuth desktop client: the agent reads as the person who logged in once
    with scripts/google_login.py (for organisations that block service account keys)
"""

import json
from pathlib import Path

from google.oauth2 import credentials as user_credentials
from google.oauth2 import service_account
from googleapiclient.discovery import build

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"


def token_path(credentials_file: str) -> Path:
    """Where a person's saved Google login lives: next to the client file, "-token" added."""
    path = Path(credentials_file)
    return path.with_name(f"{path.stem}-token.json")


def google_credentials(credentials_file: str):
    """Read-only Google credentials from a service account key or an OAuth desktop client file."""
    with open(credentials_file, encoding="utf-8") as f:
        content = json.load(f)

    if content.get("type") == "service_account":
        return service_account.Credentials.from_service_account_info(content, scopes=[SHEETS_SCOPE])

    if "installed" in content:
        saved = token_path(credentials_file)
        if not saved.exists():
            raise ValueError(f"No saved Google login at {saved}. Run scripts/google_login.py once to log in.")
        return user_credentials.Credentials.from_authorized_user_file(str(saved), scopes=[SHEETS_SCOPE])

    raise ValueError(f"{credentials_file} is neither a service account key nor an OAuth desktop client file.")


def build_service(credentials_file: str):
    """A Google Sheets client that can only read."""
    return build("sheets", "v4", credentials=google_credentials(credentials_file), cache_discovery=False)
