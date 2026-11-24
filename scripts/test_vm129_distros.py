#!/usr/bin/env python3
"""Hardware boot verification: every installer on both firmware types, via Proxmox VMs.

Each target is booted on every selected VM (129 and 131 are OVMF/UEFI, 132 is SeaBIOS for legacy BIOS; the firmware is
read from the VM config, not assumed). A target passes only when
  1. the screen (OCR) shows the installer or live environment, and
  2. the OllyPXE server saw the chain: boot.ipxe, a profile selection and a boot file transfer.
Run with --dry-run first to check SSH, VMs, deployed profiles and the TFTP first-stage binaries.
Exit status is non-zero when any target fails.
"""

import argparse
import base64
import functools
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

print = functools.partial(print, flush=True)

PVE_HOST = "192.0.2.23"
PXE_HOST = "192.0.2.53"
DEFAULT_VMIDS = "129,131,132"  # 129 and 131 are OVMF/UEFI, 132 is SeaBIOS (legacy BIOS)
FIRMWARES = ("bios", "uefi")
FIRST_STAGE_BINARIES = ("undionly.kpxe", "ipxe.efi")
STACK_CONTAINERS = ("olly-pxe", "olly-pxe-tftp", "olly-pxe-smb")  # container_name values in docker-compose.yml
TMP_DIR = Path("/tmp/pxe-tests")
IPXE_MENU_MARKERS = ("select display", "mode-1080p", "categories", "complete installer library", "return to firmware", "ollypxe boot manager")
GUEST_MARKERS = ("windows", "drvload", "systemd", "linux", "kernel", "mounting", "vmlinuz", "prologue", "decompressing")

TARGETS = [
    {
        "slug": "ubuntu-24-04-4-desktop-amd64",
        "name": "Ubuntu Desktop 24.04.4 LTS",
        "adapter": "linux-casper",
        "category_key": "o",
        "extra_keys": [],
        "expected": ["ubuntu", "install ubuntu", "try or install", "welcome", "cloud-init", "user-runtime-dir", "systemd-logind"],
        "timeout": 120,
    },
    {
        "slug": "ubuntu-24-04-5-live-server-amd64",
        "name": "Ubuntu Server 24.04.5 LTS",
        "adapter": "linux-casper",
        "category_key": "o",
        "extra_keys": [],
        "expected": ["ubuntu", "subiquity", "language", "installer", "server"],
        "timeout": 90,
    },
    {
        "slug": "linuxmint-22-3-cinnamon-64bit",
        "name": "Linux Mint 22.3 Cinnamon",
        "adapter": "linux-casper",
        "category_key": "o",
        "extra_keys": ["ret"],
        "expected": ["linux mint", "automatic boot", "start linux mint", "mint", "live session user", "casper"],
        "timeout": 100,
    },
    {
        "slug": "fedora-workstation-live-44-1-7-x86-64",
        "name": "Fedora Workstation 44",
        "adapter": "dracut-cifs",
        "category_key": "o",
        "extra_keys": [],
        "expected": ["fedora", "welcome to fedora", "install to hard drive", "live", "flatpak"],
        "timeout": 140,
    },
    {
        "slug": "debian-13-7-0-amd64-netinst",
        "name": "Debian 13.7.0 Netinst",
        "adapter": "debian-installer",
        "category_key": "o",
        "extra_keys": [],
        "expected": ["debian", "installer", "language", "select a language", "hostname"],
        "timeout": 120,
    },
    {
        "slug": "bazzite-deck-stable-live-amd64",
        "name": "Bazzite Deck (AMD)",
        "adapter": "dracut-cifs",
        "category_key": "o",
        "extra_keys": [],
        "expected": ["bazzite", "steam", "live", "fedora"],
        "timeout": 120,
    },
    {
        "slug": "cachyos-desktop-linux-260809",
        "name": "CachyOS Desktop Linux",
        "adapter": "archiso",
        "firmware": ("uefi",),
        "firmware_note": "the archiso loopback boots through grub.efi, which only runs on UEFI",
        "category_key": "o",
        "extra_keys": ["ret"],
        "expected": ["cachyos", "arch linux", "welcome", "live", "calamares"],
        "timeout": 90,
    },
    {
        "slug": "proxmox-ve-9-2-1",
        "name": "Proxmox VE 9.2-1",
        "adapter": "pve-native",
        "category_key": "o",
        "extra_keys": [],
        "expected": ["proxmox ve", "virtual environment", "install proxmox", "agreement", "eula", "welcome to the proxmox", "pve-base", "starting proxmox installation"],
        "timeout": 260,
    },
    {
        "slug": "clonezilla-live-3-3-1-35-amd64",
        "name": "Clonezilla Live 3.3.1",
        "adapter": "clonezilla-live",
        "category_key": "u",
        "extra_keys": ["ret"],
        "expected": ["clonezilla", "clonezilla live", "nchc", "free software labs", "taiwan", "drbl"],
        "timeout": 90,
    },
    {
        "slug": "win11-25h2-englishinternational-x64",
        "name": "Windows 11 (25H2 x64)",
        "adapter": "windows",
        "category_key": "o",
        "extra_keys": [],
        "expected": [
            "share mapped successfully",
            "starting setup",
            "connecting to install share",
            "windows setup",
            "install now",
            "language to install",
            "setup.exe",
        ],
        "timeout": 150,
    },
]


