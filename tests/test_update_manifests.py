import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import update_manifests as um

H = "a" * 64


def asset(name, digest=f"sha256:{H}"):
    return {
        "name": name,
        "digest": digest,
        "browser_download_url": f"https://example.invalid/{name}",
    }


class TestVersionAndDigest(unittest.TestCase):
    def test_parse_version_strips_v(self):
        self.assertEqual(um.parse_version("v2.5.0"), "2.5.0")
        self.assertEqual(um.parse_version("0.4.59"), "0.4.59")

    def test_parse_version_rejects_garbage(self):
        with self.assertRaises(um.UpdateError):
            um.parse_version("nightly-2026-01-01-abc")

    def test_parse_digest_returns_bare_hex(self):
        self.assertEqual(um.parse_digest(asset("x.zip")), H)

    def test_parse_digest_missing_fails(self):
        with self.assertRaises(um.UpdateError):
            um.parse_digest({"name": "x.zip"})

    def test_select_asset_requires_exactly_one(self):
        with self.assertRaises(um.UpdateError):
            um.select_asset([asset("a.zip"), asset("a.zip")], r"^a\.zip$", "64bit", "x")


class TestBuildManifest(unittest.TestCase):
    def test_zip_manifest_64bit_and_arm64(self):
        app = {
            "name": "mitos",
            "repo": "mitos-editor/mitos",
            "description": "desc",
            "homepage": "https://mitos.computer",
            "license": "MPL-2.0",
            "kind": "zip",
            "bin": "ms.exe",
            "architectures": {
                "64bit": {
                    "pattern": r"^mitos-v.+?-x86_64-windows\.zip$",
                    "extract_dir": "mitos-v$version-x86_64-windows",
                    "autoupdate_url": "https://example.invalid/v$version/mitos-v$version-x86_64-windows.zip",
                },
                "arm64": {
                    "pattern": r"^mitos-v.+?-aarch64-windows\.zip$",
                    "extract_dir": "mitos-v$version-aarch64-windows",
                    "autoupdate_url": "https://example.invalid/v$version/mitos-v$version-aarch64-windows.zip",
                },
            },
        }
        release = {
            "tag_name": "v0.3.0",
            "assets": [
                asset("mitos-v0.3.0-x86_64-windows.zip"),
                asset("mitos-v0.3.0-aarch64-windows.zip"),
            ],
        }
        manifest = um.build_manifest(app, release)
        self.assertEqual(manifest["version"], "0.3.0")
        self.assertEqual(manifest["bin"], "ms.exe")
        self.assertEqual(manifest["architecture"]["64bit"]["extract_dir"], "mitos-v0.3.0-x86_64-windows")
        self.assertEqual(manifest["architecture"]["arm64"]["hash"], H)
        self.assertIn("$version", manifest["autoupdate"]["architecture"]["64bit"]["url"])

    def test_installer_exe_manifest(self):
        app = {
            "name": "rustcord",
            "repo": "VRonGitHub/RustCord",
            "description": "desc",
            "homepage": "https://rustcord.app/",
            "license": "PolyForm-Noncommercial-1.0.0",
            "kind": "installer-exe",
            "architectures": {
                "64bit": {
                    "pattern": r"^RustCordSetup-[0-9]+\.[0-9]+\.[0-9]+\.exe$",
                    "autoupdate_url": "https://example.invalid/v$version/RustCordSetup-$version.exe",
                }
            },
        }
        manifest = um.build_manifest(
            app, {"tag_name": "v0.4.59", "assets": [asset("RustCordSetup-0.4.59.exe")]}
        )
        self.assertIn("installer", manifest["architecture"]["64bit"])
        self.assertNotIn("bin", manifest)


class TestTokenAndRateLimits(unittest.TestCase):
    def test_require_token_rejects_empty(self):
        with self.assertRaises(um.UpdateError):
            um.require_token("")
        with self.assertRaises(um.UpdateError):
            um.require_token(None)

    def test_http_403_fails_with_token_message(self):
        err = urllib.error.HTTPError("url", 403, "Forbidden", {}, None)
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(um.UpdateError) as ctx:
                um._get_json("https://api.github.com/x", "tok")
        self.assertIn("GITHUB_TOKEN", str(ctx.exception))

    def test_http_429_fails(self):
        err = urllib.error.HTTPError("url", 429, "Too Many Requests", {}, None)
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(um.UpdateError):
                um._get_json("https://api.github.com/x", "tok")


class TestFirstRunCreatesBucket(unittest.TestCase):
    """CI creates bucket/ from scratch; it is never seeded by hand."""

    def test_update_app_creates_missing_bucket_dir(self):
        app = {
            "name": "rustcord",
            "repo": "VRonGitHub/RustCord",
            "description": "desc",
            "homepage": "https://rustcord.app/",
            "license": "PolyForm-Noncommercial-1.0.0",
            "kind": "installer-exe",
            "architectures": {
                "64bit": {
                    "pattern": r"^RustCordSetup-[0-9]+\.[0-9]+\.[0-9]+\.exe$",
                    "autoupdate_url": "https://example.invalid/v$version/RustCordSetup-$version.exe",
                }
            },
        }
        release = {"tag_name": "v0.4.59", "assets": [asset("RustCordSetup-0.4.59.exe")]}
        with tempfile.TemporaryDirectory() as tmp:
            bucket_dir = Path(tmp) / "bucket"  # does not exist yet
            with patch.object(um, "fetch_latest_release", return_value=release), patch.object(
                um, "fetch_repo_metadata", return_value={}
            ):
                self.assertTrue(um.update_app(app, "tok", bucket_dir, dry_run=False))
            written = json.loads((bucket_dir / "rustcord.json").read_text())
            self.assertEqual(written["version"], "0.4.59")
            self.assertEqual(written["architecture"]["64bit"]["hash"], H)


class TestMainNoToken(unittest.TestCase):
    def test_main_exits_1_without_token(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(um.main(["--config", "does-not-matter.yaml"]), 1)


if __name__ == "__main__":
    unittest.main()
