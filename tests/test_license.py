import base64
import concurrent.futures
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from Cryptodome.PublicKey import ECC
from Cryptodome.Signature import eddsa

from screator.desktop_service import DesktopService
from screator.exceptions import AppError
from screator.license import DAY, LicenseService, license_config
from screator.paths import AppPaths

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "services/license"


class Vault:
    def __init__(self):
        self.values = {}

    def set_password(self, namespace, name, value):
        self.values[namespace, name] = value

    def get_password(self, namespace, name):
        return self.values.get((namespace, name))


def encode(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


class LicenseTests(unittest.TestCase):
    def setUp(self):
        self.now = 1800000000
        self.private_key = ECC.generate(curve="Ed25519")
        self.public_key = encode(self.private_key.public_key().export_key(format="raw"))
        self.config = license_config("http://127.0.0.1:9000/license", self.public_key)
        self.vault = Vault()
        self.client = self.make_client()

    def make_client(self, vault=None):
        return LicenseService(lambda *_: None, config=self.config, vault=vault or self.vault, clock=lambda: self.now)

    def token(self, secret, **changes):
        claims = {
            "v": 1, "product": "screator", "license_id": "12345678-1234-1234-1234-123456789012",
            "device_id": hashlib.sha256(secret.encode("ascii")).hexdigest(), "issued_at": self.now,
            "refresh_at": self.now + DAY, "expires_at": self.now + 7 * DAY,
            "entitlement_expires_at": self.now + 365 * DAY, **changes,
        }
        body = encode(json.dumps(claims).encode())
        signature = eddsa.new(self.private_key, "rfc8032").sign(body.encode("ascii"))
        return body + "." + encode(signature)

    def activate(self):
        with patch.object(self.client, "_request", side_effect=lambda _, params: {"token": self.token(params["device_secret"])}):
            return self.client.activate("SC-test")

    def test_device_secret_survives_lost_activation_response_and_restart(self):
        with patch.object(self.client, "_request", side_effect=AppError("offline")) as first:
            with self.assertRaises(AppError):
                self.client.activate("SC-test")
        self.client = self.make_client()
        with patch.object(self.client, "_request", side_effect=lambda _, params: {"token": self.token(params["device_secret"])}) as retry:
            self.assertTrue(self.client.activate("SC-test")["allowed"])
        self.assertEqual(first.call_args.args[1]["device_secret"], retry.call_args.args[1]["device_secret"])
        self.assertTrue(self.make_client().status()["allowed"])

    def test_daily_refresh_and_offline_expiry(self):
        self.activate()
        with patch.object(self.client, "_request", side_effect=AppError("offline")) as network:
            self.assertEqual(self.client.renew()["state"], "active")
            network.assert_not_called()
            self.now += DAY
            with self.assertRaises(AppError):
                self.client.renew()
            self.assertEqual(network.call_args.args[0], "refresh")
            self.assertTrue(self.client.status()["allowed"])
            self.now += 6 * DAY
            self.assertEqual(self.client.status()["state"], "offline_expired")
            with self.assertRaises(AppError):
                self.client.require()
        with patch.object(self.client, "_request", side_effect=lambda _, params: {"token": self.token(params["device_secret"])}):
            self.assertEqual(self.client.renew()["state"], "active")

    def test_revocation_survives_restart(self):
        self.activate()
        self.now += DAY
        with patch.object(self.client, "_request", return_value={"error": "revoked"}):
            self.assertEqual(self.client.renew()["state"], "revoked")
        self.assertFalse(self.make_client().status()["allowed"])

    def test_rejects_ticket_issued_for_different_device(self):
        with patch.object(self.client, "_request", return_value={"token": self.token("a" * 64)}):
            with self.assertRaises(AppError):
                self.client.activate("SC-test")
        self.assertFalse(self.client.status()["allowed"])

    def test_desktop_service_blocks_task_operations_but_keeps_history_access(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = AppPaths.default(directory, directory)
            with patch.object(self.client, "start"):
                service = DesktopService(paths, lambda *_: None, vault=Vault(), license_service=self.client)
            self.addCleanup(service.close)
            self.assertIn("license_v1", service.dispatch("system.health", {})["capabilities"])
            self.assertFalse(service.dispatch("license.status", {})["allowed"])
            self.assertEqual(service.dispatch("tasks.list", {})["items"], [])
            with self.assertRaisesRegex(AppError, "激活码"):
                service.operation("test-operation", "tasks.create", lambda: {"created": True})
            for method in ("libraries", "list", "open", "import", "create_library", "rename", "delete", "download"):
                with self.subTest(method=method), self.assertRaisesRegex(AppError, "激活码"):
                    service.dispatch("materials." + method, {})

            self.activate()
            self.assertTrue(service.operation("test-operation", "tasks.create", lambda: {"created": True})["created"])
            folder = paths.root / "test-library"
            folder.mkdir()
            library = service.dispatch("materials.create_library", {"directory": str(folder)})["id"]
            source = paths.root / "test.png"
            source.write_bytes(b"image")
            service.dispatch("materials.import", {"library_id": library, "paths": [str(source)]})
            self.assertEqual([item["name"] for item in service.dispatch("materials.list", {"library_id": library})["items"]],
                             ["test.png"])

            self.now += 7 * DAY
            with self.assertRaisesRegex(AppError, "离线授权已到期"):
                service.dispatch("materials.list", {"library_id": library})
            self.assertEqual((folder / source.name).read_bytes(), b"image")
            service.close()


@unittest.skipUnless(os.environ.get("SCREATOR_TEST_LICENSE_DB"), "isolated PostgreSQL test database required")
class LicensePostgresTests(unittest.TestCase):
    def test_manual_issue_one_device_retry_renew_and_revoke(self):
        database_url = os.environ["SCREATOR_TEST_LICENSE_DB"]
        self.assertEqual(urlsplit(database_url).hostname, "127.0.0.1")
        env = {**os.environ, "SCREATOR_LICENSE_DB_LOCAL": "1", "SCREATOR_LICENSE_DATABASE_URL": database_url}
        for key in ("TCB_ENV", "CLOUDBASE_ENV_ID", "CLOUDBASE_APIKEY"):
            env.pop(key, None)

        def node(*args):
            return subprocess.check_output(["node", *args], cwd=SERVER, env=env, timeout=15, text=True)

        node("--input-type=module", "-e",
             "import { readFileSync } from 'node:fs'; import { openDatabase } from './functions/license/store.mjs'; "
             "const db = openDatabase(); await db.query(readFileSync('schema.sql','utf8')); await db.end();")
        keys = json.loads(node("admin.mjs", "keygen"))
        env["SCREATOR_LICENSE_PRIVATE_KEY"] = keys["SCREATOR_LICENSE_PRIVATE_KEY"]
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env["PORT"] = str(port)
        with subprocess.Popen(["node", "functions/license/index.mjs"], cwd=SERVER, env=env) as server:
            try:
                base = f"http://127.0.0.1:{port}/license"
                for _ in range(60):
                    try:
                        requests.get(base, timeout=0.2)
                        break
                    except requests.ConnectionError:
                        time.sleep(0.05)
                else:
                    self.fail("License server did not listen")
                config = license_config(base, keys["SCREATOR_LICENSE_PUBLIC_KEY"])
                clients = [LicenseService(lambda *_: None, config=config, vault=Vault()) for _ in range(2)]
                issued = json.loads(node("admin.mjs", "issue", "--reference", f"Test-{time.time_ns()}"))
                with concurrent.futures.ThreadPoolExecutor(2) as pool:
                    jobs = {pool.submit(client.activate, issued["code"]): client for client in clients}
                    winners = []
                    for job, client in jobs.items():
                        try:
                            self.assertTrue(job.result()["allowed"])
                            winners.append(client)
                        except AppError as exc:
                            self.assertIn("已绑定另一台设备", str(exc))
                self.assertEqual(len(winners), 1)
                winner = winners[0]
                self.assertTrue(winner.activate(issued["code"])["allowed"])
                with patch.object(winner, "_clock", return_value=time.time() + DAY):
                    self.assertTrue(winner.renew()["allowed"])
                    self.assertTrue(json.loads(node("admin.mjs", "revoke", issued["id"]))["revoked"])
                    self.assertEqual(winner.renew()["state"], "revoked")
            finally:
                server.terminate()
                server.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
