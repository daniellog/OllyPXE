# Contributing to OllyPXE

Bug reports, documentation fixes and pull requests are welcome. Please open an issue before starting a large change
so we can agree on the approach.

## Ground rules

- Keep `olly_pxe.py` and `ollypxe/*` on the Python standard library only. CI and `scripts/` may use tools.
- Tests and examples must use documentation addresses (`192.0.2.0/24`) or loopback. Never commit real hostnames,
  addresses, credentials or tokens.
- Do not remove the note about Olly from `NOTICE` or the end of `README.md`.
- Report security problems privately — see [SECURITY.md](SECURITY.md), not a public issue.

## Development

See [AGENTS.md](../AGENTS.md) for layout, engineering directives and the test workflow. The quick version:

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s tests -v   # with OLLY_PXE_E2E=1 for real QEMU boots (see tests/README.md)
python3 scripts/update_toc.py              # after editing any Markdown heading
```

Pull the `dev` branch, work on a topic branch and open a pull request against `dev`. Keep commits focused, update the
docs in the same change as the code, and describe anything you could not test (Unraid, Portainer, a real Proxmox
host, real-LAN proxy DHCP).

## License

By contributing you agree that your contribution is licensed under the [Apache License 2.0](../LICENSE).
