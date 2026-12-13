#!/usr/bin/env python3
"""
Automated 6.12.120 Tarostream Boot-Safety, 0-NEON, Kconfig, Vermagic & Symbol Gate.
Enforces every ColorOS 17 V6 v7.10 stability requirement on GitHub Actions:
  1. Kernel Image & version string (6.12.120-4k-tarostream)
  2. Required thermal/power/scheduler/F2FS/KSU/SUSFS/NoMount/DroidSpaces Kconfigs
  3. Zero unprotected ARM64 NEON/FP/SVE instructions across ALL built .ko modules
     (Batch 5 art::CodeInfo SIGSEGV regression prevention)
  4. Vermagic & MODVERSIONS CRC parity against kernel + SoC + OOT Module.symvers
  5. ColorOS 17 Oplus bridges (oplus_hans.ko & oplus_network_vnet.ko) present & valid
"""
import argparse
import json
import re
import struct
import subprocess
import sys
from pathlib import Path

REQUIRED_KCONFIGS = [
    ("CONFIG_LOCALVERSION", '"-android16-4k-tarostream"'),
    ("CONFIG_WQ_POWER_EFFICIENT_DEFAULT", "y"),
    ("CONFIG_RCU_LAZY", "y"),
    ("CONFIG_RCU_LAZY_DEFAULT_OFF", None),
    ("CONFIG_HZ_250", "y"),
    ("CONFIG_ARM64_AMU_EXTN", "y"),
    ("CONFIG_CPU_IDLE_GOV_TEO", "y"),
    ("CONFIG_TCP_CONG_BBR", "y"),
    ("CONFIG_NET_SCH_FQ", "y"),
    ("CONFIG_CGROUP_FREEZER", "y"),
    ("CONFIG_UCLAMP_TASK_GROUP", "y"),
    ("CONFIG_BINFMT_MISC", "y"),
    ("CONFIG_F2FS_VIP_FILE", "y"),
    ("CONFIG_F2FS_FS_HYBRID_UFS", "y"),
    ("CONFIG_MQ_IOSCHED_ADIOS", "y"),
    ("CONFIG_NTSYNC", "y"),
    ("CONFIG_MODVERSIONS", "y"),
    ("CONFIG_TRIM_UNUSED_KSYMS", None),
    ("CONFIG_FW_CS_DSP", "m"),
    ("CONFIG_SHMEM", "y"),
    # Linux 6.12 Security Hardening Gate
    ("CONFIG_ARM64_PTR_AUTH", "y"),
    ("CONFIG_ARM64_PTR_AUTH_KERNEL", "y"),
    ("CONFIG_ARM64_BTI", "y"),
    ("CONFIG_ARM64_BTI_KERNEL", "y"),
    ("CONFIG_SHADOW_CALL_STACK", "y"),
    ("CONFIG_RANDOMIZE_BASE", "y"),
    ("CONFIG_UNMAP_KERNEL_AT_EL0", "y"),
    ("CONFIG_BPF_UNPRIV_DEFAULT_OFF", "y"),
    ("CONFIG_BPF_JIT_ALWAYS_ON", "y"),
    ("CONFIG_HARDENED_USERCOPY", "y"),
    ("CONFIG_FORTIFY_SOURCE", "y"),
    ("CONFIG_SLAB_FREELIST_RANDOM", "y"),
    ("CONFIG_SLAB_FREELIST_HARDENED", "y"),
    ("CONFIG_SHUFFLE_PAGE_ALLOCATOR", "y"),
    ("CONFIG_ZRAM_MULTI_COMP", "y"),
    ("CONFIG_ZSTD_COMPRESS", "y"),
    ("CONFIG_ZRAM_BACKEND_ZSTD", "y"),
    ("CONFIG_ZRAM_DEF_COMP_ZSTD", "y"),
    ("CONFIG_LRU_GEN", "y"),
    ("CONFIG_LRU_GEN_ENABLED", "y"),
    ("CONFIG_LRU_GEN_STATS", None),
    ("CONFIG_KSM", None),
    ("CONFIG_SYSVIPC", "y"),
    ("CONFIG_POSIX_MQUEUE", "y"),
    ("CONFIG_IPC_NS", "y"),
    ("CONFIG_PID_NS", "y"),
    ("CONFIG_USER_NS", "y"),
    ("CONFIG_MACVLAN", "y"),
    ("CONFIG_IP_SET", "y"),
]

