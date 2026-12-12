"""Public-client OAuth PKCE and OS credential storage for Zendesk ingestion."""

from __future__ import annotations

import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib
import json
import re
import secrets
import time
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser


_SUBDOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_TOKEN = re.compile(r"^[A-Za-z0-9\-._~+/]+=*$")
_SERVICE = "grounded-or-not:zendesk-oauth"
_RECORD_SCHEMA = 1
_REFRESH_MARGIN_SECONDS = 120
_CALLBACK_TIMEOUT_SECONDS = 300
_MAX_TOKEN_RESPONSE_BYTES = 1_048_576


def login_zendesk(subdomain: str, client_id: str, redirect_uri: str) -> None:
    """Run authorization-code PKCE, then securely store the rotating token pair."""
    _validate_subdomain(subdomain)
    if not isinstance(client_id, str) or not client_id.strip() or any(char.isspace() for char in client_id):
        raise ValueError("GROUNDED_ZENDESK_CLIENT_ID must contain the public Zendesk OAuth client ID.")
    callback = _validate_redirect_uri(redirect_uri)
    store = _credential_store()
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = _b64url(secrets.token_bytes(32))
    auth_url = f"https://{subdomain}.zendesk.com/oauth/authorizations/new?" + urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": "hc:read",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    authorization_code = _wait_for_authorization_code(callback, state, auth_url)
    token = _token_request(subdomain, {
        "grant_type": "authorization_code",
        "code": authorization_code,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": "hc:read",
        "code_verifier": verifier,
    })
    record = _make_record(subdomain, client_id, token)
    try:
        store.set_password(_SERVICE, _username(subdomain, client_id), json.dumps(record, separators=(",", ":")))
    except Exception as error:
        raise RuntimeError("Zendesk tokens could not be saved in the OS credential store.") from error


def logout_zendesk(subdomain: str, client_id: str) -> bool:
    """Delete this Zendesk token record from the OS credential store."""
    _validate_subdomain(subdomain)
    if not isinstance(client_id, str) or not client_id.strip():
        raise ValueError("GROUNDED_ZENDESK_CLIENT_ID is required to identify the credential record.")
    store = _credential_store()
    try:
        store.delete_password(_SERVICE, _username(subdomain, client_id))
    except Exception as error:
        if type(error).__name__ in {"PasswordDeleteError", "PasswordNotFoundError"}:
            return False
        raise RuntimeError("Zendesk credentials could not be deleted from the OS credential store.") from error
    return True


def get_zendesk_access_token(subdomain: str, client_id: str, *, environment_token: str = "") -> str:
    """Read an explicit ephemeral token or load and refresh the secure stored token."""
    _validate_subdomain(subdomain)
    if environment_token:
        _validate_access_token(environment_token)
        return environment_token
    if not isinstance(client_id, str) or not client_id.strip():
        raise ValueError("Set GROUNDED_ZENDESK_CLIENT_ID and run 'grounded zendesk-login' first.")
    store = _credential_store()
    username = _username(subdomain, client_id)
    try:
        raw = store.get_password(_SERVICE, username)
    except Exception as error:
        raise RuntimeError("Zendesk credentials could not be read from the OS credential store.") from error
    if not isinstance(raw, str):
        raise ValueError("No Zendesk OAuth credentials are stored. Run 'grounded zendesk-login' first.")
    try:
        record = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError("The stored Zendesk credential record is invalid; run 'grounded zendesk-login' again.") from error
    if (not isinstance(record, dict) or record.get("schema_version") != _RECORD_SCHEMA or
        record.get("subdomain") != subdomain or record.get("client_id") != client_id or
        not isinstance(record.get("access_token"), str) or
        type(record.get("access_expires_at")) not in {int, float} or
        not isinstance(record.get("refresh_token"), str)):
        raise RuntimeError("The stored Zendesk credential record is invalid; run 'grounded zendesk-login' again.")
    access_token = cast(str, record["access_token"])
    refresh_token = cast(str, record["refresh_token"])
    access_expires_at = cast(int | float, record["access_expires_at"])
    _validate_access_token(access_token)
    if float(access_expires_at) > time.time() + _REFRESH_MARGIN_SECONDS:
        return access_token
    refresh_expires = record.get("refresh_expires_at")
    if type(refresh_expires) in {int, float} and float(cast(int | float, refresh_expires)) <= time.time():
        raise ValueError("The Zendesk refresh token expired. Run 'grounded zendesk-login' to reconnect.")
    try:
        token = _token_request(subdomain, {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "scope": "hc:read",
        })
        refreshed = _make_record(subdomain, client_id, token)
        store.set_password(_SERVICE, username, json.dumps(refreshed, separators=(",", ":")))
    except Exception as error:
        raise RuntimeError("Zendesk token refresh failed. Run 'grounded zendesk-login' to reconnect.") from error
    return cast(str, refreshed["access_token"])


