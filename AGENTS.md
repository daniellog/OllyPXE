# Agent Guidance

## Secrets

This repository owns the OpenBao KV-v2 namespace
`secret/example/olly-pxe`. Fetch credentials on demand with a least-privilege
token; never place them in `.env`, code, commits, output, or documentation.

## New Projects

Every new repository gets one namespace at
`secret/example/<repository-name>`. Document the exact path in both its README
and `AGENTS.md`, then create a consumer token scoped only to that path.