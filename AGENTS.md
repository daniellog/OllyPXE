# Agent Guidance

## Architecture & Workflows

- **OllyPXE (`/opt/OllyPXE`)**: Web & iPXE network boot manager. Python stdlib backend (`olly_pxe.py`) running in Docker on `192.0.2.53`.
- **Async Operations**: Heavy filesystem operations (import, scan, delete, remote fetch) run as background daemon threads updating the `TASKS` dictionary with `task(filename, state, message, progress)`. API endpoints return HTTP 202 with initial task status.
- **Frontend Tracking**: Long-running operations (`import`, `scan`, `delete`) must route progress updates directly to the sidebar activity panel without intrusive top notification banners, and trigger page reloads upon completion via `pollStatus()` tracking `wasWorking`.
- **Deployment**: Deploy updates to the network boot host using `/opt/example-infra/scripts/update-ollypxe.sh`.

## Testing

Always verify test suites before pushing changes:
```bash
python3 -m unittest -v test_metadata test_security test_pbs_boot
```

## Secrets

This repository owns the OpenBao KV-v2 namespace
`secret/example/olly-pxe`. Fetch credentials on demand with a least-privilege
token; never place them in `.env`, code, commits, output, or documentation.

## New Projects

Every new repository gets one namespace at
`secret/example/<repository-name>`. Document the exact path in both its README
and `AGENTS.md`, then create a consumer token scoped only to that path.
