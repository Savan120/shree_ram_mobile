"""Owner-only Drive backup endpoints and the Google OAuth callback."""

import re
from datetime import timedelta

import frappe
from frappe.utils import get_datetime, get_time, now_datetime
from werkzeug.wrappers import Response

from shree_ram_mobile.services import drive_oauth as oauth
from shree_ram_mobile.services.drive_backup import RUN, check_scope, run_backup

FIELDS = ["name", "state", "trigger", "percent", "step", "started_on", "finished_on",
          "size", "file_id", "error", "deleted"]


@frappe.whitelist(methods=["GET", "POST"])
def status():
    frappe.only_for(oauth.OWNER_ROLES)
    settings = frappe.get_single(oauth.SETTINGS)
    history = _history(settings.folder_id)
    running = next((row for row in history if row.state in ("queued", "running")), None)
    history_payload = [_history_row(row) for row in history]
    last = next((row for row in history_payload if row["state"] in ("done", "failed")), None)
    return {
        "configured": all(oauth.credentials()),
        "connected": bool(settings.folder_id and oauth.refresh_token()),
        "account": settings.account or None,
        "folder": oauth.FOLDER,
        "error": settings.last_error or None,
        "settings": _settings_payload(settings),
        "running": {"percent": running.percent, "step": running.step} if running else None,
        "last": {key: last[key] for key in ("state", "finished_on", "size", "error")} if last else None,
        "history": history_payload,
    }


@frappe.whitelist(methods=["POST"])
def connect_start():
    frappe.only_for(oauth.OWNER_ROLES)
    return {"url": oauth.authorization_url(frappe.session.user)}


@frappe.whitelist(allow_guest=True, methods=["GET"])
def callback(state: str = "", code: str | None = None, error: str | None = None):
    try:
        connected = oauth.connect(state, code, error)
    except Exception as exc:
        frappe.db.rollback()
        frappe.logger("srm_drive").warning("Drive authorization failed (%s)", type(exc).__name__)
        connected = False
    message = ("Google Drive is connected. Go back to the app." if connected else
               "Google Drive could not be connected. Start again in the app.")
    return Response(message, status=200 if connected else 400, mimetype="text/plain",
                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@frappe.whitelist(methods=["POST"])
def settings_save(on: bool, frequency: str, time: str, keep: int, photos: bool):
    frappe.only_for(oauth.OWNER_ROLES)
    if frequency not in ("daily", "weekly") or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time):
        frappe.throw("Select daily or weekly and enter a time in HH:MM format.")
    if not 1 <= keep <= 30:
        frappe.throw("Keep must be between 1 and 30.")
    settings = frappe.get_single(oauth.SETTINGS)
    settings.update({"enabled": int(on), "frequency": frequency, "backup_time": time,
                     "keep": keep, "photos": int(photos)})
    settings.save(ignore_permissions=True)
    return _settings_payload(settings)


@frappe.whitelist(methods=["POST"])
def backup_now(format: str = "zip"):
    frappe.only_for(oauth.OWNER_ROLES)
    return {"backup": _queue("manual", format)}


@frappe.whitelist(methods=["GET", "POST"])
def list_backups():
    frappe.only_for(oauth.OWNER_ROLES)
    folder = frappe.db.get_single_value(oauth.SETTINGS, "folder_id")
    return {"history": [_history_row(row) for row in _history(folder)]}


@frappe.whitelist(methods=["GET", "POST"])
def download_backup(backup: str):
    frappe.only_for(oauth.OWNER_ROLES)
    folder = frappe.db.get_single_value(oauth.SETTINGS, "folder_id")
    row = folder and frappe.db.get_value(RUN, {"name": backup, "folder_id": folder,
                                                "state": "done", "deleted": 0}, FIELDS, as_dict=True)
    if not row or not (link := _download_link(row)):
        frappe.throw("Backup not found.", frappe.DoesNotExistError)
    return {"url": f"https://drive.google.com/uc?export=download&id={row.file_id}"}