def _make_record(subdomain: str, client_id: str, token: dict[str, Any]) -> dict[str, Any]:
    access_token = token.get("access_token")
    refresh_token = token.get("refresh_token")
    expires_in = token.get("expires_in")
    if (not isinstance(access_token, str) or not isinstance(refresh_token, str) or
        type(expires_in) is not int or not 60 <= expires_in <= 172_800):
        raise RuntimeError("Zendesk returned an incomplete or invalid OAuth token response.")
    _validate_access_token(access_token)
    if not refresh_token or "\n" in refresh_token or "\r" in refresh_token:
        raise RuntimeError("Zendesk did not issue a valid rotating refresh token.")
    scopes = token.get("scope")
    if isinstance(scopes, str) and "hc:read" not in scopes.split():
        raise RuntimeError("Zendesk OAuth did not grant the required hc:read scope.")
    refresh_expires_in = token.get("refresh_token_expires_in")
    now = time.time()
    return {
        "schema_version": _RECORD_SCHEMA,
        "subdomain": subdomain,
        "client_id": client_id,
        "access_token": access_token,
        "access_expires_at": now + expires_in,
        "refresh_token": refresh_token,
        "refresh_expires_at": now + refresh_expires_in if type(refresh_expires_in) is int and refresh_expires_in > 0 else None,
    }


def _token_request(subdomain: str, form: dict[str, str]) -> dict[str, Any]:
    try:
        httpx = cast(Any, importlib.import_module("httpx"))
    except ImportError as error:
        raise RuntimeError("Zendesk OAuth requires the optional 'connectors' dependency.") from error
    endpoint = f"https://{subdomain}.zendesk.com/oauth/tokens"
    try:
        with httpx.Client(timeout=20.0, follow_redirects=False) as client:
            with client.stream("POST", endpoint, data=form, headers={"Accept": "application/json"}) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"Zendesk OAuth token request failed with HTTP {response.status_code}.")
                payload = bytearray()
                for chunk in response.iter_bytes():
                    payload.extend(chunk)
                    if len(payload) > _MAX_TOKEN_RESPONSE_BYTES:
                        raise RuntimeError("Zendesk OAuth token response exceeds the size limit.")
    except RuntimeError:
        raise
    except Exception as error:
        raise RuntimeError("Zendesk OAuth token request failed.") from error
    try:
        result = json.loads(payload)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise RuntimeError("Zendesk OAuth returned an invalid token response.") from error
    if not isinstance(result, dict):
        raise RuntimeError("Zendesk OAuth returned an invalid token response.")
    return result


def _wait_for_authorization_code(callback: Any, state: str, auth_url: str) -> str:
    class CallbackServer(HTTPServer):
        oauth_result: dict[str, str] | None = None

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            request = urlsplit(self.path)
            host_header = self.headers.get("Host", "")
            expected_host = f"127.0.0.1:{callback.port}"
            params = parse_qs(request.query, keep_blank_values=True)
            returned_state = params.get("state", [""])[0]
            if request.path != callback.path or host_header != expected_host:
                self.send_error(404)
                return
            if not hmac.compare_digest(returned_state, state):
                self.server.oauth_result = {"error": "state_mismatch"}  # type: ignore[attr-defined]
            elif params.get("error"):
                self.server.oauth_result = {"error": "authorization_denied"}  # type: ignore[attr-defined]
            elif params.get("code", [""])[0]:
                self.server.oauth_result = {"code": params["code"][0]}  # type: ignore[attr-defined]
            else:
                self.server.oauth_result = {"error": "missing_authorization_code"}  # type: ignore[attr-defined]
            self.send_response(200 if "code" in self.server.oauth_result else 400)  # type: ignore[attr-defined]
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            response_body = b"Authorization response received. You may close this browser tab.\n"
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = CallbackServer(("127.0.0.1", callback.port), CallbackHandler)
    server.timeout = 1
    print(f"Open this Zendesk authorization URL if your browser does not open automatically:\n{auth_url}")
    try:
        webbrowser.open(auth_url, new=1)
    except webbrowser.Error:
        # The authorization URL is already printed for an explicit browser open.
        pass
    deadline = time.monotonic() + _CALLBACK_TIMEOUT_SECONDS
    try:
        while server.oauth_result is None and time.monotonic() < deadline:
            server.handle_request()
        result = server.oauth_result
    finally:
        server.server_close()
    if result is None:
        raise TimeoutError("Zendesk authorization timed out after five minutes.")
    if "code" not in result:
        raise ValueError("Zendesk authorization was denied or failed state validation.")
    return result["code"]


def _validate_redirect_uri(uri: str) -> Any:
    parsed = urlsplit(uri)
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("Zendesk OAuth redirect URI has an invalid port.") from error
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or port is None or
        parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.path.startswith("/")):
        raise ValueError("Zendesk OAuth redirect URI must be an explicit http://127.0.0.1:<port>/<path> callback.")
    return parsed


def _credential_store() -> Any:
    try:
        keyring = cast(Any, importlib.import_module("keyring"))
        store = keyring.get_keyring()
        priority = getattr(store, "priority", 0)
        if not isinstance(priority, (int, float)) or priority <= 0:
            raise RuntimeError
    except Exception as error:
        raise RuntimeError(
            "A secure OS credential store is unavailable. Enable Windows Credential Manager, macOS Keychain, "
            "or a Linux Secret Service before using Zendesk OAuth."
        ) from error
    return store


def _username(subdomain: str, client_id: str) -> str:
    return f"{subdomain}:{client_id}"


def _validate_subdomain(subdomain: str) -> None:
    if not isinstance(subdomain, str) or not _SUBDOMAIN.fullmatch(subdomain):
        raise ValueError("Zendesk subdomain must be a lowercase hostname label.")


def _validate_access_token(token: str) -> None:
    if len(token) > 184 or not _TOKEN.fullmatch(token):
        raise ValueError("Zendesk access token has an invalid format.")


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")
