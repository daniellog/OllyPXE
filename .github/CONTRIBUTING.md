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
OLLY_PXE_E2E=1 python3 -m unittest tests.e2e.test_qemu_boot -v   # real QEMU boots (see tests/README.md)
python3 scripts/update_toc.py              # after editing any Markdown heading
```

Work on a topic branch and open a pull request against `main`. Keep commits focused, update the
docs in the same change as the code, and describe anything you could not test (Unraid, Portainer, a real Proxmox
host, real-LAN proxy DHCP).

`main` requires the pull request checks to pass. Each job runs only when the pull request touches the files it
covers: the unit tests, secret scan and code scanning always run; the QEMU boot, container image, Python lint
and installer jobs run when the code, boot files, packaging or image inputs change.

## AI-assisted contributions

Parts of OllyPXE were developed with the help of large language models (LLMs). Pull requests produced or
assisted by LLMs are welcome under the same rules as any other contribution: the tests must pass, a human
submitter is responsible for the change and understands it, and the pull request should say that an LLM was used.

## License

By contributing you agree that your contribution is licensed under the [Apache License 2.0](../LICENSE).
