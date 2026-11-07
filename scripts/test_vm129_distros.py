#!/usr/bin/env python3
"""Automated boot verification for major OS distros on OllyPXE using VM 129."""

import argparse
import functools
import json
import os
from pathlib import Path
import subprocess
import sys
import time

print = functools.partial(print, flush=True)

PVE_HOST = "192.0.2.23"
PXE_HOST = "192.0.2.53"
VM_ID = "129"
TMP_DIR = Path("/tmp/pxe-tests")
TMP_DIR.mkdir(parents=True, exist_ok=True)

TARGETS = [
    {
        "slug": "debian-13-7-0-amd64-netinst",
        "name": "Debian 13.7.0 Netinst",
        "adapter": "debian-installer",
        "category_key": "o",
        "extra_keys": ["ret"],
        "expected": ["debian", "language", "installation", "installer", "choose", "english", "buttons", "selects", "moves"],
        "timeout": 70,
    },
    {
        "slug": "ubuntu-24-04-4-desktop-amd64",
        "name": "Ubuntu Desktop 24.04.4 LTS",
        "adapter": "linux-casper",
        "category_key": "o",
        "extra_keys": [],
        "expected": ["ubuntu", "install ubuntu", "try or install", "welcome"],
        "timeout": 90,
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
        "timeout": 60,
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
        "timeout": 90,
    },
    {
        "slug": "cachyos-desktop-linux-260809",
        "name": "CachyOS Desktop Linux",
        "adapter": "archiso",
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
        "expected": ["virtual environment", "install proxmox", "agreement", "eula", "welcome to the proxmox", "pve-base", "starting proxmox installation"],
        "timeout": 140,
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
        ["ssh", "-o", "StrictHostKeyChecking=no", f"root@{host}", cmd],
        capture_output=True,
        text=True,
        check=check,
        timeout=timeout,
    )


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


def stop_vm():
    run_ssh(PVE_HOST, f"qm stop {VM_ID}", check=False)
    for _ in range(15):
        res = run_ssh(PVE_HOST, f"qm status {VM_ID}", check=False)
        if "stopped" in res.stdout:
            return
        time.sleep(1)


def start_vm():
    run_ssh(PVE_HOST, f"qm start {VM_ID}")


def capture_ocr(slug, iteration):
    remote_ppm = f"/tmp/pxe-{slug}-{iteration}.ppm"
    remote_jpg = f"/tmp/pxe-{slug}-{iteration}.jpg"
    local_jpg = TMP_DIR / f"{slug}-{iteration}.jpg"
    local_txt = TMP_DIR / f"{slug}-{iteration}"

    # Dump screen via monitor with explicit quit and convert to jpg
    cmd = f'printf "screendump {remote_ppm}\\nquit\\n" | qm monitor {VM_ID} && ppmtojpeg {remote_ppm} > {remote_jpg} && rm -f {remote_ppm}'
    run_ssh(PVE_HOST, cmd, check=False)

    # Scp to local
    subprocess.run(
        ["scp", "-q", "-o", "StrictHostKeyChecking=no", f"root@{PVE_HOST}:{remote_jpg}", str(local_jpg)],
        check=False,
    )

    if not local_jpg.exists() or local_jpg.stat().st_size == 0:
        return ""

    # Run tesseract standard
    subprocess.run(
        ["tesseract", str(local_jpg), str(local_txt)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )

    txt_file = Path(f"{local_txt}.txt")
    out = txt_file.read_text().strip() if txt_file.exists() else ""
    if len(out) < 20:
        # Retry with sparse psm 11
        subprocess.run(
            ["tesseract", str(local_jpg), str(local_txt), "--psm", "11"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        out = txt_file.read_text().strip() if txt_file.exists() else out
    return out


def test_target(target, original_profiles):
    slug = target["slug"]
    name = target["name"]
    cat_key = target["category_key"]
    extra_keys = target.get("extra_keys", [])
    expected = [e.lower() for e in target["expected"]]
    timeout = target["timeout"]

    print(f"\n=======================================================", flush=True)
    print(f"Testing {name} [{slug}] ({target['adapter']})", flush=True)
    print(f"=======================================================", flush=True)

    # 1. Update profiles.json on 192.0.2.53
    print("Step 1: Updating remote profiles.json...", flush=True)
    mod_profiles = []
    for p in original_profiles:
        p_copy = dict(p)
        p_copy["enabled"] = (p["slug"] == slug)
        mod_profiles.append(p_copy)
    save_remote_profiles(mod_profiles)

    # 2. Stop VM if running
    print("Step 2: Stopping VM...", flush=True)
    stop_vm()
    time.sleep(1)

    # 3. Start VM
    print("Step 3: Starting VM...", flush=True)
    start_vm()

    # 4. Inject boot navigation keys directly via qm monitor
    print("Step 4: Sending boot navigation keys...", flush=True)
    time.sleep(5)

    keys = ["1", cat_key, "ret"] + extra_keys
    monitor_cmds = "".join([f"sendkey {k}\\n" for k in keys] + ["quit\\n"])
    for _ in range(4):
        run_ssh(PVE_HOST, f"printf '{monitor_cmds}' | qm monitor {VM_ID}", check=False)
        time.sleep(1)

    # 5. Monitor boot via screendump & OCR
    start_time = time.time()
    iteration = 0
    passed = False
    matched_keyword = None
    last_ocr = ""

    print(f"Step 5: Monitoring boot progress (max {timeout}s)...", flush=True)
    while time.time() - start_time < timeout:
        time.sleep(5)
        iteration += 1
        ocr_text = capture_ocr(slug, iteration)
        last_ocr = ocr_text
        lower_ocr = ocr_text.lower()
        print(f"  [{iteration}] {int(time.time() - start_time)}s: OCR={len(ocr_text)} chars | Sample: {ocr_text[:60].replace(chr(10), ' ')}", flush=True)

        # Determine if we are still at the iPXE bootloader menu
        is_ipxe_menu = any(marker in lower_ocr for marker in ["select display", "mode-1080p", "categories", "complete installer library", "return to firmware", "ollypxe boot manager"])
        is_guest_os = any(marker in lower_ocr for marker in ["windows", "drvload", "systemd", "linux", "kernel", "mounting", "vmlinuz", "prologue", "decompressing"])

        if not (is_ipxe_menu and not is_guest_os):
            for kw in expected:
                if kw in lower_ocr:
                    passed = True
                    matched_keyword = kw
                    break

        if passed:
            break

        # If iPXE menu is visible on screen (and not guest OS), inject selection keys
        if is_ipxe_menu and not is_guest_os:
            print(f"    -> iPXE detected on screen, sending selection keys...", flush=True)
            keys = ["1", cat_key, "ret"] + extra_keys
            monitor_cmds = "".join([f"sendkey {k}\\n" for k in keys] + ["quit\\n"])
            run_ssh(PVE_HOST, f"printf '{monitor_cmds}' | qm monitor {VM_ID}", check=False)

        # Check for obvious fatal failure indicators
        if "kernel panic" in lower_ocr or "dracut emergency shell" in lower_ocr:
            print("Detected fatal kernel/initramfs panic!", flush=True)
            break

    duration = int(time.time() - start_time)
    stop_vm()

    status = "PASS" if passed else "FAIL"
    print(f"Result: {status} ({duration}s) | Matched: {matched_keyword}")
    if not passed:
        print("Last OCR output:")
        print("--------------------------------------------------")
        print(last_ocr[:600] if last_ocr else "<empty>")
        print("--------------------------------------------------")

    return {
        "slug": slug,
        "name": name,
        "adapter": target["adapter"],
        "status": status,
        "duration": f"{duration}s",
        "matched": matched_keyword or "-",
        "last_ocr": last_ocr[:300].replace("\n", " "),
    }


def main():
    global VM_ID
    parser = argparse.ArgumentParser()
    parser.add_argument("--slug", help="Test a single target slug", default=None)
    parser.add_argument("--vmid", help="PVE VM ID to use for testing", default=VM_ID)
    args = parser.parse_args()

    VM_ID = args.vmid

    # Back up original profiles
    orig_profiles = get_remote_profiles()

    selected_targets = TARGETS
    if args.slug:
        selected_targets = [t for t in TARGETS if t["slug"] == args.slug]
        if not selected_targets:
            print(f"Slug '{args.slug}' not found in targets.")
            sys.exit(1)

    results = []
    try:
        for t in selected_targets:
            res = test_target(t, orig_profiles)
            results.append(res)
    finally:
        print("\nRestoring original profiles.json on 192.0.2.53...")
        save_remote_profiles(orig_profiles)
        stop_vm()

    print("\n=================== TEST SUMMARY ===================")
    print("| Distro | Adapter | Status | Duration | Matched |")
    print("| :--- | :--- | :--- | :--- | :--- |")
    for r in results:
        print(f"| {r['name']} | `{r['adapter']}` | **{r['status']}** | {r['duration']} | `{r['matched']}` |")
    print("====================================================")


if __name__ == "__main__":
    main()
