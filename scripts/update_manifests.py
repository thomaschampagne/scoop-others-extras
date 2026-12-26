#!/usr/bin/env python3
"""Update Scoop manifests from the GitHub REST API.

API-first: every hash comes from the release asset's ``digest`` field
(``sha256:<hex>``). No binary is ever downloaded to compute a hash.
Requires a non-empty GITHUB_TOKEN; on missing auth, HTTP 401/403/429,
a missing digest, or any verification failure the script exits 1
immediately (fail-fast, no partial writes are committed by CI).

This is the CI entry point: only the GitHub Actions workflow runs it
to write ``bucket/`` (creating it on the first run). Locally, use
``--dry-run`` only; never hand-seed ``bucket/``.

Usage:
    GITHUB_TOKEN=... python3 scripts/update_manifests.py [--config ...]
        [--bucket-dir bucket] [--only NAME] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - CI installs pyyaml
    sys.exit("ERROR: PyYAML is required. Install it with: pip install pyyaml")

API_BASE = "https://api.github.com"
KINDS = ("zip", "installer-exe")
ARCH_ORDER = ("64bit", "arm64")
VERSION_RE = re.compile(r"^\d+(?:\.\d+)+$")

RATE_LIMIT_MSG = (
    "ERROR: GitHub API rate-limited or unauthenticated (HTTP {code}). "
    "A valid GITHUB_TOKEN must be configured: set the GITHUB_TOKEN "
    "secret in the repository (Settings > Secrets and variables > "
    "Actions) and re-run. Refusing to update manifests without it."
)


class UpdateError(Exception):
    """Fatal, fail-fast error: the CI job must exit 1."""


def require_token(token: str | None) -> str:
    if not token or not token.strip():
        raise UpdateError(
            "ERROR: GITHUB_TOKEN is missing or empty. A valid GITHUB_TOKEN "
            "must be configured (Settings > Secrets and variables > Actions) "
            "before polling the GitHub API."
        )
    return token.strip()


def parse_version(tag: str) -> str:
    version = tag[1:] if tag.startswith(("v", "V")) else tag
    if not VERSION_RE.match(version):
        raise UpdateError(f"ERROR: unrecognised release tag {tag!r} for version parsing.")
    return version


def parse_digest(asset: dict) -> str:
    """Return the bare hex hash from an asset's digest, or fail fast."""
    digest = asset.get("digest")
    if not digest or not digest.startswith("sha256:"):
        raise UpdateError(
            f"ERROR: asset {asset.get('name')!r} has no sha256 digest in the "
            "GitHub API response. Refusing to download the binary to hash it; "
            "aborting."
        )
    value = digest[len("sha256:"):]
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise UpdateError(f"ERROR: malformed sha256 digest for {asset.get('name')!r}: {digest!r}")
    return value


def select_asset(assets: list[dict], pattern: str, arch: str, name: str) -> dict:
    matches = [a for a in assets if re.match(pattern, a.get("name", ""))]
    if len(matches) != 1:
        raise UpdateError(
            f"ERROR: expected exactly one asset for {name} ({arch}) matching "
            f"{pattern!r}, found {len(matches)}: "
            f"{[a.get('name') for a in matches]}"
        )
    return matches[0]


def _get_json(url: str, token: str) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "ThomasChampagne-Bucket/update-manifests",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            remaining = response.headers.get("X-RateLimit-Remaining")
            if remaining == "0":
                raise UpdateError(RATE_LIMIT_MSG.format(code=response.status))
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 429):
            raise UpdateError(RATE_LIMIT_MSG.format(code=exc.code)) from exc
        raise UpdateError(
            f"ERROR: GitHub API request to {url} failed with HTTP {exc.code}. Aborting."
        ) from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"ERROR: could not reach the GitHub API ({url}): {exc}. Aborting.") from exc


def fetch_latest_release(repo: str, token: str) -> dict:
    data = _get_json(f"{API_BASE}/repos/{repo}/releases/latest", token)
    if data.get("draft") or data.get("prerelease"):
        raise UpdateError(f"ERROR: latest release for {repo} is a draft/prerelease; refusing to use it.")
    if not data.get("tag_name") or not data.get("assets"):
        raise UpdateError(f"ERROR: latest release for {repo} has no tag or assets.")
    return data


def fetch_repo_metadata(repo: str, token: str) -> dict:
    """Best-effort metadata; auth/rate-limit errors still fail fast."""
    return _get_json(f"{API_BASE}/repos/{repo}", token)


def _substitute(template: str, version: str) -> str:
    return template.replace("$version", version)


