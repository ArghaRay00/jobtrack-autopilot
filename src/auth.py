"""Gmail OAuth bootstrap for jobtrack autopilot.

One-time setup:
  1. Create OAuth client at https://console.cloud.google.com/apis/credentials
     (type: Desktop app, scopes: gmail.readonly + gmail.modify for Drafts later)
  2. Download JSON → save at secrets/credentials.json
  3. Run: .venv/bin/python src/auth.py
     → browser opens, approve scopes, token.json written to secrets/

After that, get_service() returns an authenticated Gmail API client
that refreshes itself automatically.
"""
from __future__ import annotations

from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",  # needed for Drafts in Phase 3
]

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / "secrets"
CREDENTIALS = SECRETS / "credentials.json"
TOKEN = SECRETS / "token.json"


def load_creds() -> Credentials | None:
    if not TOKEN.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds.valid:
        return creds
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        TOKEN.write_text(creds.to_json())
        return creds
    return None


def run_oauth_flow() -> Credentials:
    if not CREDENTIALS.exists():
        raise SystemExit(
            f"Missing {CREDENTIALS}\n"
            "Download OAuth client JSON from Google Cloud Console and save it there."
        )
    SECRETS.mkdir(exist_ok=True)
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    TOKEN.write_text(creds.to_json())
    return creds


def get_service():
    creds = load_creds() or run_oauth_flow()
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


if __name__ == "__main__":
    run_oauth_flow()
    print(f"OK — token at {TOKEN}")
