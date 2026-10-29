# Agent Guidance

## Architecture & Workflows

- **OllyPXE (`/opt/OllyPXE`)**: Web & iPXE network boot manager. Python stdlib backend (`olly_pxe.py`) running in Docker on `192.0.2.53`.
- **Async Operations**: Heavy filesystem operations (import, scan, delete, remote fetch) run as background daemon threads updating the `TASKS` dictionary with `task(filename, state, message, progress)`. API endpoints return HTTP 202 with initial task status.
- **Frontend Tracking**: Long-running operations (`import`, `scan`, `delete`) must route progress updates directly to the sidebar activity panel without intrusive top notification banners, and trigger page reloads upon completion via `pollStatus()` tracking `wasWorking`.
- **Deployment**: Deploy updates to the network boot host using `/opt/example-infra/scripts/update-ollypxe.sh`.
- **Windows SMB execution**: Windows media is extracted mode `0644`, and Samba maps Windows `GENERIC_EXECUTE` to the Unix `x` bit. `smb-pxe.conf` must keep `acl allow execute always = yes` under `[isos]`, otherwise WinPE `setup.exe` fails with `Access is denied.` The SMB container reads its config at start; apply changes with `docker restart olly-pxe-smb` (or `docker kill -s HUP olly-pxe-smb` after editing the mounted copy).

## Boot Menu Testing (pxe-test, VM 129)

- Boot the test VM with `qm start 129` on `root@192.0.2.23` (monitor: `qm monitor 129`).
- iPXE category hotkeys (`A`/`O`/`U`/`L`/`F`) jump straight into that category; a following `Enter` boots the category's *default* item, it does not confirm a highlight. Select a non-default image with `qm sendkey 129 o`, then `down` per item, then `ret`.
- To skip navigation entirely, temporarily set `enabled=false` for the unwanted profiles in `/var/lib/olly-pxe/profiles.json` on `192.0.2.53` so the wanted ISO becomes `os_items[0]` (menu default). Always restore the file after testing.
- Screen/OCR capture: `qm monitor 129 screendump` → PNG → `tesseract` on `192.0.2.26`.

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
