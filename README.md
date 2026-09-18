# Content Engine

AI-powered backend for automated video content generation.

## Project Structure

- contracts/ — Shared Pydantic contracts and schemas.
- graph/ — Pipeline graph definitions.
- orchestrator/ — Workflow orchestration.
- registry/ — Shared profiles and metadata.
- providers/ — AI provider integrations.
- fixtures/ — Test fixtures.
- runbooks/ — Operational documentation.
- dashboards/ — Monitoring assets.
- configs/runs/ — Runtime configuration.


## Setup

### Install uv

https://docs.astral.sh/uv/

### Install FFmpeg on Windows

FFmpeg binaries are not bundled. Both `ffmpeg` and `ffprobe` must resolve
from `PATH` in the PowerShell session that runs tests or workflows.

```powershell
winget install --id Gyan.FFmpeg -e
# Open a new PowerShell session after installation, then verify:
Get-Command ffmpeg, ffprobe
```

For a manually unpacked build, add its `bin` directory to your user `PATH`.
The repository provides a fail-fast prerequisite check:

```powershell
python scripts/check_prerequisites.py
```

### Reproduce the offline verification in a new PowerShell session

From the repository root, with Docker running and FFmpeg already on `PATH`:

```powershell
docker compose --env-file .env.example up -d
uv sync --frozen
. .\.venv\Scripts\Activate.ps1
python scripts/check_prerequisites.py
python -m pytest -q
python scripts/contract_lint.py
python scripts/graph_lint.py
$runId = "offline_bootstrap_$(Get-Date -Format 'yyyyMMdd_HHmmss')"
python -m cli run --config configs/runs/offline_synthetic.yaml --run-id $runId --timeout-seconds 180 --test-approve
```

The compose and application defaults use `127.0.0.1` plus the values in
`.env.example`. The workflow command remains dry-run/stub-only and sends an
explicit test approval for the generated S60 hash.

### Clone

```bash
git clone <repo>
cd content-engine
```

### Create virtual environment

```bash
uv venv
```

### Install dependencies

```bash
uv sync
```

### Run tests

```bash
uv run pytest
```

### Run the application

```bash
uv run python main.py
```
