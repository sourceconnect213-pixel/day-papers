"""Google Drive credentials for the GitHub Action.

Preferred: GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET + GOOGLE_REFRESH_TOKEN
  (or one GOOGLE_OAUTH_JSON = {"client_id": "...", "client_secret": "...", "refresh_token": "..."})
  (files are uploaded as YOU, so they use your own Drive storage).
Fallback:  GOOGLE_SERVICE_ACCOUNT_JSON (works for reading/creating folders, but
  Google does not give service accounts storage for uploads into a personal Drive).
"""
from __future__ import annotations

import json
import os

SCOPES = ["https://www.googleapis.com/auth/drive"]


def _separate_oauth() -> dict | None:
    keys = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN")
    vals = [os.environ.get(k, "").strip() for k in keys]
    if all(vals):
        return {"client_id": vals[0], "client_secret": vals[1], "refresh_token": vals[2]}
    return None


def has_drive_credentials() -> bool:
    return bool(_separate_oauth() or os.environ.get("GOOGLE_OAUTH_JSON", "").strip() or os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip())


def drive_credentials():
    oauth = os.environ.get("GOOGLE_OAUTH_JSON", "").strip()
    info = _separate_oauth() or (json.loads(oauth) if oauth else None)
    if info:
        from google.oauth2.credentials import Credentials

        return Credentials(
            token=None,
            refresh_token=info["refresh_token"],
            client_id=info["client_id"],
            client_secret=info["client_secret"],
            token_uri="https://oauth2.googleapis.com/token",
            scopes=SCOPES,
        )
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if raw:
        from google.oauth2 import service_account

        return service_account.Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
    return None
