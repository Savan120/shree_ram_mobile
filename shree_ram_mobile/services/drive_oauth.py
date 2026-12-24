"""Site-scoped Google Drive OAuth and credential storage."""

import base64
import hashlib
import secrets
from urllib.parse import urlencode, urlsplit

import frappe
import httplib2
import requests
from frappe.utils.password import get_decrypted_password, remove_encrypted_password, set_encrypted_password
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build

SETTINGS = "SRM Drive Settings"
OWNER_ROLES = ("Phone Shop Owner", "System Manager")
SCOPE = "https://www.googleapis.com/auth/drive.file"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
FOLDER = "Shree Ram Mobile backup"
EXPIRED = "Google Drive access has ended. Connect it again."


def credentials():
    client_id = frappe.db.get_single_value("Google Settings", "client_id")
    secret = get_decrypted_password("Google Settings", "Google Settings", "client_secret", raise_exception=False)
    return client_id, secret


def refresh_token():
    return get_decrypted_password(SETTINGS, SETTINGS, "refresh_token", raise_exception=False)


def authorization_url(user):
    client, secret = credentials()
    if not client or not secret:
        frappe.throw("Set Client ID and Client Secret in Google Settings.")
    redirect = _redirect_uri()
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    frappe.cache.set_value("srm-drive-state:" + state, (user, verifier, redirect), expires_in_sec=600)
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": client, "redirect_uri": redirect, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })


def connect(state, code, error):
    if not state or len(state) != 43 or not state.replace("-", "").replace("_", "").isalnum():
        return False
    key = "srm-drive-state:" + state
    with frappe.cache.lock(frappe.cache.make_key(key + ":lock"), timeout=15, blocking_timeout=3):
        saved = frappe.cache.get_value(key, use_local_cache=False)
        frappe.cache.delete_value(key)
    if not saved or error or not code or len(code) > 4096:
        return False
    user, verifier, redirect = saved
    if not frappe.db.get_value("User", user, "enabled") or not set(OWNER_ROLES).intersection(frappe.get_roles(user)):
        return False
    client, secret = credentials()
    response = requests.post(TOKEN_URL, data={
        "grant_type": "authorization_code", "code": code, "code_verifier": verifier,
        "redirect_uri": redirect, "client_id": client, "client_secret": secret,
    }, timeout=20)
    response.raise_for_status()
    payload = response.json()
    token = payload.get("refresh_token")
    if not token or SCOPE not in payload.get("scope", "").split():
        return False
    with client_for_token(token, payload.get("access_token")) as drive:
        account = drive.about().get(fields="user(emailAddress)").execute(num_retries=2)["user"].get("emailAddress")
        folder = drive.files().create(body={
            "name": FOLDER, "mimeType": "application/vnd.google-apps.folder",
        }, fields="id").execute()["id"]
    set_encrypted_password(SETTINGS, SETTINGS, token, "refresh_token")
    frappe.db.set_single_value(SETTINGS, {"account": account, "folder_id": folder, "last_error": ""})
    frappe.db.commit()
    return True


def client_for_token(token, access_token=None):
    client, secret = credentials()
    if not token or not client or not secret:
        frappe.throw("Connect Google Drive first.")
    auth = Credentials(access_token, refresh_token=token, token_uri=TOKEN_URL,
                       client_id=client, client_secret=secret, scopes=[SCOPE])
    return build("drive", "v3", http=AuthorizedHttp(auth, http=httplib2.Http(timeout=30)),
                 cache_discovery=False)


def revoke():
    if token := refresh_token():
        response = requests.post(REVOKE_URL, data={"token": token}, timeout=15)
        if response.status_code != 200 and not (
            response.status_code == 400 and response.json().get("error") in {"invalid_token", "invalid_grant"}
        ):
            response.raise_for_status()
    clear_connection()


def clear_connection(error=""):
    remove_encrypted_password(SETTINGS, SETTINGS, "refresh_token")
    frappe.db.set_single_value(SETTINGS, {"folder_id": "", "account": "", "last_error": error})


def expired(exc):
    return isinstance(exc, RefreshError) and any(
        isinstance(part, dict) and part.get("error") == "invalid_grant" for part in exc.args
    )


def _redirect_uri():
    host = frappe.conf.get("host_name", "").rstrip("/")
    parsed = urlsplit(host)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.path or parsed.query or parsed.fragment:
        frappe.throw("Set host_name to the public HTTPS origin in site_config.json.")
    return host + "/api/method/shree_ram_mobile.drive.callback"
