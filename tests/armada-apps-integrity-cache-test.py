import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "decky/shared/armada-apps/py_modules"))
sys.path.insert(0, str(ROOT / "decky/armada-store/py_modules"))

import armada_store  # noqa: E402
from armada_apps import catalog, installers, jobs, records  # noqa: E402


class _FakeResp:
    def __init__(self, body, content_length=None, final_url="https://example.invalid/app.bin"):
        self._buf = io.BytesIO(body)
        self.headers = {} if content_length is None else {"Content-Length": str(content_length)}
        self._url = final_url

    def geturl(self):
        return self._url

    def read(self, n):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class ArmadaAppsIntegrityCacheTest(unittest.TestCase):
    def setUp(self):
        catalog.invalidate_flatpak_cache()
        catalog._flatpak_cache.update({"at": 0.0, "refs": set(), "versions": {}, "commits": {}})

    def test_download_to_rejects_truncated_body_and_accepts_exact_or_chunked(self):
        cancel = threading.Event()
        seen = []

        with patch.object(installers.urllib.request, "urlopen", return_value=_FakeResp(b"x" * 40, 100)):
            fh = io.BytesIO()
            with self.assertRaisesRegex(RuntimeError, "truncated"):
                installers.download_to(fh, "https://example.invalid/app.bin", cancel, lambda d, t: seen.append((d, t)))

        with patch.object(installers.urllib.request, "urlopen", return_value=_FakeResp(b"y" * 50, 50)):
            fh = io.BytesIO()
            installers.download_to(fh, "https://example.invalid/app.bin", cancel, lambda d, t: seen.append((d, t)))
            self.assertEqual(fh.getvalue(), b"y" * 50)

        with patch.object(installers.urllib.request, "urlopen", return_value=_FakeResp(b"z" * 25, None)):
            fh = io.BytesIO()
            installers.download_to(fh, "https://example.invalid/app.bin", cancel, lambda d, t: seen.append((d, t)))
            self.assertEqual(fh.getvalue(), b"z" * 25)

    def test_flatpak_refs_preserves_cache_on_subprocess_failure(self):
        ok_res = type("R", (), {"returncode": 0, "stdout": "org.example.App\t1.0\tabc123\n"})()
        bad_res = type("R", (), {"returncode": 1, "stdout": ""})()

        with patch.object(catalog.subprocess, "run", return_value=ok_res):
            self.assertEqual(catalog.flatpak_refs(max_age=0.0), {"org.example.App"})

        catalog.invalidate_flatpak_cache()
        with patch.object(catalog.subprocess, "run", return_value=bad_res):
            refs = catalog.flatpak_refs(max_age=0.0)
        self.assertEqual(refs, {"org.example.App"})

    def test_bundled_source_caches_by_stat_and_invalidates_on_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            doc1 = {"schemaVersion": 1, "categories": [{"id": "tools", "name": "Tools"}], "apps": []}
            path.write_text(json.dumps(doc1), encoding="utf-8")
            src = catalog.BundledSource(path=path)

            first = src.active()
            with patch.object(Path, "read_bytes", side_effect=AssertionError("should use cache")):
                second = src.active()
            self.assertEqual(first["revision"], second["revision"])

            doc2 = {
                "schemaVersion": 1,
                "categories": [{"id": "tools", "name": "Tools"}, {"id": "games", "name": "Games"}],
                "apps": [],
            }
            path.write_text(json.dumps(doc2), encoding="utf-8")
            # Ensure mtime_ns + size clearly differ even on coarse filesystems.
            os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000_000))
            third = src.active()
            self.assertNotEqual(third["revision"], first["revision"])
            self.assertEqual(len(third["categories"]), 2)

    def test_status_payload_reads_state_once_per_poll(self):
        fake_state = {
            "shortcuts": {"app1": 12345},
            "pendingShortcuts": ["app2"],
            "pendingReloads": ["PluginA"],
            "entries": {},
        }
        fake_current = {"apps": [], "categories": [], "revision": "rev1"}
        with (
            patch.object(jobs.profile.source, "active", return_value=fake_current),
            patch.object(jobs.profile, "extra_apps", return_value=[]),
            patch.object(jobs.records, "load_state", return_value=fake_state) as load_mock,
            patch.object(catalog, "flatpak_refs", return_value=set()),
            patch.object(jobs.updates, "known", return_value={}),
            patch.object(jobs.updates, "state", return_value={"checking": False}),
        ):
            payload = jobs.status_payload()

        self.assertEqual(load_mock.call_count, 1)
        self.assertEqual(payload["shortcuts"], {"app1": 12345})
        self.assertEqual(payload["pending"], ["app2"])
        self.assertEqual(payload["reload"], ["PluginA"])


if __name__ == "__main__":
    unittest.main()