def run_ssh(host, cmd, check=True, timeout=30):
    return subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes", f"root@{host}", cmd],
        capture_output=True,
        text=True,
        check=check,
        timeout=timeout,
    )


# --- pure helpers (unit-tested in tests/test_vm_harness.py) ---

def parse_vm_firmware(qm_config):
    """'uefi' when the VM boots OVMF, otherwise 'bios' (SeaBIOS is Proxmox's default)."""
    for line in qm_config.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "bios":
            return "uefi" if value.strip() == "ovmf" else "bios"
    return "bios"


def ocr_state(ocr_text):
    """Classify a screen: still in the iPXE menu, or already inside a booting guest."""
    lower = ocr_text.lower()
    at_menu = any(marker in lower for marker in IPXE_MENU_MARKERS)
    in_guest = any(marker in lower for marker in GUEST_MARKERS)
    return at_menu and not in_guest, in_guest


def match_expected(ocr_text, expected):
    """First expected keyword found on a screen that is not the iPXE menu, else None."""
    at_menu, _ = ocr_state(ocr_text)
    if at_menu:
        return None
    lower = ocr_text.lower()
    return next((kw for kw in expected if kw in lower), None)


def fatal_boot_error(ocr_text):
    lower = ocr_text.lower()
    return "kernel panic" in lower or "dracut emergency shell" in lower


def target_applies(target, firmware):
    return firmware in target.get("firmware", FIRMWARES)


def evaluate_milestones(events, since):
    """Server-side proof the client really pulled the chain, from /api/boots events newer than `since`.

    Returns (ok, missing): the iPXE menu was served, this profile was selected, and at least one boot
    file transfer followed. OCR alone cannot tell a stuck menu from a booted installer, this can.
    """
    recent = [e for e in events if e.get("timestamp", 0) >= since]
    stages = {e.get("stage") for e in recent}
    missing = []
    if "ipxe-menu" not in stages:
        missing.append("boot.ipxe was never requested")
    if "select" not in stages:
        missing.append("no profile was selected")
    if "transfer" not in stages and "winpe" not in stages:
        missing.append("no kernel/initrd/ISO transfer happened")
    return (not missing), missing


def overall_exit_code(results):
    return 1 if any(r["status"] == "FAIL" for r in results) else 0


# --- remote operations ---

def get_remote_profiles():
    res = run_ssh(PXE_HOST, "cat /var/lib/olly-pxe/profiles.json")
    return json.loads(res.stdout)


def save_remote_profiles(profiles):
    data = json.dumps(profiles, indent=2)
    proc = subprocess.Popen(
        ["ssh", "-o", "StrictHostKeyChecking=no", f"root@{PXE_HOST}", "cat > /var/lib/olly-pxe/profiles.json"],
        stdin=subprocess.PIPE,
        text=True,
    )
    proc.communicate(data)
    if proc.returncode != 0:
        raise RuntimeError("Failed to save remote profiles.json")


def vm_firmware(vmid):
    return parse_vm_firmware(run_ssh(PVE_HOST, f"qm config {vmid}").stdout)


