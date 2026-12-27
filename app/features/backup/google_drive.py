"""Dedicated Google Drive authorization for encrypted database backups."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from app.features.google.oauth import _storage_root, load_client_config


DRIVE_SCOPES = ("https://www.googleapis.com/auth/drive.file",)
_KEYRING_SERVICE = "deep-thought.drive-backup-oauth"
_PENDING_TTL_SECONDS = 600
_PENDING: dict[str, tuple[float, str, Flow]] = {}
_LOCK = threading.RLock()


def _credential_path(user_id: str) -> Path:
    safe = "".join(c for c in user_id if c.isalnum() or c in "-_") or "local-user"
    return _storage_root() / f"drive-backup-{safe}.json"


def _read_payload(user_id: str) -> str | None:
    try:
        import keyring

        payload = keyring.get_password(_KEYRING_SERVICE, user_id)
        if payload:
            return payload
    except Exception:
        pass
    path = _credential_path(user_id)
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _write_payload(user_id: str, payload: str) -> None:
    try:
        import keyring

        keyring.set_password(_KEYRING_SERVICE, user_id, payload)
        path = _credential_path(user_id)
        if path.exists():
            path.unlink()
        return
    except Exception:
        pass
    path = _credential_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(payload, encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(path)


def load_credentials(user_id: str) -> Credentials:
    payload = _read_payload(user_id)
    if not payload:
        raise RuntimeError("Connect the Google Drive backup account in Settings first.")
    credentials = Credentials.from_authorized_user_info(json.loads(payload), DRIVE_SCOPES)
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        _write_payload(user_id, credentials.to_json())
    if not credentials.valid:
        raise RuntimeError("Google Drive authorization expired. Reconnect the backup account.")
    return credentials


def begin_authorization(*, user_id: str, redirect_uri: str) -> str:
    flow = Flow.from_client_config(
        load_client_config(user_id),
        scopes=DRIVE_SCOPES,
        redirect_uri=redirect_uri,
        autogenerate_code_verifier=True,
    )
    url, state = flow.authorization_url(
        access_type="offline", prompt="consent select_account"
    )
    with _LOCK:
        now = time.monotonic()
        for old_state, (created, _user, _flow) in list(_PENDING.items()):
            if now - created > _PENDING_TTL_SECONDS:
                _PENDING.pop(old_state, None)
        _PENDING[state] = (now, user_id, flow)
    return url


def complete_authorization(*, state: str, code: str) -> None:
    with _LOCK:
        pending = _PENDING.pop(state, None)
    if not pending or time.monotonic() - pending[0] > _PENDING_TTL_SECONDS:
        raise ValueError("This Drive authorization expired. Start again from Settings.")
    _created, user_id, flow = pending
    flow.fetch_token(code=code)
    _write_payload(user_id, flow.credentials.to_json())


def drive_service(user_id: str):
    return build("drive", "v3", credentials=load_credentials(user_id), cache_discovery=False)


def connection_status(user_id: str) -> dict[str, Any]:
    try:
        load_client_config(user_id)
        configured = True
    except Exception as exc:
        return {"configured": False, "connected": False, "email": None, "error": str(exc)}
    try:
        drive = drive_service(user_id)
        account = drive.about().get(fields="user(emailAddress)").execute().get("user", {})
        return {"configured": True, "connected": True, "email": account.get("emailAddress"), "error": None}
    except Exception as exc:
        return {"configured": configured, "connected": False, "email": None, "error": str(exc)}
