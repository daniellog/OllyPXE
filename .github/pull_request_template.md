## Summary

<!-- What changes and why. Link any related issue. -->

## Checks

- [ ] `python3 -m unittest discover -s tests -v` passes
- [ ] `python3 scripts/update_toc.py` run if any Markdown heading changed
- [ ] Tests added or updated for behaviour changes (`tests/test_packaging.py` for packaging / `OLLY_PXE_*` / doc links, `tests/test_boot_chain.py` for firmware)
- [ ] Docs updated in the same change
- [ ] No real hostnames, addresses, credentials or site data committed

## Untested

<!-- Anything you could not run: Unraid, Portainer, a real Proxmox host, real-LAN proxy DHCP, QEMU boots. -->
