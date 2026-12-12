import http.server
import concurrent.futures
from unittest.mock import patch
import io
import os
import sys
import tempfile
import threading
import unittest

os.environ["HOME"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from wpelib import steam_api  # noqa: E402


def _png(size=(10, 10)):
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 0, 0)).save(buf, "PNG")
    return buf.getvalue()


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"x" * (steam_api.MAX_THUMB_BYTES + 10) if self.path == "/big" else _png()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class ThumbTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_ok(self):
        path = steam_api.download_workshop_thumb("t_ok", self.base + "/ok")
        self.assertTrue(path and os.path.isfile(path))
        with Image.open(path) as img:
            self.assertEqual(img.size, steam_api.THUMB_SIZE)

    def test_too_big_rejected_without_leftovers(self):
        self.assertIsNone(steam_api.download_workshop_thumb("t_big", self.base + "/big"))
        self.assertFalse(os.path.exists(os.path.join(steam_api.WORKSHOP_THUMB_CACHE, "t_big.png.tmp")))

    def test_concurrent_same_thumbnail_is_valid_and_atomic(self):
        # Ambos trabajadores entran antes de que exista la caché.
        barrier = threading.Barrier(2)
        original = steam_api.urllib.request.urlopen
        def synchronized(*args, **kwargs):
            barrier.wait(timeout=5)
            return original(*args, **kwargs)
        with patch.object(steam_api.urllib.request, 'urlopen', side_effect=synchronized):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: steam_api.download_workshop_thumb('concurrent', self.base + '/ok'), range(2)))
        self.assertTrue(all(results))
        self.assertEqual(results[0], results[1])
        with Image.open(results[0]) as image:
            image.verify()
        self.assertFalse(any(n.startswith('.thumb-') for n in os.listdir(steam_api.WORKSHOP_THUMB_CACHE)))

    def test_non_http_scheme_rejected(self):
        self.assertIsNone(steam_api.download_workshop_thumb("t_file", "file:///etc/passwd"))


class _FakeProc:
    def __init__(self, lines):
        self.stdout = iter(lines)

    def wait(self):
        return 0


class DownloadTest(unittest.TestCase):
    def test_invalid_wid_rejected(self):
        logs = []
        ok, code, _ = steam_api.download_workshop_item_detailed("abc;rm", logs.append)
        self.assertFalse(ok)
        self.assertEqual(code, "invalid_id")

    def test_anonymous_fails_fast_without_retrying(self):
        calls = []

        def fake_popen(cmd, **_kwargs):
            calls.append(cmd)
            return _FakeProc(["ERROR! Download item 12345 failed (No connection).\n"])

        with patch.object(steam_api.shutil, "which", return_value="/usr/bin/steamcmd"), \
                patch.object(steam_api.subprocess, "Popen", side_effect=fake_popen):
            ok, code, _ = steam_api.download_workshop_item_detailed("12345", lambda _l: None, username="anonymous")
        self.assertFalse(ok)
        self.assertEqual(code, "anonymous_blocked")
        self.assertEqual(len(calls), 1)
        self.assertIn("anonymous", calls[0])

    def test_authenticated_user_detects_login_required_fast(self):
        calls = []

        def fake_popen(cmd, **_kwargs):
            calls.append(cmd)
            return _FakeProc(["Cached credentials not found, please log in.\n"])

        with patch.object(steam_api.shutil, "which", return_value="/usr/bin/steamcmd"), \
                patch.object(steam_api.subprocess, "Popen", side_effect=fake_popen):
            ok, code, _ = steam_api.download_workshop_item_detailed("12345", lambda _l: None, username="myuser")
        self.assertFalse(ok)
        self.assertEqual(code, "login_required")
        self.assertEqual(len(calls), 1)
        self.assertIn("myuser", calls[0])

    def test_authenticated_success_relocates_alternate_download_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            alt_dir = os.path.join(tmp, "alt", "99999")
            target_root = os.path.join(tmp, "workshop")
            os.makedirs(alt_dir)
            with open(os.path.join(alt_dir, "project.json"), "w") as f:
                f.write('{"title": "Test WP"}')

            def fake_popen(cmd, **_kwargs):
                return _FakeProc([f'Success. Downloaded item 99999 to "{alt_dir}" (1024 bytes)\n'])

            with patch.object(steam_api, "WORKSHOP_DIR", target_root), \
                    patch.object(steam_api.shutil, "which", return_value="/usr/bin/steamcmd"), \
                    patch.object(steam_api.subprocess, "Popen", side_effect=fake_popen):
                ok, code, _ = steam_api.download_workshop_item_detailed("99999", lambda _l: None, username="myuser")
            self.assertTrue(ok)
            self.assertEqual(code, "ok")
            self.assertTrue(os.path.isfile(os.path.join(target_root, "99999", "project.json")))

    def test_set_and_get_steam_username(self):
        with patch.object(steam_api, "save_config"):
            steam_api.set_steam_username("  player1  ")
            self.assertEqual(steam_api.get_steam_username(), "player1")
            steam_api.set_steam_username("")
            self.assertEqual(steam_api.get_steam_username(), "")


if __name__ == "__main__":
    unittest.main()