FLAVOR_KCONFIGS = {
    "bakasu": [
        ("CONFIG_KSU", "y"),
        ("CONFIG_KSU_SUSFS", "y"),
        ("CONFIG_NOMOUNT", "y"),
    ],
    "clean-droidspaces": [
        ("CONFIG_KSU", None),
        ("CONFIG_KSU_SUSFS", None),
        ("CONFIG_NOMOUNT", None),
    ],
    "kernelsu": [
        ("CONFIG_KSU", "y"),
        ("CONFIG_KSU_SUSFS", "y"),
        ("CONFIG_NOMOUNT", "y"),
    ],
    "ksun": [
        ("CONFIG_KSU", "y"),
        ("CONFIG_KSU_SUSFS", "y"),
        ("CONFIG_NOMOUNT", "y"),
    ],
    "sukisu": [
        ("CONFIG_KSU", "y"),
        ("CONFIG_KSU_SUSFS", None),
        ("CONFIG_NOMOUNT", "y"),
    ],
    "kowsu": [
        ("CONFIG_KSU", "y"),
        ("CONFIG_KSU_SUSFS", None),
        ("CONFIG_NOMOUNT", "y"),
    ],
    "finasu": [
        ("CONFIG_KSU", "y"),
        ("CONFIG_KSU_SUSFS", "y"),
        ("CONFIG_NOMOUNT", "y"),
    ],
}

# Strict ARM64 FP/NEON/SVE register operand regex (only matches actual register tokens,
# NEVER hex immediates, symbol names, or objdump comments).
NEON_REG_RE = re.compile(
    r'(?:^|[\s,\[\{])(?:[vqdshb](?:[0-9]|[12][0-9]|3[01])(?:\.(?:\d+[bhsdq]|[bhsdq](?:\[\d+\])?))?|z(?:[0-9]|[12][0-9]|3[01])\.[bhsdq])(?=$|[\s,\]\}!])'
)
# Non-FP/NEON mnemonics and assembler data directives
NON_NEON_MNEMONICS = {
    "mrs", "msr", "b", "bl", "br", "blr", "cbz", "cbnz", "tbz", "tbnz",
    "adr", "adrp", "ret", "bti", "hint", "nop", "svc", "hvc", "smc",
    "dc", "ic", "tlbi", "at", "dmb", "dsb", "isb", "prfm", "yield",
    "wfe", "wfi", "sev", "sevl", "udf", ".word", ".short", ".byte", ".xword",
}
# Guard symbols that indicate legitimate kernel_neon_begin()/SIMD protected crypto code
SIMD_GUARD_SYMS = {
    "kernel_neon_begin",
    "kernel_neon_end",
    "crypto_simd_usable",
    "may_use_simd",
    "simd_register_skciphers_compat",
    "simd_register_aeads_compat",
    "__arm64_use_ng_mappings",
}


def parse_config(cfg_path: Path) -> dict:
    out = {}
    for line in cfg_path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def load_symvers(paths: list[Path]) -> dict:
    syms = {}
    for p in paths:
        if not p.exists():
            continue
        for line in p.read_text(errors="replace").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                try:
                    crc = int(parts[0], 16)
                    syms[parts[1]] = crc
                except ValueError:
                    pass
    return syms


def get_modinfo_vermagic(ko: Path) -> str:
    data = ko.read_bytes()
    idx = data.find(b"vermagic=")
    if idx < 0:
        return ""
    end = data.find(b"\x00", idx)
    return data[idx + 9:end].decode("ascii", errors="replace")


def read_ko_versions_and_undefs(ko: Path, llvm_nm: str, llvm_objcopy: str) -> tuple[dict, set]:
    # Strong undefined symbols only (skip weak 'w' symbols which the kernel permits unresolved)
    nm = subprocess.run([llvm_nm, "-u", str(ko)], capture_output=True, text=True)
    undefs = set()
    for line in nm.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "U":
            undefs.add(parts[-1])
        elif len(parts) == 1:
            undefs.add(parts[0])

    # __versions section (64-byte modversion_info entries: u64 crc + char name[56])
    tmp_ver = ko.with_suffix(".ver.bin")
    versions = {}
    res = subprocess.run([llvm_objcopy, "--dump-section", f"__versions={tmp_ver}", str(ko)],
                         capture_output=True)
    if res.returncode == 0 and tmp_ver.exists():
        raw = tmp_ver.read_bytes()
        tmp_ver.unlink(missing_ok=True)
        for off in range(0, len(raw) - 63, 64):
            crc = struct.unpack_from("<Q", raw, off)[0] & 0xFFFFFFFF
            name = raw[off + 8:off + 64].split(b"\x00", 1)[0].decode("ascii", errors="replace")
            if name:
                versions[name] = crc
    return versions, undefs


