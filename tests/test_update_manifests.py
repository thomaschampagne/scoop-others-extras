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


class TestHeuristicSelection(unittest.TestCase):
    def test_prefers_zip_over_exe_and_skips_non_windows(self):
        assets = [
            asset("Heronite-Setup-x86_64.exe"),
            asset("Heronite-Portable-x86_64.zip"),
            asset("Heronite-x86_64.AppImage"),
            asset("heronite_2.5.0-1_amd64.deb"),
            asset("SHA256SUMS"),
        ]
        self.assertEqual(
            um.select_asset_heuristic(assets, "64bit", "heronite")["name"],
            "Heronite-Portable-x86_64.zip",
        )

    def test_arm64_requires_arm_token(self):
        assets = [asset("RustCordSetup-0.4.59.exe"), asset("RustCordSetup-0.4.59-arm64.exe")]
        self.assertEqual(
            um.select_asset_heuristic(assets, "arm64", "rustcord")["name"],
            "RustCordSetup-0.4.59-arm64.exe",
        )
        self.assertEqual(
            um.select_asset_heuristic(assets, "64bit", "rustcord")["name"],
            "RustCordSetup-0.4.59.exe",
        )

    def test_no_candidate_returns_none(self):
        self.assertIsNone(um.select_asset_heuristic([asset("app-linux.AppImage")], "64bit", "x"))

    def test_ambiguous_candidates_fail(self):
        with self.assertRaises(um.UpdateError):
            um.select_asset_heuristic(
                [asset("a-x86_64-windows.zip"), asset("b-x86_64-windows.zip")], "64bit", "x"
            )


