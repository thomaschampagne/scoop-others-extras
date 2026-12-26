# ThomasChampagne-Bucket

An automated, custom [Scoop](https://scoop.sh) bucket. Scoop manifests
in [`bucket/`](bucket/) are generated from upstream GitHub releases by a
scheduled GitHub Actions workflow — no binary is ever downloaded just
to compute a hash: every hash comes from the release asset's `digest`
field in the GitHub API response.

## Apps

| App | Upstream | Type |
|---|---|---|
| `heronite` | [RafaelGoulartB/Heronite](https://github.com/RafaelGoulartB/Heronite) | Portable `.zip` (64-bit) |
| `mitos` | [mitos-editor/mitos](https://github.com/mitos-editor/mitos) | `.zip` (64-bit + ARM64) |
| `rustcord` | [VRonGitHub/RustCord](https://github.com/VRonGitHub/RustCord) | Installer `.exe` (64-bit + ARM64) |

## Install

```powershell
scoop bucket add thomaschampagne https://github.com/ThomasChampagne/ThomasChampagne-Bucket
scoop install thomaschampagne/heronite
scoop install thomaschampagne/mitos
scoop install thomaschampagne/rustcord
```

## How the automation works

1. **Config** — [`config/repositories.yaml`](config/repositories.yaml)
   lists the repositories to track. Each entry names the app, the
   upstream `owner/repo`, the asset `pattern` per architecture
   (`64bit` / `arm64`), and the Scoop `autoupdate` URL template.
   Add an app by adding one entry; no code change is needed.
2. **Poll** — The workflow
   [`.github/workflows/update-manifests.yml`](.github/workflows/update-manifests.yml)
   runs daily at 06:00 UTC and on demand (`workflow_dispatch`). It
   calls `GET /repos/{owner}/{repo}/releases/latest`, compares the
   tag with the manifest's `version`, and, when a new version exists,
   rewrites `bucket/<name>.json` from the API response:
   version, homepage, license, download URLs, and the SHA-256 from
   each asset's `digest` field. `.zip` apps get `bin`/`extract_dir`/
   `shortcuts`; standalone `.exe` installers get an `installer` block.
   The first run creates `bucket/` from scratch.
3. **Commit** — Changed manifests are committed and pushed
   automatically (`chore(bucket): update manifests`).

`bucket/` is made by CI, not by hand. Do not create, seed, or edit
`bucket/*.json` manually — a missing `bucket/` before the first CI
run is expected. To preview what CI would generate, run locally
with `--dry-run` only (it writes nothing):

```powershell
$env:GITHUB_TOKEN = "<your token>"
pip install pyyaml
python3 scripts/update_manifests.py --dry-run
```

## Configuring `GITHUB_TOKEN` (required)

The workflow fails immediately — exit 1, no partial writes — if
`GITHUB_TOKEN` is missing or the API returns HTTP 401/403/429. Set it
as a repository secret so the daily poll stays authenticated and does
not hit the unauthenticated rate limit:

1. Create a fine-grained personal access token on GitHub with
   read-only access to public repositories (no scopes are needed for
   public release polling, but the token must be valid).
2. In this repository: **Settings → Secrets and variables → Actions →
   New repository secret**, name it `GITHUB_TOKEN`, paste the token.
3. Re-run the workflow from the **Actions** tab if a run failed with
   the rate-limit message.

Never commit a token to this repository.

## Rules for contributors and agents

See [`AGENT.md`](AGENT.md) for the API-first verification policy,
manifest formatting conventions (`.zip` vs `.exe`), and the strict
failure rules for rate limits.

## Tests

```powershell
pip install pyyaml
python3 -m unittest discover -s tests -v
```
