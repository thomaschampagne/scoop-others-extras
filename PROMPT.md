
Act as an expert automation engineer and Scoop bucket maintainer. Build the repository **ThomasChampagne-Bucket**, an automated custom Scoop bucket hosted on GitHub.

### 1. Default Target Repositories (YAML Config)
Create a YAML configuration file listing these 3 default repositories to track:
- **heronite** (game launcher for Steam, GOG, Epic, EA Origin)
- **Mitos** (modal text editor, Helix alternative)
- **RustCord** (open-source Discord client written in Rust)

### 2. GitHub Actions CI Workflow (YAML)
Create a scheduled and manually triggerable GitHub Actions workflow that:
- Polls each configured GitHub repository via the **GitHub REST API** (`/releases/latest`).
- Compares the latest release tag/version against the existing Scoop manifest in `bucket/`.
- Fetches all required metadata directly from the GitHub API without downloading full binaries just to compute hashes:
  - Extracts the **SHA-256 hash** directly from the asset's `digest` field in the API response.
  - Retrieves version, homepage URL, license, and asset download URLs.
- Supports both `.zip` archives and standalone `.exe` files, adapting the Scoop manifest structure (`bin`, `extract_dir`, `shortcuts`, `architecture` blocks for 64-bit / ARM64) according to the official Scoop manifest specification.
- Updates the manifest JSON in `bucket/` and commits/pushes changes automatically when a new version is detected.
- **Strict Error Handling**:
  - Check for GitHub API rate-limit errors (HTTP 403/429) or missing authentication.
  - If rate-limited or verification fails, **fail the CI job immediately** (`exit 1`) and print a clear error message stating that a valid `GITHUB_TOKEN` must be configured.

### 3. Required Documentation Files
Generate the following files in the repository:
- **`AGENT.md`**: Define the AI agent's role, rules, API-first verification policy (never download binaries solely for hashing when `digest` is available), Scoop manifest formatting conventions (`.zip` vs `.exe`), and strict failure rules for rate limits.
- **`README.md`**: Document the purpose of **ThomasChampagne-Bucket**, how to add the bucket and install apps via Scoop, how the YAML config and GitHub API automation work, and how to configure `GITHUB_TOKEN` to avoid rate limits.