class TestBuildManifest(unittest.TestCase):
    def test_minimal_zip_app_derives_everything(self):
        # Only repo + bin + extract_dir: name, architectures, autoupdate
        # and metadata all come from the API / defaults.
        app = {
            "repo": "mitos-editor/mitos",
            "bin": "ms.exe",
            "extract_dir": {
                "64bit": "mitos-v$version-x86_64-windows",
                "arm64": "mitos-v$version-aarch64-windows",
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
        self.assertEqual(
            manifest["autoupdate"]["architecture"]["64bit"]["url"],
            "https://example.invalid/mitos-v$version-x86_64-windows.zip",
        )

    def test_minimal_exe_app_and_defaults(self):
        # Repo only: name defaults to "heronite", bin to "heronite.exe",
        # arm64 is skipped (no asset), metadata falls back to repo_meta.
        app = {"repo": "RafaelGoulartB/Heronite", "extract_dir": "Heronite"}
        manifest = um.build_manifest(
            app,
            {
                "tag_name": "v2.5.0",
                "assets": [
                    asset("Heronite-Setup-x86_64.exe"),
                    asset("Heronite-Portable-x86_64.zip"),
                ],
            },
            {"description": "desc", "homepage": "https://heronite.app", "license": {"spdx_id": "GPL-3.0"}},
        )
        self.assertEqual(manifest["bin"], "heronite.exe")
        self.assertEqual(manifest["description"], "desc")
        self.assertNotIn("arm64", manifest["architecture"])
        self.assertEqual(manifest["architecture"]["64bit"]["extract_dir"], "Heronite")

    def test_installer_exe_manifest(self):
        app = {"repo": "VRonGitHub/RustCord", "license": "PolyForm-Noncommercial-1.0.0"}
        manifest = um.build_manifest(
            app,
            {
                "tag_name": "v0.4.59",
                "assets": [
                    asset("RustCordSetup-0.4.59.exe"),
                    asset("RustCordSetup-0.4.59-arm64.exe"),
                ],
            },
        )
        self.assertIn("installer", manifest["architecture"]["64bit"])
        self.assertIn("installer", manifest["architecture"]["arm64"])
        self.assertNotIn("bin", manifest)
        self.assertEqual(manifest["license"], "PolyForm-Noncommercial-1.0.0")

    def test_pattern_override_pins_asset(self):
        app = {"repo": "owner/app", "architectures": {"64bit": {"pattern": r"^b-.*\.zip$"}}}
        manifest = um.build_manifest(
            app,
            {
                "tag_name": "v1.0.0",
                "assets": [asset("a-x86_64-windows.zip"), asset("b-x86_64-windows.zip")],
            },
        )
        self.assertEqual(manifest["architecture"]["64bit"]["url"], "https://example.invalid/b-x86_64-windows.zip")

    def test_portable_exe_overrides_rustcord_template(self):
        # Mirrors VRonGitHub/RustCord bucket/rustcord.json: 64bit only,
        # #/dl.zip fragment (no installer), license object, checkver
        # shorthand, and autoupdate hash from the .sha256 sidecar.
        app = {
            "repo": "VRonGitHub/RustCord",
            "license": {
                "identifier": "PolyForm-Noncommercial-1.0.0",
                "url": "https://github.com/VRonGitHub/RustCord/blob/main/LICENSE",
            },
            "description": "A lightweight, native Discord client written in Rust (unofficial)",
            "homepage": "https://github.com/VRonGitHub/RustCord",
            "checkver": "github",
            "notes": "Scoop keeps RustCord up to date (scoop update rustcord); a copy installed this way doesn't update itself.",
            "pre_install": 'Remove-Item "$dir\\rustcord-uninstall.exe" -ErrorAction SilentlyContinue',
            "shortcuts": [["rustcord.exe", "RustCord"]],
            "architectures": {
                "64bit": {"url_suffix": "#/dl.zip", "autoupdate_hash_url": "$url.sha256"}
            },
        }
        manifest = um.build_manifest(
            app,
            {
                "tag_name": "v0.4.61",
                "assets": [
                    asset("RustCordSetup-0.4.61.exe"),
                    asset("RustCordSetup-0.4.61-arm64.exe"),
                ],
            },
        )
        self.assertEqual(
            manifest["architecture"]["64bit"]["url"],
            "https://example.invalid/RustCordSetup-0.4.61.exe#/dl.zip",
        )
        self.assertNotIn("arm64", manifest["architecture"])
        self.assertNotIn("installer", manifest["architecture"]["64bit"])
        self.assertEqual(
            manifest["license"],
            {
                "identifier": "PolyForm-Noncommercial-1.0.0",
                "url": "https://github.com/VRonGitHub/RustCord/blob/main/LICENSE",
            },
        )
        self.assertEqual(manifest["checkver"], "github")
        # Initial hash still comes from the asset digest, not autoupdate.hash.
        self.assertEqual(manifest["architecture"]["64bit"]["hash"], H)
        self.assertEqual(
            manifest["autoupdate"]["architecture"]["64bit"],
            {
                "url": "https://example.invalid/RustCordSetup-$version.exe#/dl.zip",
                "hash": {"url": "$url.sha256"},
            },
        )
        self.assertIn("pre_install", manifest)
        self.assertIn("shortcuts", manifest)
        self.assertIn("notes", manifest)
        # Field order matches the upstream template.
        self.assertEqual(
            list(manifest),
            [
                "version",
                "description",
                "homepage",
                "license",
                "notes",
                "architecture",
                "pre_install",
                "shortcuts",
                "checkver",
                "autoupdate",
            ],
        )


class TestValidateMinimal(unittest.TestCase):
    def test_repo_only_is_valid(self):
        um.validate_app({"repo": "owner/name"})

    def test_missing_repo_fails(self):
        with self.assertRaises(um.UpdateError):
            um.validate_app({})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "no-slash"})

    def test_bad_arch_fails(self):
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "architectures": {"32bit": {}}})

    def test_rustcord_overrides_are_valid(self):
        um.validate_app(
            {
                "repo": "VRonGitHub/RustCord",
                "license": {"identifier": "PolyForm-Noncommercial-1.0.0", "url": "https://example.invalid/LICENSE"},
                "checkver": "github",
                "architectures": {"64bit": {"url_suffix": "#/dl.zip", "autoupdate_hash_url": "$url.sha256"}},
            }
        )

    def test_bad_license_and_checkver_fail(self):
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "license": {"url": "https://example.invalid"}})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "license": {"identifier": 42, "url": "https://example.invalid"}})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "license": 42})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "checkver": 42})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "checkver": ""})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "checkver": {}})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "checkver": {"github": 42}})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "architectures": {"64bit": {"autoupdate_hash_url": 42}}})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "architectures": {"64bit": {"autoupdate_hash_url": ""}}})
        with self.assertRaises(um.UpdateError):
            um.validate_app({"repo": "owner/name", "architectures": {"64bit": {"url_suffix": ""}}})

    def test_dict_form_checkver_passes_through(self):
        app = {"repo": "owner/name", "checkver": {"github": "https://github.com/owner/name"}}
        manifest = um.build_manifest(app, {"tag_name": "v1.0.0", "assets": [asset("a-x86_64-windows.zip")]})
        self.assertEqual(manifest["checkver"], {"github": "https://github.com/owner/name"})

    def test_missing_64bit_fails_when_arch_pinned(self):
        app = {"repo": "owner/name", "architectures": {"64bit": {"url_suffix": "#/dl.zip"}}}
        with self.assertRaises(um.UpdateError):
            um.build_manifest(app, {"tag_name": "v1.0.0", "assets": [asset("a-arm64.exe")]})

    def test_load_config_real_yaml(self):
        apps = um.load_config(Path(__file__).resolve().parents[1] / "config" / "repositories.yaml")
        rust = next(a for a in apps if a["repo"] == "VRonGitHub/RustCord")
        self.assertEqual(
            rust["license"],
            {
                "identifier": "PolyForm-Noncommercial-1.0.0",
                "url": "https://github.com/VRonGitHub/RustCord/blob/main/LICENSE",
            },
        )
        self.assertEqual(rust["checkver"], "github")
        self.assertEqual(list(rust["architectures"]), ["64bit"])
        self.assertEqual(rust["architectures"]["64bit"]["autoupdate_hash_url"], "$url.sha256")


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
        app = {"repo": "VRonGitHub/RustCord", "license": "PolyForm-Noncommercial-1.0.0"}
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

    def test_force_regenerates_same_version(self):
        # Same version, different template: without --force the manifest
        # is skipped; with --force it is rebuilt (e.g. checkver change).
        release = {"tag_name": "v0.4.59", "assets": [asset("RustCordSetup-0.4.59.exe")]}
        with tempfile.TemporaryDirectory() as tmp:
            bucket_dir = Path(tmp) / "bucket"
            with patch.object(um, "fetch_latest_release", return_value=release), patch.object(
                um, "fetch_repo_metadata", return_value={}
            ):
                self.assertTrue(um.update_app({"repo": "VRonGitHub/RustCord"}, "tok", bucket_dir, dry_run=False))
                self.assertFalse(
                    um.update_app({"repo": "VRonGitHub/RustCord", "checkver": "github"}, "tok", bucket_dir, dry_run=False)
                )
                self.assertTrue(
                    um.update_app({"repo": "VRonGitHub/RustCord", "checkver": "github"}, "tok", bucket_dir, dry_run=False, force=True)
                )
            written = json.loads((bucket_dir / "rustcord.json").read_text())
            self.assertEqual(written["checkver"], "github")
            self.assertEqual(written["version"], "0.4.59")


class TestMainNoToken(unittest.TestCase):
    def test_main_exits_1_without_token(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(um.main(["--config", "does-not-matter.yaml"]), 1)


if __name__ == "__main__":
    unittest.main()