@frappe.whitelist(methods=["POST"])
def disconnect():
    frappe.only_for(oauth.OWNER_ROLES)
    try:
        oauth.revoke()
    except Exception as exc:
        frappe.logger("srm_drive").warning("Drive revocation failed (%s)", type(exc).__name__)
        frappe.throw("Could not disconnect Google Drive. Try again.")
    return {"ok": True}


def schedule_backups():
    settings = frappe.get_single(oauth.SETTINGS)
    if not (settings.enabled and settings.folder_id and frappe.conf.get("srm_drive_allow_site_backup")
            and frappe.conf.get("srm_drive_archive_passphrase") and oauth.refresh_token()):
        return
    current = now_datetime()
    if settings.frequency == "weekly" and current.weekday() != 6:
        return
    if current.time() < get_time(settings.backup_time or "02:00"):
        return
    today = current.replace(hour=0, minute=0, second=0, microsecond=0)
    attempts = frappe.get_all(RUN, filters={"folder_id": settings.folder_id, "trigger": "auto",
                                            "creation": [">=", today]},
                              fields=["state", "finished_on"], order_by="creation desc", limit=3)
    if attempts and (len(attempts) >= 3 or attempts[0].state != "failed" or
                     current - get_datetime(attempts[0].finished_on) < timedelta(hours=1)):
        return
    _queue("auto", "zip")


def _queue(trigger, format):
    if format not in ("zip", "xlsx"):
        frappe.throw("Select ZIP or XLSX.")
    check_scope(format)
    key = frappe.cache.make_key("srm-drive-queue")
    with frappe.cache.lock(key, timeout=30, blocking_timeout=5):
        folder = frappe.db.get_single_value(oauth.SETTINGS, "folder_id")
        if not folder or not oauth.refresh_token():
            frappe.throw("Connect Google Drive first.")
        stale = now_datetime() - timedelta(hours=3)
        active = frappe.get_all(RUN, filters={"state": ["in", ["queued", "running"]]},
                                fields=["name", "modified", "folder_id"], order_by="creation asc")
        for row in active:
            if get_datetime(row.modified) >= stale:
                if row.folder_id == folder:
                    return row.name
                frappe.throw("A backup from the previous connection is still running.")
            frappe.db.set_value(RUN, row.name, {"state": "failed", "finished_on": now_datetime(),
                                               "error": "The backup worker did not finish."})
        row = frappe.get_doc({"doctype": RUN, "state": "queued", "trigger": trigger,
                              "step": "Waiting for worker", "format": format, "folder_id": folder})
        row.insert(ignore_permissions=True)
        # Publish the committed run while holding the queue lock.
        frappe.db.commit()
        try:
            frappe.enqueue(run_backup, queue="long", timeout=7200, job_id=f"srm-drive-{row.name}", name=row.name)
        except Exception:
            frappe.db.set_value(RUN, row.name, {"state": "failed", "finished_on": now_datetime(),
                                               "error": "The backup could not be queued."})
            frappe.db.commit()
            frappe.throw("The backup could not be queued. Check the worker and try again.")
        return row.name


def _history(folder):
    if not folder:
        return []
    return frappe.get_all(RUN, filters={"folder_id": folder}, fields=FIELDS,
                          order_by="creation desc, name desc", limit=15)


def _download_link(row):
    if row.state == "done" and not row.deleted and re.fullmatch(r"[A-Za-z0-9_-]+", row.file_id or ""):
        return f"https://drive.google.com/open?id={row.file_id}"
    return None


def _history_row(row):
    result = {key: row[key] for key in ("name", "state", "trigger", "error")}
    for key in ("started_on", "finished_on"):
        result[key] = get_datetime(row[key]).strftime("%Y-%m-%d %H:%M:%S") if row[key] else None
    return {**result, "size": int(row.size or 0), "deleted": bool(row.deleted), "link": _download_link(row)}


def _settings_payload(settings):
    return {"on": bool(settings.enabled), "frequency": settings.frequency or "daily",
            "time": get_time(settings.backup_time or "02:00").strftime("%H:%M"), "keep": settings.keep or 3,
            "photos": bool(settings.photos)}
