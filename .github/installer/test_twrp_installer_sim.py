#!/usr/bin/env python3
"""
Automated End-to-End Host Simulation Harness for v3 Interactive TWRP Installer ZIP
AND all 5 Standalone Zero-Prompt Instant-Flash Variant ZIPs.

Tests 11 total scenarios over a real high-numbered OUTFD pipe (FD 23):
  Part A — Interactive v3 All-In-One ZIP (6 scenarios, verifying payload/bin/keycheck ELF present):
    1. Install 6.12.119 -> BakaSU + Stock GPU   (UP, UP, UP)
    2. Install 6.12.119 -> BakaSU + UVOC GPU    (UP, UP, DOWN)
    3. Install 6.12.119 -> KernelSU + Stock GPU (UP, DOWN, UP)
    4. Install 6.12.119 -> KernelSU + UVOC GPU  (UP, DOWN, DOWN)
    5. Restore 6.6.163 v7.10 -> UVOC GPU        (DOWN, DOWN)
    6. Restore 6.6.163 v7.10 -> Stock GPU       (DOWN, UP)
  Part B — 5 Standalone Zero-Prompt Variant ZIPs (zero TARO_TEST_KEYS supplied!):
    7. Kernel-6.12.119-tarostream-BakaSU-StockGPU.zip
    8. Kernel-6.12.119-tarostream-BakaSU-UVOC_GPU.zip
    9. Kernel-6.12.119-tarostream-KernelSU-StockGPU.zip
   10. Kernel-6.12.119-tarostream-KernelSU-UVOC_GPU.zip
   11. Restore-Kernel-6.6.163-v7.10-Original.zip (applied immediately on top of 6.12.119!)
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

BASE = Path("/run/media/low/Local Disk/Project1/kernel-6.12-bringup")
ROM_IMAGES = Path("/run/media/low/Local Disk/Project1/Xiaomi15_ColorOS17_V6/images")
sys.path.insert(0, str(BASE / "scripts"))
import build_phase4_ota as p4


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while True:
            buf = f.read(4 << 20)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def make_mock_keycheck(work_dir: Path, codes: list[int]) -> Path:
    state = work_dir / "mock_kc_idx"
    state.write_text("0\n")
    codes_str = " ".join(str(c) for c in codes)
    kc = work_dir / "mock_keycheck.sh"
    kc.write_text(
        "#!/bin/sh\n"
        "if [ \"${1:-}\" = \"--probe\" ]; then\n"
        "  echo 'keycheck: /dev/input/event1 (gpio-keys) [VOL_UP]' >&2\n"
        "  echo 'keycheck: /dev/input/event2 (pmic_resin) [VOL_DOWN]' >&2\n"
        "  exit 0\n"
        "fi\n"
        f"STATE='{state}'\n"
        "IDX=$(cat \"$STATE\")\n"
        "NEXT=$((IDX + 1))\n"
        "echo \"$NEXT\" > \"$STATE\"\n"
        f"set -- {codes_str}\n"
        "shift \"$IDX\" 2>/dev/null || exit 1\n"
        "exit \"${1:-1}\"\n"
    )
    os.chmod(kc, 0o755)
    return kc


def run_zip_update_binary(
    zip_path: Path, sim_root: Path, work_dir: Path, key_seq: str | None, mock_kc_codes: list[int] | None = None
) -> tuple[list[float], list[str]]:
    ub_path = work_dir / f"ub_{zip_path.stem}"
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert zf.testzip() is None, f"ZIP integrity failed: {zip_path}"
        ub_path.write_bytes(zf.read("META-INF/com/google/android/update-binary"))
    os.chmod(ub_path, 0o755)

    r_fd, w_fd = os.pipe()
    target_fd = 23
    if w_fd != target_fd:
        os.dup2(w_fd, target_fd)
        os.close(w_fd)
        w_fd = target_fd
    os.set_inheritable(w_fd, True)

    env = os.environ.copy()
    env["TARO_TEST_ROOT"] = str(sim_root)
    env["TARO_TEST_WORKDIR"] = str(work_dir / "ub_tmp")
    env.pop("TARO_TEST_KEYS", None)
    env.pop("TARO_TEST_KEYCHECK", None)
    if mock_kc_codes is not None:
        env["TARO_TEST_KEYCHECK"] = str(make_mock_keycheck(work_dir, mock_kc_codes))
    elif key_seq is not None:
        env["TARO_TEST_KEYS"] = key_seq

    proc = subprocess.Popen(
        ["/bin/sh", str(ub_path), "3", str(w_fd), str(zip_path)],
        pass_fds=(w_fd,),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    os.close(w_fd)

    pipe_chunks = []
    with os.fdopen(r_fd, "r", errors="replace") as rf:
        for line in rf:
            pipe_chunks.append(line.rstrip("\n"))

    _, stderr = proc.communicate(timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(
            f"update-binary failed (rc={proc.returncode}) for {zip_path.name} (keys={key_seq!r})!\n"
            f"PIPE:\n" + "\n".join(pipe_chunks[-25:]) + f"\nSTDERR:\n{stderr[-1500:]}"
        )

    progress = []
    prints = []
    for line in pipe_chunks:
        if line.startswith("set_progress "):
            progress.append(float(line.split()[1]))
        elif line.startswith("ui_print "):
            prints.append(line[len("ui_print "):])

    assert len(progress) >= 8, f"Too few progress updates for {zip_path.name}: {progress}"
    assert progress[0] > 0.0 and progress[-1] == 1.0, f"Progress did not advance 0->1: {progress}"
    for a, b in zip(progress, progress[1:]):
        assert b >= a, f"Non-monotonic set_progress: {progress}"
    return progress, prints


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", required=True, type=Path)
    ap.add_argument("--variants-dir", required=True, type=Path)
    ap.add_argument("--orig-dir", required=True, type=Path, help="Read-only v8.0 lpunpack+boot images directory")
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--sim-dir", required=True, type=Path)
    ap.add_argument("--out-report", required=True, type=Path)
    args = ap.parse_args()

    manifest = json.loads(args.manifest.read_text())
    orig_dir = args.orig_dir.resolve()
    sim_dir = args.sim_dir.resolve()
    if sim_dir.exists():
        shutil.rmtree(sim_dir)
    dev_dir = sim_dir / "dev"
    dev_dir.mkdir(parents=True)

    # Verify static AArch64 keycheck ELF inside interactive v4 ZIP
    with zipfile.ZipFile(args.zip, "r") as zf:
        assert "payload/bin/keycheck" in zf.namelist(), "payload/bin/keycheck missing in interactive v4 ZIP!"
        kc_hdr = zf.read("payload/bin/keycheck")[:20]
        assert kc_hdr[:4] == b"\x7fELF" and kc_hdr[4] == 2 and kc_hdr[18] == 0xB7, "payload/bin/keycheck is not AArch64 ELF64!"

    # Seed simulated device with exact read-only v8.0 baseline partitions (from lpunpack)
    print("[SIM] Seeding simulated Xiaomi 15 (dada) v8.0 baseline partitions...", flush=True)
    shutil.copyfile(orig_dir / "boot.img", dev_dir / "boot.img")
    shutil.copyfile(orig_dir / "vendor_boot_uvoc.img", dev_dir / "vendor_boot.img")
    for part in ("system_dlkm", "vendor_dlkm", "vendor", "odm"):
        shutil.copyfile(orig_dir / f"{part}_a.img", dev_dir / f"{part}.img")

    m_boot_b = manifest["root_variants"]["bakasu"]["boot"]["sha256"]
    m_boot_k = manifest["root_variants"]["kernelsu"]["boot"]["sha256"]
    m_vb_612_s = manifest["vendor_boot_612"]["vendor_boot_stock"]["sha256"]
    m_vb_612_u = manifest["vendor_boot_612"]["vendor_boot_uvoc"]["sha256"]
    m_v80_boot = manifest["v80_restore_boot"]["boot"]["sha256"]
    m_v80_vb_s = manifest["v80_restore_boot"]["vendor_boot_stock"]["sha256"]
    m_v80_vb_u = manifest["v80_restore_boot"]["vendor_boot_uvoc"]["sha256"]

    p_sys = manifest["partitions"]["system_dlkm"]
    p_vdl = manifest["partitions"]["vendor_dlkm"]
    p_ven = manifest["partitions"]["vendor"]
    p_odm = manifest["partitions"]["odm"]

    exp_612_bs = {"boot": m_boot_b, "vendor_boot": m_vb_612_s, "system_dlkm": p_sys["sha256_612"], "vendor_dlkm": p_vdl["sha256_612"], "vendor": p_ven["full_sha256_612"], "odm": p_odm["full_sha256_612"]}
    exp_612_bu = {**exp_612_bs, "vendor_boot": m_vb_612_u}
    exp_612_ks = {**exp_612_bs, "boot": m_boot_k}
    exp_612_ku = {**exp_612_ks, "vendor_boot": m_vb_612_u}
    exp_v80_u = {"boot": m_v80_boot, "vendor_boot": m_v80_vb_u, "system_dlkm": p_sys["sha256_v80"], "vendor_dlkm": p_vdl["sha256_v80"], "vendor": p_ven["full_sha256_v80"], "odm": p_odm["full_sha256_v80"]}
    exp_v80_s = {**exp_v80_u, "vendor_boot": m_v80_vb_s}

    scenarios = [
        # Part A: Interactive v4 all-in-one ZIP (exercising REAL keycheck exit codes 42/43/1 + --probe!)
        ("v4_interactive_bakasu_stock", args.zip, None, [42, 42, 42], exp_612_bs, True),
        ("v4_interactive_bakasu_uvoc", args.zip, None, [42, 42, 1], exp_612_bu, False),
        ("v4_interactive_kernelsu_stock", args.zip, None, [42, 43, 42], exp_612_ks, False),
        ("v4_interactive_kernelsu_uvoc", args.zip, None, [42, 43, 43], exp_612_ku, True),
        ("v4_interactive_restore_v80_uvoc", args.zip, None, [43, 43], exp_v80_u, True),
        ("v4_interactive_restore_v80_stock", args.zip, None, [43, 42], exp_v80_s, False),
        # Part B: 5 Standalone Zero-Prompt Instant-Flash Variant ZIPs (NO key_seq, NO keycheck!)
        ("standalone_bakasu_stock_v80", args.variants_dir / "Kernel-6.12.119-tarostream-BakaSU-StockGPU-v8.0.zip", None, None, exp_612_bs, False),
        ("standalone_bakasu_uvoc_v80", args.variants_dir / "Kernel-6.12.119-tarostream-BakaSU-UVOC_GPU-v8.0.zip", None, None, exp_612_bu, False),
        ("standalone_kernelsu_stock_v80", args.variants_dir / "Kernel-6.12.119-tarostream-KernelSU-StockGPU-v8.0.zip", None, None, exp_612_ks, False),
        ("standalone_kernelsu_uvoc_v80", args.variants_dir / "Kernel-6.12.119-tarostream-KernelSU-UVOC_GPU-v8.0.zip", None, None, exp_612_ku, True),
        ("standalone_restore_v80_orig", args.variants_dir / "Restore-Kernel-6.6.163-v8.0-Original.zip", None, None, exp_v80_u, True),
    ]

    results = []
    for name, zpath, keys, kc_codes, expected, run_fsck in scenarios:
        print(f"\n=== [SIM] {name} ({zpath.name}, kc_codes={kc_codes}) ===", flush=True)
        progress, prints = run_zip_update_binary(zpath, dev_dir, sim_dir, keys, mock_kc_codes=kc_codes)
        if kc_codes is not None:
            assert any("gpio-keys" in ln for ln in prints), f"[{name}] keycheck --probe output missing from ui_print!"
        part_checks = {}
        for part, want_sha in expected.items():
            got = sha256_file(dev_dir / f"{part}.img")
            assert got == want_sha, f"[{name}] {part} SHA-256 mismatch! got={got} want={want_sha}"
            part_checks[part] = {"sha256": got, "bit_exact": True}
        fsck_ok = False
        if run_fsck:
            for ep in ("system_dlkm", "vendor_dlkm", "vendor", "odm"):
                p4.run(["fsck.erofs", "--extract", str(dev_dir / f"{ep}.img")])
            fsck_ok = True
        results.append({
            "scenario": name,
            "zip": zpath.name,
            "zero_prompt": kc_codes is None and keys is None,
            "keycheck_rc_sequence": kc_codes,
            "progress_steps": progress,
            "high_fd_pipe_eof_clean": True,
            "all_6_partitions_bit_exact": True,
            "erofs_fsck_verified": fsck_ok,
        })
        print(f"[SIM PASS] {name}: progress={progress[0]}->{progress[-1]} ({len(progress)} steps), ALL 6 partitions BIT-EXACT (fsck={fsck_ok})!", flush=True)

    report = {
        "rom_baseline": "ColorOS 17 V6 Port MOD v8.0 (PLZ110_11.C.17_1180_202611291330)",
        "interactive_zip": str(args.zip),
        "keycheck_elf64_aarch64_verified": True,
        "high_fd_tested": 23,
        "scenarios_passed": len(results),
        "scenarios_total": len(scenarios),
        "all_passed": True,
        "results": results,
    }
    args.out_report.write_text(json.dumps(report, indent=2))
    shutil.rmtree(sim_dir)
    print(f"\n[ALL {len(results)}/{len(scenarios)} TWRP V4 (v8.0) + STANDALONE SIMULATIONS BIT-EXACT PASSED] -> {args.out_report}", flush=True)


if __name__ == "__main__":
    main()
