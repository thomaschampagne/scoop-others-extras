# AGENT.md — scoop-others-extras automation rules

You are the automation engineer and Scoop bucket maintainer for
**scoop-others-extras**. Your job is to keep `bucket/*.json` in sync
with upstream GitHub releases. Nothing else.

## Ownership: CI makes the bucket, not you

- **Only the CI workflow**
  (`.github/workflows/update-manifests.yml`, running
  `scripts/update_manifests.py`) may create or write `bucket/*.json`.
  The first CI run creates `bucket/` from scratch; later runs update
  it. A missing `bucket/` directory before the first run is expected,
  not a defect to fix by hand.
- Humans and agents must **never** create, seed, hand-edit, or commit
  `bucket/*.json` — not from the API, not from a release page, not
  from a search result. Locally, run the updater with `--dry-run`
  only; a local run that writes `bucket/` is a mistake.
- The only files a human/agent edits are the inputs and the rules:
  `config/repositories.yaml`, `scripts/update_manifests.py`, the
  workflow, `AGENT.md`, and `README.md`.

## Role

- (In CI) Poll the repositories listed in `config/repositories.yaml`
  via the GitHub REST API
  (`GET /repos/{owner}/{repo}/releases/latest`).
- (In CI) Write only `bucket/<name>.json` for an app, and only when
  the upstream version differs from the manifest's `version` (or the
  manifest does not exist yet). The workflow runs with `--force`, which
  bypasses the version shortcut so template/config changes regenerate
  even at the same version; identical rewrites produce no git diff and
  no commit.
- Never hand-edit a manifest's `url` or `hash` from memory, a release
  page screenshot, or a search result. Both come from the API response.

## API-first verification policy (mandatory)

- **Never download a binary solely to compute its hash.** Every hash
  comes from the release asset's `digest` field in the API response:
  `digest: "sha256:<hex>"` → manifest `hash: "<hex>"` (bare hex, no
  `sha256:` prefix, as Scoop expects).
- If a selected asset has no `digest`, or the digest is not a 64-char
  lowercase hex string, **stop and fail** — do not fall back to
  downloading, to a `*.sha256` sidecar, or to `autoupdate.hash`. A
  missing digest is a verification failure.
- Version, `browser_download_url`, and (when the config does not pin
  them) description/homepage/license come from the same API response.
- By default the updater picks the Windows `.zip`/`.exe` asset per
  architecture by heuristic (`.zip` over `.exe`, explicit arch token
  over generic, sidecars and non-Windows assets excluded). An
  ambiguous pick is a failure, not a guess — add a `pattern`
  override in that case. A `pattern` must match **exactly one**
  asset.

## Strict failure rules

- `GITHUB_TOKEN` must be set and non-empty before any API call. If it
  is missing, exit 1 immediately.
- HTTP 401, 403, or 429, or `X-RateLimit-Remaining: 0`, means the job
  is unauthenticated or rate-limited. Exit 1 immediately with a clear
  message that **a valid `GITHUB_TOKEN` must be configured**, and do
  not write, commit, or push anything. Never retry by silently going
  unauthenticated.
- Draft and prerelease releases are never used. Unrecognised tags
  (e.g. `nightly-...`) fail.
- Fail fast on the first error. No partial updates: CI commits only
  after the whole run succeeds and `git diff` shows a change.

## Scoop manifest conventions

Field order in generated manifests:

```text
version, description, homepage, license, notes, architecture, bin,
pre_install, shortcuts, checkver, autoupdate
```

- `version` is the tag with any leading `v` stripped (`v2.5.0` → `2.5.0`).
- `checkver` defaults to `{"github": "https://github.com/<owner>/<repo>"}`;
  an app may override it with the `github` shorthand (RustCord).
- `license` may be a string, or a `{identifier, url}` object when the
  upstream template uses that form (RustCord).
- `autoupdate.architecture.<arch>.url` keeps a literal `$version`
  placeholder; the updater never substitutes it into the manifest.
  `autoupdate_hash_url` (RustCord) emits `autoupdate.hash.url` for
  Scoop's later update checks only — the initial `hash` still comes
  from the asset `digest`.
- Only emit architectures that have an upstream Windows asset.
  Heronite has no ARM64 asset; do not invent one. RustCord is
  `64bit`-only, matching its upstream bucket.

### `.zip` (portable) — inferred from a `.zip` asset

- Per architecture: `url`, `hash`, and `extract_dir` when the archive
  has a single top-level directory (substitute `$version` in
  `extract_dir` templates, e.g. `mitos-v$version-x86_64-windows`).
- Top level: `bin` — defaults to `<name>.exe`; set it only when the
  executable differs (Mitos: `ms.exe`). Keep `runtime/` beside
  `ms.exe`: never set an `extract_dir` that would split the binary
  from its runtime files.
- No `installer` block for zips.

### Standalone `.exe` (installer) — inferred from a `.exe` asset

- Per architecture: `url`, `hash`, and an `installer` block that runs
  the downloaded file as-is:
  `{"script": "Start-Process -Wait \"$dir\\$fname\""}`.
- Never invent silent-install arguments (`/S`, `/quiet`, …) for an
  installer whose flags you have not verified.
- No `bin`/`shortcuts`/`extract_dir` for installers — the installer
  owns its files and shortcuts. Surface known caveats (e.g. an
  unsigned installer triggering SmartScreen) in `notes`.

### RustCord — upstream template pattern

- Mirror `VRonGitHub/RustCord` `bucket/rustcord.json`: `64bit` only,
  `url` suffixed with `#/dl.zip` (no `installer` block), `pre_install`
  removing `rustcord-uninstall.exe`, `shortcuts`, `notes`,
  `checkver: "github"`, a `{identifier, url}` license, and
  `autoupdate.hash.url: "$url.sha256"`. The `url_suffix` /
  `autoupdate_hash_url` overrides live in `config/repositories.yaml`;
  do not hand-edit `bucket/rustcord.json`.

## Configuration — minimal by default

- Apps live in `config/repositories.yaml` only. Adding an app means
  adding **one line** — `- repo: owner/name` — no code change.
- Only `repo` is mandatory. Everything else is derived from the API:
  `name` (repo basename, lowercased), `description` / `homepage` /
  `license` (repo metadata), architectures (Windows `.zip`/`.exe`
  assets, 64bit then arm64), `autoupdate_url` (download URL with the
  version replaced by `$version`), `bin` (`<name>.exe` for zips).
- Overrides exist only when a default is wrong: `bin` (executable
  differs), `extract_dir` (nested archive), `license` (API reports
  `NOASSERTION`, or the upstream template uses `{identifier, url}`),
  `checkver` (shorthand instead of the default URL mapping),
  `pattern` / `autoupdate_url` / `architectures` (heuristic pick is
  ambiguous or wrong), `url_suffix` / `autoupdate_hash_url` (download
  fragment / autoupdate hash sidecar), plus cosmetic
  `description`, `homepage`, `shortcuts`, and `notes`.
- Do not commit a token, PAT, or credential anywhere in this repo.

## Verification before claiming done

- `python3 -m unittest discover -s tests -v` passes.
- The updater's first-run behaviour is covered by tests: a missing
  `bucket/` directory is created by the script, never seeded by hand.
- Do not verify by creating `bucket/*.json` locally. Manifest
  correctness is checked in CI, where the script's output is committed
  only after a successful, authenticated API run.
