from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

import frappe
from google.auth.exceptions import RefreshError

from shree_ram_mobile import drive
from shree_ram_mobile.services import drive_backup, drive_oauth


class TestDrive(TestCase):
    def test_authorization_uses_offline_pkce_and_one_scope(self):
        cache = Mock()
        with patch.object(frappe, "cache", cache), patch.object(
            drive_oauth, "credentials", return_value=("client", "secret")
        ), patch.object(drive_oauth, "_redirect_uri", return_value="https://example.com/callback"):
            result = drive_oauth.authorization_url("owner@example.com")
        query = parse_qs(urlsplit(result).query)
        self.assertEqual(query["scope"], [drive_oauth.SCOPE])
        self.assertEqual(query["access_type"], ["offline"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertNotIn("secret", result)
        self.assertEqual(cache.set_value.call_args.kwargs["expires_in_sec"], 600)

    def test_callback_rejects_missing_reused_and_denied_states(self):
        cache = Mock()
        cache.lock.return_value = nullcontext()
        cache.get_value.side_effect = [("owner", "verifier", "uri"), None]
        with patch.object(frappe, "cache", cache), patch.object(drive_oauth.requests, "post") as post:
            self.assertFalse(drive_oauth.connect("invalid", "code", None))
            self.assertFalse(drive_oauth.connect("a" * 43, None, "access_denied"))
            self.assertFalse(drive_oauth.connect("a" * 43, "code", None))
            post.assert_not_called()
        self.assertEqual(cache.delete_value.call_count, 2)

    def test_callback_exchanges_code_and_stores_refresh_token(self):
        cache = Mock()
        cache.lock.return_value = nullcontext()
        cache.get_value.return_value = ("owner", "verifier", "uri")
        db = Mock()
        db.get_value.return_value = 1
        remote = Mock()
        remote.about().get().execute.return_value = {"user": {"emailAddress": "owner@example.com"}}
        remote.files().create().execute.return_value = {"id": "folder"}
        response = Mock()
        response.json.return_value = {"refresh_token": "refresh", "access_token": "access",
                                      "scope": drive_oauth.SCOPE}
        with patch.object(frappe, "cache", cache), patch.object(frappe, "db", db), patch.object(
            frappe, "get_roles", return_value=["Phone Shop Owner"]
        ), patch.object(drive_oauth, "credentials", return_value=("client", "secret")), patch.object(
            drive_oauth, "client_for_token", return_value=nullcontext(remote)
        ), patch.object(drive_oauth.requests, "post", return_value=response) as post, patch.object(
            drive_oauth, "set_encrypted_password"
        ) as store:
            self.assertTrue(drive_oauth.connect("a" * 43, "oauth-code", None))
        self.assertEqual(post.call_args.kwargs["data"]["code_verifier"], "verifier")
        store.assert_called_once_with(drive_oauth.SETTINGS, drive_oauth.SETTINGS, "refresh", "refresh_token")
        db.commit.assert_called_once()

    def test_owner_gate_runs_before_any_backup_access(self):
        with patch.object(frappe, "only_for", side_effect=frappe.PermissionError) as gate, patch.object(
            drive, "_queue"
        ) as queue:
            for endpoint, args in ((drive.status, ()), (drive.backup_now, ()),
                                   (drive.connect_start, ()), (drive.settings_save, (True, "daily", "02:00", 3, True)),
                                   (drive.disconnect, ()), (drive.list_backups, ()),
                                   (drive.download_backup, ("backup",))):
                with self.assertRaises(frappe.PermissionError):
                    endpoint(*args)
        self.assertEqual(gate.call_count, 7)
        queue.assert_not_called()

    def test_refresh_uses_server_credentials_and_detects_revocation(self):
        with patch.object(drive_oauth, "credentials", return_value=("client", "secret")), patch.object(
            drive_oauth, "AuthorizedHttp"
        ) as transport, patch.object(drive_oauth, "build"):
            drive_oauth.client_for_token("refresh")
        credentials = transport.call_args.args[0]
        self.assertIsNone(credentials.token)
        with patch("google.oauth2.reauth.refresh_grant", return_value=("access", None, None, {}, None)) as grant:
            credentials.refresh(Mock())
        grant.assert_called_once()
        self.assertEqual(credentials.token, "access")
        self.assertTrue(drive_oauth.expired(RefreshError("revoked", {"error": "invalid_grant"})))
        self.assertFalse(drive_oauth.expired(RefreshError("temporarily unavailable")))

    def test_creates_dated_folder_under_existing_backup_root(self):
        remote = Mock()
        files = remote.files()
        files.get().execute.return_value = {"name": "Shree Ram Mobile backup"}
        files.create().execute.return_value = {"id": "dated"}
        files.reset_mock()
        self.assertEqual(
            drive_backup._create_run_folder(remote, "root", "run", datetime(2026, 12, 25, 2)),
            "dated",
        )
        files.update.assert_called_once_with(fileId="root", body={"name": drive_oauth.FOLDER}, fields="id")
        self.assertEqual(files.create.call_args.kwargs["body"]["parents"], ["root"])
        self.assertEqual(files.create.call_args.kwargs["body"]["name"], "2026-12-25 02-00-00 - run")

    def test_resumable_upload_checks_remote_checksum(self):
        remote = Mock()
        remote.files().create().next_chunk.return_value = (SimpleNamespace(progress=lambda: .5), {"id": "file"})
        with TemporaryDirectory() as directory, patch.object(drive_backup, "_progress"):
            path = Path(directory) / "test.xlsx"
            path.write_bytes(b"abc")
            metadata = remote.files().get().execute
            metadata.return_value = {"size": "3", "md5Checksum": "900150983cd24fb0d6963f7d28e17f72"}
            self.assertEqual(drive_backup._upload(remote, path, "folder", "run"), {"id": "file"})
            metadata.return_value = {"size": "3", "md5Checksum": "wrong"}
            with self.assertRaisesRegex(ValueError, "checksum"):
                drive_backup._upload(remote, path, "folder", "run")
        remote.files().create().next_chunk.assert_called_with(num_retries=4)

    def test_retention_only_deletes_excess_verified_records(self):
        remote = Mock()
        rows = [frappe._dict(name=str(i), file_id=f"file{i}") for i in range(4, 0, -1)]
        with patch.object(frappe, "get_all", return_value=rows), patch.object(drive_backup, "_progress") as update:
            drive_backup._prune(remote, "folder", 3)
        remote.files().delete.assert_called_once_with(fileId="file1")
        update.assert_called_once_with("1", deleted=1)

    def test_failed_upload_cleans_temp_files_and_skips_retention(self):
        row = frappe._dict(name="run", state="queued", format="xlsx", folder_id="folder")
        settings = frappe._dict(folder_id="folder", photos=0, keep=3)
        seen = []

        def build(directory, *args):
            seen.append(directory)
            return directory / "test.xlsx"

        with TemporaryDirectory() as private, patch.object(drive_backup, "now", return_value="2026-12-24 02:00:00"), patch.object(frappe, "get_doc", return_value=row), patch.object(
            frappe, "get_single", return_value=settings
        ), patch.object(frappe, "get_site_path", return_value=private), patch.object(
            frappe, "db", Mock(get_value=Mock(return_value=None))
        ), patch.object(frappe, "logger"), patch.object(drive_backup, "check_scope", return_value="Shop"), patch.object(
            drive_backup, "_build", side_effect=build
        ), patch.object(drive_oauth, "refresh_token", return_value="refresh"), patch.object(
            drive_oauth, "client_for_token", return_value=nullcontext(Mock())
        ), patch.object(drive_backup, "now_datetime", return_value=datetime(2026, 12, 25)), patch.object(
            drive_backup, "_create_run_folder", return_value="dated"
        ), patch.object(drive_backup, "_upload", side_effect=ValueError("Mismatch")), patch.object(
            drive_backup, "_prune"
        ) as prune, patch.object(drive_backup, "_progress") as progress:
            drive_backup.run_backup("run")
            self.assertEqual(progress.call_args.kwargs["state"], "failed")
            self.assertFalse(seen[0].exists())
            prune.assert_not_called()

    @skipUnless(shutil.which("gpg"), "GnuPG is required")
    def test_zip_is_encrypted_and_decrypts_to_original_artifacts(self):
        password = "unit-test-passphrase-for-archive"
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            sources = {"database.sql.gz": b"fake dump", "config.json": b'{"fake":"test"}'}
            for filename, content in sources.items():
                (directory / filename).write_bytes(content)
            fake_backup = SimpleNamespace(
                backup_path_db=str(directory / "database.sql.gz"),
                backup_path_conf=str(directory / "config.json"),
            )
            with patch.object(drive_backup, "new_backup", return_value=fake_backup), patch.object(
                frappe, "conf", frappe._dict(srm_drive_archive_passphrase=password)
            ):
                encrypted = drive_backup._build(directory, frappe._dict(format="zip", name="test"), "Shop", False)
            self.assertEqual(encrypted.suffix, ".gpg")
            self.assertNotEqual(encrypted.read_bytes()[:2], b"PK")
            result = subprocess.run(
                ["gpg", "--homedir", tmp, "--batch", "--pinentry-mode", "loopback",
                 "--passphrase-fd", "0", "--output", str(directory / "restored.zip"),
                 "--decrypt", str(encrypted)],
                input=password.encode() + b"\n", capture_output=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0)
            with ZipFile(directory / "restored.zip") as archive:
                self.assertEqual({name: archive.read(name) for name in archive.namelist()}, sources)