def scan_ko_neon(ko: Path, llvm_objdump: str, undefs: set) -> tuple[int, bool, list[str]]:
    uses_guard = bool(undefs & SIMD_GUARD_SYMS) or ko.name.startswith((
        "aes-", "sha", "ghash-", "chacha-", "poly1305-", "crct10dif-", "crc32-", "sm3-", "sm4-", "nhpoly1305-",
    ))
    res = subprocess.run([llvm_objdump, "-d", "--no-show-raw-insn", str(ko)],
                         capture_output=True, text=True)
    if res.returncode != 0:
        return -1, uses_guard, []
    neon_hits = 0
    samples = []
    for line in res.stdout.splitlines():
        # Typical line: "   104: fmov d0, xzr // comment"
        if ":" not in line:
            continue
        # Only inspect actual instruction address lines (hex addr before ':')
        lhs, rhs = line.split(":", 1)
        lhs_s = lhs.strip()
        if not lhs_s or not all(c in "0123456789abcdefABCDEF" for c in lhs_s):
            continue
        # Strip comments (// ...) and symbol annotations (<...>) BEFORE matching registers!
        rhs = rhs.split("//", 1)[0].split("<", 1)[0].split(";", 1)[0].strip()
        if not rhs or rhs.startswith("."):
            continue
        # Skip assembler data directives (e.g. kCFI hash lines: "75 d6 3c 3f  \t.word\t0x3f3cd675")
        if any(d in rhs for d in ("\t.word", "\t.short", "\t.byte", "\t.xword", " .word", " .short", " .byte")):
            continue
        toks = rhs.split(None, 1)
        mnem = toks[0].lower()
        # Skip raw hex byte prefixes if llvm-objdump emits raw data bytes
        if len(mnem) == 2 and all(c in "0123456789abcdef" for c in mnem):
            continue
        if mnem in NON_NEON_MNEMONICS or mnem.startswith("b."):
            continue
        if len(toks) > 1 and NEON_REG_RE.search(toks[1]):
            neon_hits += 1
            if len(samples) < 3:
                samples.append(f"{mnem} {toks[1]}")
    return neon_hits, uses_guard, samples


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True, type=Path)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--symvers", action="append", default=[])
    ap.add_argument("--ko-dir", action="append", default=[])
    ap.add_argument("--expected-vermagic-prefix", default="6.12.121-android16-4k-tarostream")
    ap.add_argument("--llvm-objdump", default="llvm-objdump")
    ap.add_argument("--llvm-nm", default="llvm-nm")
    ap.add_argument("--llvm-objcopy", default="llvm-objcopy")
    ap.add_argument(
        "--flavor",
        choices=["bakasu", "clean-droidspaces", "kernelsu", "ksun", "sukisu", "kowsu", "finasu"],
        default="bakasu",
    )
    ap.add_argument("--gki-only", action="store_true", help="Skip OOT ColorOS bridge presence check (for GKI-only variant job)")
    ap.add_argument("--report", required=True, type=Path)
    args = ap.parse_args()

    errors = []
    warnings = []

    # 1. Image check
    if not args.image.exists() or args.image.stat().st_size < 10_000_000:
        errors.append(f"Kernel Image missing or too small: {args.image}")
    else:
        img_bytes = args.image.read_bytes()
        if args.expected_vermagic_prefix.encode() not in img_bytes:
            errors.append(f"Expected version '{args.expected_vermagic_prefix}' not found in Image")

    # 2. Kconfig gate
    cfg = parse_config(args.config)
    kcfg_failures = []
    for key, want in REQUIRED_KCONFIGS + FLAVOR_KCONFIGS[args.flavor]:
        got = cfg.get(key)
        if want is None:
            if got is not None and got != "n":
                kcfg_failures.append(f"{key}: expected unset, got {got}")
        else:
            if got != want:
                kcfg_failures.append(f"{key}: expected {want}, got {got}")
    if kcfg_failures:
        errors.extend([f"Kconfig: {x}" for x in kcfg_failures])

    # 3. Load combined Module.symvers
    symvers = load_symvers([Path(s) for s in args.symvers])
    print(f"[gate] Loaded {len(symvers)} exported symbols across symvers files")

    # 4. Scan all .ko modules (including REAL ELF UND symbol-closure check hidden by KBUILD_MODPOST_WARN=1!)
    kos = []
    for d in args.ko_dir:
        p = Path(d)
        if p.exists():
            kos.extend(sorted(p.rglob("*.ko")))

    # Collect every symbol exported across kernel Module.symvers AND all built .ko __ksymtab_* entries
    all_exported = set(symvers.keys())
    ko_undef_map = {}
    qcom_scm_exports = set()
    for ko in kos:
        nm_all = subprocess.run([args.llvm_nm, "-g", str(ko)], capture_output=True, text=True)
        for line in nm_all.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[1] != "U" and parts[2].startswith("__ksymtab_"):
                sym_name = parts[2][len("__ksymtab_"):]
                all_exported.add(sym_name)
                if ko.name == "qcom-scm.ko":
                    qcom_scm_exports.add(sym_name)

    neon_violations = []
    vermagic_mismatches = []
    crc_mismatches = []
    unresolved_summary = {}
    elf_unresolved_summary = {}
    ko_names = set()

    for ko in kos:
        ko_names.add(ko.name)
        vm = get_modinfo_vermagic(ko)
        if not vm.startswith(args.expected_vermagic_prefix):
            vermagic_mismatches.append((ko.name, vm))

        vers, undefs = read_ko_versions_and_undefs(ko, args.llvm_nm, args.llvm_objcopy)
        neon_cnt, guarded, neon_samples = scan_ko_neon(ko, args.llvm_objdump, undefs)
        if neon_cnt > 0 and not guarded:
            neon_violations.append({"ko": ko.name, "neon_insns": neon_cnt, "samples": neon_samples})

        missing_syms = []
        for sym, crc in vers.items():
            if sym == "module_layout":
                continue
            if sym not in symvers:
                missing_syms.append(sym)
            elif symvers[sym] != crc:
                crc_mismatches.append((ko.name, sym, hex(crc), hex(symvers[sym])))
        if missing_syms:
            unresolved_summary[ko.name] = missing_syms[:10]

        # Real ELF UND closure check (catches unresolved symbols omitted from __versions by KBUILD_MODPOST_WARN=1)
        real_undef_miss = sorted(
            s for s in undefs
            if s not in all_exported and not s.startswith("__cfi_") and s != "__this_module"
        )
        if real_undef_miss:
            elf_unresolved_summary[ko.name] = real_undef_miss[:15]

    # Required ColorOS 17 bridges, SM8750 TEE/SHMBRIDGE & forbidden boot-hazard checks (in full bring-up job)
    CRITICAL_ZERO_UNDEF_MODS = (
        "oplus_hans.ko", "oplus_network_vnet.ko",
        "qcom-scm.ko", "si_core_module.ko", "smcinvoke_dlkm.ko",
        "qcom_ice.ko", "ufs-qcom.ko", "ufshcd-crypto-qti.ko", "phy-qcom-ufs-qmp-v4-sun.ko", "dwc3-msm.ko",
        "qcom-reboot-reason.ko", "sched-walt.ko", "msm_memshare.ko", "msm_sharedmem.ko",
        "sync_fence.ko", "msm_drm.ko", "msm_kgsl.ko", "synaptics_tcm2.ko", "xiaomi_touch.ko", "mi_fp.ko",
        "pinctrl_lpi_dlkm.ko", "swr_haptics_dlkm.ko", "machine_dlkm.ko", "cs35l43_dlkm.ko",
        "cnss2.ko", "cnss_utils.ko", "cfg80211.ko", "qca_cld3_peach_v2.ko",
        "ipam.ko", "rmnet_core.ko", "rmnet_mem.ko", "smem-mailbox.ko",
        "qcom_wdt_core.ko", "gh_virt_wdt.ko", "mpam.ko", "cpu_mpam.ko", "platform_mpam.ko",
        "qcom-hv-haptics.ko", "camera.ko", "minet.ko",
    )
    kgsl_shmem_enabled = False
    if not args.gki_only:
        for req in CRITICAL_ZERO_UNDEF_MODS:
            if req not in ko_names:
                errors.append(f"Required critical module missing: {req}")
        for banned in ("memory_dump_v2.ko", "qseecom_dlkm.ko"):
            if banned in ko_names:
                errors.append(f"Forbidden SM8750 dada hazard module present: {banned}")
        if "qtee_shmbridge_allocate_shm" not in qcom_scm_exports and "qtee_shmbridge_allocate_shm" not in all_exported:
            errors.append("qcom-scm.ko does NOT export qtee_shmbridge_allocate_shm (CONFIG_QTEE_SHM_BRIDGE missing — breaks smcinvoke!)")
        for ko in kos:
            if ko.name == "msm_kgsl.ko":
                nm_kgsl = subprocess.run([args.llvm_nm, str(ko)], capture_output=True, text=True)
                kgsl_shmem_enabled = "kgsl_register_shmem_callback" in nm_kgsl.stdout
            elif ko.name == "machine_dlkm.ko":
                mach_raw = ko.read_bytes()
                for req_tok in (b"cs35l43.0-0040", b"cs35l43.0-0042", b"cs35l43-rx-0040", b"cs35l43-rx-0042", b"smartpa_type"):
                    if req_tok not in mach_raw:
                        errors.append(f"machine_dlkm.ko missing Xiaomi dada CS35L43 token: {req_tok.decode()}")
            elif ko.name == "oplus_hans.ko":
                nm_hans = subprocess.run([args.llvm_nm, "-u", str(ko)], capture_output=True, text=True)
                if "sock_i_uid" in nm_hans.stdout:
                    errors.append("oplus_hans.ko still calls sock_i_uid() (TIME_WAIT sk_callback_lock softirq deadlock hazard!)")
        if not kgsl_shmem_enabled:
            errors.append("msm_kgsl.ko missing kgsl_register_shmem_callback (CONFIG_QCOM_KGSL_USE_SHMEM not enabled!)")
        for crit in CRITICAL_ZERO_UNDEF_MODS:
            if crit in elf_unresolved_summary:
                errors.append(f"Critical module {crit} has unresolved ELF UND symbols: {elf_unresolved_summary[crit]}")

    if neon_violations:
        errors.append(f"UNPROTECTED NEON DETECTED in {len(neon_violations)} modules: {neon_violations[:10]}")
    if vermagic_mismatches:
        errors.append(f"Vermagic mismatch in {len(vermagic_mismatches)} modules: {vermagic_mismatches[:10]}")
    if crc_mismatches:
        errors.append(f"MODVERSIONS CRC mismatch in {len(crc_mismatches)} entries: {crc_mismatches[:10]}")
    if unresolved_summary:
        for bridge in ("oplus_hans.ko", "oplus_network_vnet.ko"):
            if bridge in unresolved_summary:
                errors.append(f"Unresolved symbols in {bridge}: {unresolved_summary[bridge]}")
        warnings.append(f"{len(unresolved_summary)} modules have unresolved symbols outside loaded symvers")
    if elf_unresolved_summary:
        warnings.append(f"{len(elf_unresolved_summary)} total modules have unresolved ELF UND symbols: {sorted(elf_unresolved_summary.keys())[:20]}")

    report = {
        "image_bytes": args.image.stat().st_size if args.image.exists() else 0,
        "symvers_count": len(symvers),
        "total_ko_checked": len(kos),
        "ko_names_sample_count": len(ko_names),
        "kconfig_failures": kcfg_failures,
        "neon_violations": neon_violations,
        "vermagic_mismatches": vermagic_mismatches[:20],
        "crc_mismatches": crc_mismatches[:20],
        "unresolved_modules_count": len(unresolved_summary),
        "unresolved_sample": dict(list(unresolved_summary.items())[:20]),
        "elf_unresolved_modules_count": len(elf_unresolved_summary),
        "elf_unresolved_sample": dict(list(elf_unresolved_summary.items())[:25]),
        "qtee_shmbridge_exported": "qtee_shmbridge_allocate_shm" in qcom_scm_exports,
        "kgsl_use_shmem_enabled": kgsl_shmem_enabled,
        "warnings": warnings,
        "errors": errors,
        "passed": len(errors) == 0,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2))

    print(f"[gate] Checked {len(kos)} .ko modules: neon_violations={len(neon_violations)}, "
          f"vermagic_bad={len(vermagic_mismatches)}, crc_bad={len(crc_mismatches)}, "
          f"unresolved_mods={len(unresolved_summary)}")
    for w in warnings:
        print(f"[WARN] {w}")
    for e in errors:
        print(f"[FAIL] {e}", file=sys.stderr)

    sys.exit(0 if not errors else 1)


if __name__ == "__main__":
    main()