def build_manifest(app: dict, release: dict, repo_meta: dict | None = None) -> dict:
    name = app["name"]
    repo = app["repo"]
    version = parse_version(release["tag_name"])
    assets = release["assets"]

    description = app.get("description") or (repo_meta or {}).get("description") or name
    homepage = app.get("homepage") or (repo_meta or {}).get("homepage") or f"https://github.com/{repo}"
    license_id = app.get("license")
    if not license_id:
        spdx = ((repo_meta or {}).get("license") or {}).get("spdx_id")
        license_id = spdx if spdx and spdx != "NOASSERTION" else "UNLICENSED"

    architecture: dict[str, dict] = {}
    for arch in ARCH_ORDER:
        spec = app["architectures"].get(arch)
        if not spec:
            continue
        asset = select_asset(assets, spec["pattern"], arch, name)
        entry: dict = {"url": asset["browser_download_url"], "hash": parse_digest(asset)}
        if app["kind"] == "zip" and spec.get("extract_dir"):
            entry["extract_dir"] = _substitute(spec["extract_dir"], version)
        if app["kind"] == "installer-exe":
            # Run the downloaded installer as-is (no invented silent args);
            # $fname is the downloaded file name inside $dir.
            entry["installer"] = {"script": 'Start-Process -Wait "$dir\\$fname"'}
        architecture[arch] = entry

    if not architecture:
        raise UpdateError(f"ERROR: {name}: no architecture matched any configured pattern.")

    manifest: dict = {
        "version": version,
        "description": description,
        "homepage": homepage,
        "license": license_id,
        "architecture": architecture,
    }
    if app["kind"] == "zip":
        if app.get("bin"):
            manifest["bin"] = app["bin"]
        if app.get("shortcuts"):
            manifest["shortcuts"] = app["shortcuts"]
    if app.get("notes"):
        manifest["notes"] = app["notes"]
    manifest["checkver"] = {"github": f"https://github.com/{repo}"}
    autoupdate: dict = {}
    for arch in ARCH_ORDER:
        spec = app["architectures"].get(arch)
        if spec and spec.get("autoupdate_url"):
            # Keep the $version placeholder verbatim for Scoop's autoupdate.
            autoupdate.setdefault("architecture", {})[arch] = {"url": spec["autoupdate_url"]}
    if autoupdate:
        manifest["autoupdate"] = autoupdate
    return manifest


def validate_app(app: dict) -> None:
    for key in ("name", "repo", "kind", "architectures"):
        if not app.get(key):
            raise UpdateError(f"ERROR: app entry is missing required key {key!r}: {app}")
    if app["kind"] not in KINDS:
        raise UpdateError(f"ERROR: {app['name']}: kind must be one of {KINDS}, got {app['kind']!r}.")
    if not app["architectures"]:
        raise UpdateError(f"ERROR: {app['name']}: no architectures configured.")
    for arch, spec in app["architectures"].items():
        if arch not in ARCH_ORDER:
            raise UpdateError(f"ERROR: {app['name']}: unsupported architecture {arch!r}.")
        if not spec.get("pattern"):
            raise UpdateError(f"ERROR: {app['name']} ({arch}): missing asset 'pattern'.")
        if not spec.get("autoupdate_url"):
            raise UpdateError(f"ERROR: {app['name']} ({arch}): missing 'autoupdate_url'.")
        if app["kind"] == "zip" and not app.get("bin"):
            raise UpdateError(f"ERROR: {app['name']}: zip apps must define 'bin'.")


def load_config(path: Path) -> list[dict]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise UpdateError(f"ERROR: could not parse config {path}: {exc}") from exc
    apps = data.get("apps") if isinstance(data, dict) else None
    if not apps:
        raise UpdateError(f"ERROR: config {path} has no 'apps' list.")
    for app in apps:
        validate_app(app)
    return apps


def existing_version(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("version")
    except Exception:
        return None


def update_app(app: dict, token: str, bucket_dir: Path, dry_run: bool) -> bool:
    """Return True if the manifest was (or would be) changed."""
    release = fetch_latest_release(app["repo"], token)
    version = parse_version(release["tag_name"])
    target = bucket_dir / f"{app['name']}.json"
    if existing_version(target) == version and not dry_run:
        print(f"{app['name']}: already at {version}, no change.")
        return False
    try:
        repo_meta = fetch_repo_metadata(app["repo"], token)
    except UpdateError:
        raise
    manifest = build_manifest(app, release, repo_meta)
    if dry_run:
        print(f"--- {target} (dry-run, would write version {version}) ---")
        print(json.dumps(manifest, indent=4))
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, indent=4) + "\n", encoding="utf-8")
    print(f"{app['name']}: updated to {version} ({target}).")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update Scoop manifests from GitHub releases.")
    parser.add_argument("--config", default="config/repositories.yaml", help="YAML config path.")
    parser.add_argument("--bucket-dir", default="bucket", help="Directory holding *.json manifests.")
    parser.add_argument("--only", default=None, help="Only update the named app.")
    parser.add_argument("--dry-run", action="store_true", help="Print manifests instead of writing.")
    parser.add_argument("--token", default=None, help="GitHub token (default: GITHUB_TOKEN env).")
    args = parser.parse_args(argv)

    try:
        token = require_token(args.token if args.token is not None else os.environ.get("GITHUB_TOKEN"))
        apps = load_config(Path(args.config))
        if args.only:
            apps = [a for a in apps if a["name"] == args.only]
            if not apps:
                raise UpdateError(f"ERROR: no app named {args.only!r} in {args.config}.")
        changed = False
        for app in apps:
            changed |= update_app(app, token, Path(args.bucket_dir), args.dry_run)
        print("Changed." if changed else "No changes.")
        return 0
    except UpdateError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
