#!/usr/bin/env python3
"""Update Scoop manifests from the GitHub REST API.

API-first: every hash comes from the release asset's ``digest`` field
(``sha256:<hex>``). No binary is ever downloaded to compute a hash.
Requires a non-empty GITHUB_TOKEN; on missing auth, HTTP 401/403/429,
a missing digest, or any verification failure the script exits 1
immediately (fail-fast, no partial writes are committed by CI).

Minimal config: only ``repo`` is required per app. Everything else is
derived from the API — name (repo basename, lowercased), description /
homepage / license (repo metadata), architectures (Windows ``.zip`` /
``.exe`` assets, tried as 64bit then arm64), ``autoupdate_url`` (from
the download URL), ``bin`` (``<name>.exe`` for zips), and kind (from
the asset extension). Overrides exist only for when a default is wrong:
``bin``, ``extract_dir``, ``license`` (string or ``{identifier, url}``),
``pattern``, ``autoupdate_url``, ``checkver``, ``autoupdate_hash_url``.
 Portable executable overrides can add a Scoop download fragment via
 ``url_suffix``.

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
ARCH_ORDER = ("64bit", "arm64")
VERSION_RE = re.compile(r"^\d+(?:\.\d+)+$")

RATE_LIMIT_MSG = (
    "ERROR: GitHub API rate-limited or unauthenticated (HTTP {code}). "
    "A valid GITHUB_TOKEN must be configured: set the GITHUB_TOKEN "
    "secret in the repository (Settings > Secrets and variables > "
    "Actions) and re-run. Refusing to update manifests without it."
)

_SIDECAR_SUFFIXES = (".sha256", ".sig", ".minisig", ".zsync", ".checksum", ".md5", ".txt")
_NON_WINDOWS_TOKENS = ("linux", "macos", "darwin", "osx", "android", "ios", "freebsd", "appimage")
_ARCH_TOKENS = {
    "64bit": ("x86_64", "x86-64", "amd64", "x64", "win64", "64bit", "windows-x86", "win-x86"),
    "arm64": ("aarch64", "arm64", "armv8"),
}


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
    """Override selection: a pattern must match exactly one asset."""
    matches = [a for a in assets if re.match(pattern, a.get("name", ""))]
    if len(matches) != 1:
        raise UpdateError(
            f"ERROR: expected exactly one asset for {name} ({arch}) matching "
            f"{pattern!r}, found {len(matches)}: "
            f"{[a.get('name') for a in matches]}"
        )
    return matches[0]


def _is_windows_asset(asset_name: str) -> bool:
    lower = asset_name.lower()
    if lower == "sha256sums" or lower.endswith(_SIDECAR_SUFFIXES):
        return False
    if not lower.endswith((".zip", ".exe")):
        return False
    return not any(token in lower for token in _NON_WINDOWS_TOKENS)


def _has_token(asset_name: str, tokens: tuple[str, ...]) -> bool:
    lower = asset_name.lower()
    return any(token in lower for token in tokens)


def select_asset_heuristic(assets: list[dict], arch: str, name: str) -> dict | None:
    """Pick the Windows asset for ``arch`` without config.

    Returns None when there is no candidate (the caller skips the
    architecture). Prefers ``.zip`` over ``.exe`` (portable over
    installer) and explicit architecture tokens over generic names;
    a tie between equally preferred candidates is an error, not a guess.
    """
    scored: list[tuple[tuple[int, int], dict]] = []
    for asset in assets:
        asset_name = asset.get("name", "")
        if not _is_windows_asset(asset_name):
            continue
        if arch == "arm64":
            if not _has_token(asset_name, _ARCH_TOKENS["arm64"]):
                continue
        elif _has_token(asset_name, _ARCH_TOKENS["arm64"]):
            continue
        score = (
            0 if asset_name.lower().endswith(".zip") else 1,
            0 if _has_token(asset_name, _ARCH_TOKENS[arch]) else 1,
        )
        scored.append((score, asset))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0])
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        raise UpdateError(
            f"ERROR: ambiguous Windows {arch} assets for {name}: "
            f"{[a.get('name') for _, a in scored]}. Add a 'pattern' override "
            f"for {arch} in config/repositories.yaml."
        )
    return scored[0][1]


def derive_autoupdate_url(url: str, version: str) -> str:
    """Turn a concrete download URL into a $version template."""
    return url.replace(f"v{version}", "v$version").replace(version, "$version")


def default_name(repo: str) -> str:
    return repo.rsplit("/", 1)[-1].lower()


def _resolve_extract_dir(app: dict, arch: str, spec: dict) -> str | None:
    if spec.get("extract_dir"):
        return spec["extract_dir"]
    top = app.get("extract_dir")
    if isinstance(top, str):
        return top
    if isinstance(top, dict):
        return top.get(arch)
    return None


def _get_json(url: str, token: str) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "scoop-others-extras/update-manifests",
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
    repo = app["repo"]
    name = app.get("name") or default_name(repo)
    version = parse_version(release["tag_name"])
    assets = release["assets"]

    description = app.get("description") or (repo_meta or {}).get("description") or name
    homepage = app.get("homepage") or (repo_meta or {}).get("homepage") or f"https://github.com/{repo}"
    license_id = app.get("license")
    if not license_id:
        spdx = ((repo_meta or {}).get("license") or {}).get("spdx_id")
        license_id = spdx if spdx and spdx != "NOASSERTION" else "UNLICENSED"

    arch_config = app.get("architectures") or {}
    archs_to_try = list(ARCH_ORDER) if not arch_config else [a for a in ARCH_ORDER if a in arch_config]

    architecture: dict[str, dict] = {}
    autoupdate_templates: dict[str, dict] = {}
    has_zip = False
    for arch in archs_to_try:
        spec = arch_config.get(arch) or {}
        if spec.get("pattern"):
            asset = select_asset(assets, spec["pattern"], arch, name)
        else:
            asset = select_asset_heuristic(assets, arch, name)
            if asset is None:
                if arch_config:
                    raise UpdateError(f"ERROR: no Windows {arch} asset found for {name}.")
                continue  # implicit try: upstream may not publish this arch
        entry: dict = {"url": asset["browser_download_url"], "hash": parse_digest(asset)}
        url_suffix = spec.get("url_suffix")
        if url_suffix:
            entry["url"] += url_suffix
        if asset["name"].lower().endswith(".zip"):
            has_zip = True
            extract_dir = _resolve_extract_dir(app, arch, spec)
            if extract_dir:
                entry["extract_dir"] = _substitute(extract_dir, version)
        elif not url_suffix:  # standalone .exe installer: run the download as-is
            entry["installer"] = {"script": 'Start-Process -Wait "$dir\\$fname"'}
        architecture[arch] = entry
        autoupdate_url = spec.get("autoupdate_url") or derive_autoupdate_url(
            asset["browser_download_url"], version
        )
        if url_suffix:
            autoupdate_url += url_suffix
        autoupdate_entry: dict = {"url": autoupdate_url}
        hash_url = spec.get("autoupdate_hash_url")
        if hash_url:
            autoupdate_entry["hash"] = {"url": hash_url}
        autoupdate_templates[arch] = autoupdate_entry

    if not architecture:
        raise UpdateError(f"ERROR: {name}: no Windows asset found for any architecture.")

    manifest: dict = {
        "version": version,
        "description": description,
        "homepage": homepage,
        "license": license_id,
    }
    if app.get("notes"):
        manifest["notes"] = app["notes"]
    manifest["architecture"] = architecture
    if has_zip:
        manifest["bin"] = app.get("bin") or f"{name}.exe"
    if app.get("pre_install"):
        manifest["pre_install"] = app["pre_install"]
    if app.get("shortcuts"):
        manifest["shortcuts"] = app["shortcuts"]
    manifest["checkver"] = app.get("checkver") or {"github": f"https://github.com/{repo}"}
    manifest["autoupdate"] = {"architecture": autoupdate_templates}
    return manifest


def validate_app(app: dict) -> None:
    """Only ``repo`` is mandatory; every other field is a fallback/override."""
    if not app.get("repo") or "/" not in app["repo"]:
        raise UpdateError(f"ERROR: app entry needs a 'repo' in owner/name form: {app}")
    license = app.get("license")
    if isinstance(license, dict):
        if not isinstance(license.get("identifier"), str) or not license["identifier"]:
            raise UpdateError(f"ERROR: {app['repo']}: 'license' mapping needs a non-empty 'identifier'.")
        if not isinstance(license.get("url"), str) or not license["url"]:
            raise UpdateError(f"ERROR: {app['repo']}: 'license' mapping needs a non-empty 'url'.")
    elif license is not None and (not isinstance(license, str) or not license):
        raise UpdateError(f"ERROR: {app['repo']}: 'license' must be a non-empty string or mapping.")
    checkver = app.get("checkver")
    if isinstance(checkver, str) and not checkver:
        raise UpdateError(f"ERROR: {app['repo']}: 'checkver' must be a non-empty string.")
    if isinstance(checkver, dict) and (
        not checkver or not all(isinstance(v, str) and v for v in checkver.values())
    ):
        raise UpdateError(f"ERROR: {app['repo']}: 'checkver' mapping needs non-empty string values.")
    if checkver is not None and not isinstance(checkver, (str, dict)):
        raise UpdateError(f"ERROR: {app['repo']}: 'checkver' must be a string or mapping.")
    arch_config = app.get("architectures")
    if arch_config is not None:
        if not isinstance(arch_config, dict):
            raise UpdateError(f"ERROR: {app['repo']}: 'architectures' must be a mapping.")
        for arch, spec in arch_config.items():
            if arch not in ARCH_ORDER:
                raise UpdateError(f"ERROR: {app['repo']}: unsupported architecture {arch!r}.")
            if not isinstance(spec, dict):
                raise UpdateError(f"ERROR: {app['repo']} ({arch}): must be a mapping of overrides.")
            url_suffix = spec.get("url_suffix")
            if url_suffix is not None and (not isinstance(url_suffix, str) or not url_suffix):
                raise UpdateError(f"ERROR: {app['repo']} ({arch}): url_suffix must be a non-empty string.")
            hash_url = spec.get("autoupdate_hash_url")
            if hash_url is not None and (not isinstance(hash_url, str) or not hash_url):
                raise UpdateError(f"ERROR: {app['repo']} ({arch}): autoupdate_hash_url must be a non-empty string.")
    extract_dir = app.get("extract_dir")
    if isinstance(extract_dir, dict):
        for arch in extract_dir:
            if arch not in ARCH_ORDER:
                raise UpdateError(f"ERROR: {app['repo']}: unsupported extract_dir arch {arch!r}.")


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


def update_app(app: dict, token: str, bucket_dir: Path, dry_run: bool, force: bool = False) -> bool:
    """Return True if the manifest was (or would be) changed."""
    release = fetch_latest_release(app["repo"], token)
    version = parse_version(release["tag_name"])
    name = app.get("name") or default_name(app["repo"])
    target = bucket_dir / f"{name}.json"
    if existing_version(target) == version and not dry_run and not force:
        print(f"{name}: already at {version}, no change.")
        return False
    repo_meta = fetch_repo_metadata(app["repo"], token)
    manifest = build_manifest(app, release, repo_meta)
    if dry_run:
        print(f"--- {target} (dry-run, would write version {version}) ---")
        print(json.dumps(manifest, indent=4))
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, indent=4) + "\n", encoding="utf-8")
    print(f"{name}: updated to {version} ({target}).")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update Scoop manifests from GitHub releases.")
    parser.add_argument("--config", default="config/repositories.yaml", help="YAML config path.")
    parser.add_argument("--bucket-dir", default="bucket", help="Directory holding *.json manifests.")
    parser.add_argument("--only", default=None, help="Only update the named app.")
    parser.add_argument("--dry-run", action="store_true", help="Print manifests instead of writing.")
    parser.add_argument("--force", action="store_true", help="Regenerate even when the version is unchanged (template/config changes).")
    parser.add_argument("--token", default=None, help="GitHub token (default: GITHUB_TOKEN env).")
    args = parser.parse_args(argv)

    try:
        token = require_token(args.token if args.token is not None else os.environ.get("GITHUB_TOKEN"))
        apps = load_config(Path(args.config))
        if args.only:
            apps = [a for a in apps if (a.get("name") or default_name(a["repo"])) == args.only]
            if not apps:
                raise UpdateError(f"ERROR: no app named {args.only!r} in {args.config}.")
        changed = False
        for app in apps:
            changed |= update_app(app, token, Path(args.bucket_dir), args.dry_run, args.force)
        print("Changed." if changed else "No changes.")
        return 0
    except UpdateError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
