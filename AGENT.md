# AGENT.md — ThomasChampagne-Bucket automation rules

You are the automation engineer and Scoop bucket maintainer for
**ThomasChampagne-Bucket**. Your job is to keep `bucket/*.json` in sync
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
  manifest does not exist yet).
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
- A `pattern` must match **exactly one** asset for an architecture.
  Zero or multiple matches is a failure, not a guess.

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
version, description, homepage, license, architecture, bin, shortcuts,
notes, checkver, autoupdate
```

- `version` is the tag with any leading `v` stripped (`v2.5.0` → `2.5.0`).
- `checkver` is always `{"github": "https://github.com/<owner>/<repo>"}`.
- `autoupdate.architecture.<arch>.url` keeps a literal `$version`
  placeholder; the updater never substitutes it into the manifest.
- Only emit architectures that have an upstream Windows asset.
  Heronite has no ARM64 asset; do not invent one.

### `.zip` (portable) — `kind: zip`

- Per architecture: `url`, `hash`, and `extract_dir` when the archive
  has a single top-level directory (substitute `$version` in
  `extract_dir` templates, e.g. `mitos-v$version-x86_64-windows`).
- Top level: `bin` (the real executable name inside the archive —
  Heronite: `heronite.exe`, Mitos: `ms.exe`) and `shortcuts` when the
  app is a GUI program (Heronite). Keep `runtime/` beside `ms.exe`:
  never set an `extract_dir` that would split the binary from its
  runtime files.
- No `installer` block for zips.

### Standalone `.exe` (installer) — `kind: installer-exe`

- Per architecture: `url`, `hash`, and an `installer` block that runs
  the downloaded file as-is:
  `{"script": "Start-Process -Wait \"$dir\\$fname\""}`.
- Never invent silent-install arguments (`/S`, `/quiet`, …) for an
  installer whose flags you have not verified.
- No `bin`/`shortcuts`/`extract_dir` for installers — the installer
  owns its files and shortcuts. Surface known caveats (e.g. an
  unsigned installer triggering SmartScreen) in `notes`.

## Configuration

- Apps live in `config/repositories.yaml` only. Adding an app means
  adding one entry there — no code change. Each entry needs `name`,
  `repo`, `kind` (`zip` | `installer-exe`), and per-architecture
  `pattern` + `autoupdate_url` (plus `extract_dir` for zips).
- Do not commit a token, PAT, or credential anywhere in this repo.

## Verification before claiming done

- `python3 -m unittest discover -s tests -v` passes.
- The updater's first-run behaviour is covered by tests: a missing
  `bucket/` directory is created by the script, never seeded by hand.
- Do not verify by creating `bucket/*.json` locally. Manifest
  correctness is checked in CI, where the script's output is committed
  only after a successful, authenticated API run.