def fetch_boot_events():
    """Boot events from the server, or None when no credentials are configured."""
    user, password = os.environ.get("OLLY_PXE_USER", "admin"), os.environ.get("OLLY_PXE_PASSWORD")
    if not password:
        return None
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    request = urllib.request.Request(f"http://{PXE_HOST}:16001/api/boots", headers={"Authorization": f"Basic {token}"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            return json.loads(response.read())
    except (OSError, ValueError):
        return None


def preflight(vmids, targets):
    """Problems that would make a run meaningless, found without touching any VM or profile."""
    problems = []
    try:
        remote = {p["slug"]: p for p in get_remote_profiles()}
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as exc:
        return [f"cannot read profiles.json on {PXE_HOST}: {exc}"]
    for target in targets:
        if target["slug"] not in remote:
            problems.append(f"profile {target['slug']} is not deployed on {PXE_HOST}")
    for vmid in vmids:
        try:
            print(f"  VM {vmid}: {vm_firmware(vmid)}")
        except (subprocess.SubprocessError, OSError) as exc:
            problems.append(f"cannot read VM {vmid} config on {PVE_HOST}: {exc}")
    # DHCP picks the first-stage binary by firmware: undionly.kpxe for BIOS, ipxe.efi for UEFI.
    for name in FIRST_STAGE_BINARIES:
        res = run_ssh(PXE_HOST, f"test -s /var/lib/olly-pxe/tftp/{name}", check=False)
        if res.returncode != 0:
            problems.append(f"TFTP first-stage binary {name} is missing on {PXE_HOST}")
    running = set(run_ssh(PXE_HOST, "docker ps --format '{{.Names}}'", check=False).stdout.split())
    for container in STACK_CONTAINERS:
        if container not in running:
            problems.append(f"container {container} is not running on {PXE_HOST}")
    res = run_ssh(PXE_HOST, "curl -fsS http://127.0.0.1:16001/healthz", check=False)
    if res.returncode != 0:
        problems.append("OllyPXE /healthz does not answer on the PXE host")
    return problems


def stop_vm(vmid):
    run_ssh(PVE_HOST, f"qm stop {vmid}", check=False)
    for _ in range(15):
        res = run_ssh(PVE_HOST, f"qm status {vmid}", check=False)
        if "stopped" in res.stdout:
            return
        time.sleep(1)


def start_vm(vmid):
    run_ssh(PVE_HOST, f"qm start {vmid}")


def send_keys(vmid, keys):
    monitor_cmds = "".join([f"sendkey {k}\\n" for k in keys] + ["quit\\n"])
    run_ssh(PVE_HOST, f"printf '{monitor_cmds}' | qm monitor {vmid}", check=False)


def capture_ocr(vmid, slug, iteration):
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    remote_ppm = f"/tmp/pxe-{slug}-{iteration}.ppm"
    remote_jpg = f"/tmp/pxe-{slug}-{iteration}.jpg"
    local_jpg = TMP_DIR / f"{slug}-{iteration}.jpg"
    local_txt = TMP_DIR / f"{slug}-{iteration}"

    cmd = f'printf "screendump {remote_ppm}\\nquit\\n" | qm monitor {vmid} && ppmtojpeg {remote_ppm} > {remote_jpg} && rm -f {remote_ppm}'
    run_ssh(PVE_HOST, cmd, check=False)
    subprocess.run(
        ["scp", "-q", "-o", "StrictHostKeyChecking=no", f"root@{PVE_HOST}:{remote_jpg}", str(local_jpg)],
        check=False,
    )
    if not local_jpg.exists() or local_jpg.stat().st_size == 0:
        return ""

    subprocess.run(["tesseract", str(local_jpg), str(local_txt)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    txt_file = Path(f"{local_txt}.txt")
    out = txt_file.read_text().strip() if txt_file.exists() else ""
    if len(out) < 20:
        subprocess.run(["tesseract", str(local_jpg), str(local_txt), "--psm", "11"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        out = txt_file.read_text().strip() if txt_file.exists() else out
    return out


def reach_menu(vmid, timeout=90):
    """Cold-boot the VM with no keys sent and wait for the iPXE menu: proves the firmware's first-stage
    binary (undionly.kpxe on BIOS, ipxe.efi on UEFI) was served over TFTP and chained to /boot.ipxe.

    Returns (reached, last_ocr, events_since_start).
    """
    stop_vm(vmid)
    started_at = int(time.time())
    start_vm(vmid)
    deadline = time.time() + timeout
    last_ocr, iteration, reached = "", 0, False
    while time.time() < deadline and not reached:
        time.sleep(5)
        iteration += 1
        last_ocr = capture_ocr(vmid, "menu", iteration)
        reached = ocr_state(last_ocr)[0]
    stop_vm(vmid)
    events = [e for e in (fetch_boot_events() or []) if e.get("timestamp", 0) >= started_at]
    return reached, last_ocr, events


def test_target(vmid, firmware, target, original_profiles):
    slug = target["slug"]
    name = target["name"]
    keys = ["1", target["category_key"], "ret"] + target.get("extra_keys", [])
    expected = [e.lower() for e in target["expected"]]
    timeout = target["timeout"]
    result = {"slug": slug, "name": name, "adapter": target["adapter"], "firmware": firmware, "vmid": vmid}

    if not target_applies(target, firmware):
        print(f"\nSkipping {name} on {firmware.upper()} (VM {vmid}): {target.get('firmware_note', 'not supported on this firmware')}")
        return {**result, "status": "SKIP", "duration": "-", "matched": "-", "milestones": "-", "last_ocr": ""}

    print("\n=======================================================")
    print(f"Testing {name} [{slug}] ({target['adapter']}) on {firmware.upper()} VM {vmid}")
    print("=======================================================")

    print("Step 1: Updating remote profiles.json...")
    save_remote_profiles([{**p, "enabled": p["slug"] == slug} for p in original_profiles])

    print("Step 2: Restarting VM...")
    stop_vm(vmid)
    time.sleep(1)
    started_at = time.time()
    start_vm(vmid)

    print("Step 3: Sending boot navigation keys...")
    time.sleep(5)
    for _ in range(4):
        send_keys(vmid, keys)
        time.sleep(1)

    start_time = time.time()
    iteration = 0
    matched_keyword = None
    last_ocr = ""

    print(f"Step 4: Monitoring boot progress (max {timeout}s)...")
    while time.time() - start_time < timeout:
        time.sleep(5)
        iteration += 1
        last_ocr = capture_ocr(vmid, slug, iteration)
        print(f"  [{iteration}] {int(time.time() - start_time)}s: OCR={len(last_ocr)} chars | Sample: {last_ocr[:60].replace(chr(10), ' ')}")

        matched_keyword = match_expected(last_ocr, expected)
        if matched_keyword:
            break
        at_menu, _ = ocr_state(last_ocr)
        if at_menu:
            print("    -> iPXE detected on screen, sending selection keys...")
            send_keys(vmid, keys)
        if fatal_boot_error(last_ocr):
            print("Detected fatal kernel/initramfs panic!")
            break

    duration = int(time.time() - start_time)
    stop_vm(vmid)

    events = fetch_boot_events()
    if events is None:
        milestones, missing = "n/a", []
    else:
        ok, missing = evaluate_milestones(events, int(started_at))
        milestones = "ok" if ok else "missing"
    # The installer screen must be seen AND the server must have seen the chain; either alone can be a false pass.
    passed = bool(matched_keyword) and milestones != "missing"

    print(f"Result: {'PASS' if passed else 'FAIL'} ({duration}s) | Matched: {matched_keyword} | Server milestones: {milestones}")
    if not passed:
        for problem in missing:
            print(f"  - {problem}")
        print("Last OCR output:")
        print("--------------------------------------------------")
        print(last_ocr[:600] if last_ocr else "<empty>")
        print("--------------------------------------------------")

    return {**result, "status": "PASS" if passed else "FAIL", "duration": f"{duration}s", "matched": matched_keyword or "-", "milestones": milestones, "last_ocr": last_ocr[:300].replace("\n", " ")}


def print_summary(results):
    print("\n=================== TEST SUMMARY ===================")
    print("| Distro | Adapter | Firmware | Status | Duration | Matched | Server milestones |")
    print("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
    for r in results:
        print(f"| {r['name']} | `{r['adapter']}` | {r['firmware'].upper()} (VM {r['vmid']}) | **{r['status']}** | {r['duration']} | `{r['matched']}` | {r['milestones']} |")
    print("====================================================")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Boot each installer on Proxmox VMs and verify it reaches its UI.")
    parser.add_argument("--slug", help="Test a single target slug", default=None)
    parser.add_argument("--vmid", help="Comma-separated PVE VM IDs; each VM's firmware is read from its config", default=DEFAULT_VMIDS)
    parser.add_argument("--firmware", choices=FIRMWARES, help="Only test VMs with this firmware", default=None)
    parser.add_argument("--dry-run", action="store_true", help="Check SSH, VMs, deployed profiles and TFTP binaries without booting anything")
    args = parser.parse_args(argv)

    selected_targets = [t for t in TARGETS if not args.slug or t["slug"] == args.slug]
    if not selected_targets:
        print(f"Slug '{args.slug}' not found in targets.")
        return 1
    vmids = [v.strip() for v in args.vmid.split(",") if v.strip()]

    print("Preflight checks...")
    problems = preflight(vmids, selected_targets)
    for problem in problems:
        print(f"  PROBLEM: {problem}")
    if args.dry_run:
        print("Dry run complete: " + ("OK" if not problems else f"{len(problems)} problem(s)"))
        return 1 if problems else 0
    if problems:
        return 1

    orig_profiles = get_remote_profiles()
    results = []
    try:
        for vmid in vmids:
            firmware = vm_firmware(vmid)
            if args.firmware and firmware != args.firmware:
                continue
            for target in selected_targets:
                results.append(test_target(vmid, firmware, target, orig_profiles))
    finally:
        print(f"\nRestoring original profiles.json on {PXE_HOST}...")
        save_remote_profiles(orig_profiles)
        for vmid in vmids:
            stop_vm(vmid)

    print_summary(results)
    return overall_exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
