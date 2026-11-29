#!/usr/bin/env python3
"""
Phase 4 v4 — Universal Static AArch64 `keycheck` Interactive TWRP Installer
             + 5 Standalone Zero-Prompt Instant-Flash Variant ZIPs
for Xiaomi 15 (dada / SM8750 speed_bin=232) ColorOS 17 V6 Port MOD v8.0
(PLZ110_11.C.17_1180_202611291330).

Outputs:
  1. Interactive All-In-One v4 ZIP (with static AArch64 `keycheck` ELF):
       release/ColorOS17-V6-v8.0-Kernel-6.12.119-tarostream.zip
  2. 5 Zero-Prompt Instant-Flash Standalone Variant ZIPs (release/variants/):
       - Kernel-6.12.119-tarostream-BakaSU-StockGPU-v8.0.zip
       - Kernel-6.12.119-tarostream-BakaSU-UVOC_GPU-v8.0.zip
       - Kernel-6.12.119-tarostream-KernelSU-StockGPU-v8.0.zip
       - Kernel-6.12.119-tarostream-KernelSU-UVOC_GPU-v8.0.zip
       - Restore-Kernel-6.6.163-v8.0-Original.zip
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path

BASE = Path("/run/media/low/Local Disk/Project1/kernel-6.12-bringup")
ROM_IMAGES = Path("/run/media/low/Local Disk/Project1/Xiaomi15_ColorOS17_V6/images")
GPU_UVOC_DIR = Path("/run/media/low/Local Disk/Project1/gpu-uvoc")
MAGISKBOOT = BASE / "tools/bin/magiskboot"
KEYCHECK_BIN = BASE / "tools/bin/keycheck"
UPDATE_BINARY_SRC = BASE / "scripts/twrp_update_binary.sh"

sys.path.insert(0, str(BASE / "scripts"))
import build_phase4_ota as p4

KVER = "6.12.119-4k-tarostream"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_blocks(img: Path, blk_off: int, blk_cnt: int) -> bytes:
    with img.open("rb") as f:
        f.seek(blk_off * 4096)
        data = f.read(blk_cnt * 4096)
    assert len(data) == blk_cnt * 4096, f"Short read on {img} @ {blk_off}+{blk_cnt}"
    return data


def zero_pad_to_exact(img: Path, target_size: int):
    cur = img.stat().st_size
    assert cur <= target_size, f"{img.name} ({cur} B) exceeds target slot size ({target_size} B)!"
    if cur < target_size:
        with img.open("ab") as f:
            rem = target_size - cur
            chunk = b"\x00" * (1 << 20)
            while rem > 0:
                n = min(rem, len(chunk))
                f.write(chunk[:n])
                rem -= n
    assert img.stat().st_size == target_size


def repack_boot_variant(src_boot: Path, kernel_image: Path, work_dir: Path, out_boot: Path, label: str) -> dict:
    bdir = work_dir / f"boot_{label}"
    if bdir.exists():
        shutil.rmtree(bdir)
    bdir.mkdir(parents=True)
    assert src_boot.exists() and kernel_image.exists()

    p4.run([str(MAGISKBOOT), "unpack", "-h", str(src_boot)], cwd=bdir)
    shutil.copy2(kernel_image, bdir / "kernel")
    p4.run([str(MAGISKBOOT), "repack", str(src_boot), str(out_boot)], cwd=bdir)
    assert KVER.encode() in out_boot.read_bytes(), f"{KVER} missing in {out_boot.name}"
    info = {
        "file": out_boot.name,
        "size": out_boot.stat().st_size,
        "sha256": p4.sha256_file(out_boot),
        "kernel_image_bytes": kernel_image.stat().st_size,
    }
    shutil.rmtree(bdir)
    print(f"[BOOT-{label.upper()}] {out_boot.name}: {info['size']} B, sha256={info['sha256'][:16]}...", flush=True)
    return info


def build_zero_resize_dlkm(part_key: str, orig_img: Path, artifacts: Path, work_dir: Path, out_612: Path, out_v80: Path, ko_pool: dict[str, Path]) -> dict:
    selinux_ctx = "u:object_r:system_dlkm_file:s0" if part_key == "system_dlkm" else "u:object_r:vendor_file:s0"
    assert orig_img.exists(), f"Missing v8.0 lpunpack base image: {orig_img}"
    slot_bytes = orig_img.stat().st_size
    pdir = work_dir / f"dlkm_{part_key}"
    if pdir.exists():
        shutil.rmtree(pdir)
    pdir.mkdir(parents=True)

    ro_mnt = pdir / "ro_mnt"
    upper = pdir / "upper"
    ovl_work = pdir / "ovl_work"
    ovl_mnt = pdir / "ovl_mnt"
    ver_mnt = pdir / "ver_mnt"
    for d in (ro_mnt, upper, ovl_work, ovl_mnt, ver_mnt):
        d.mkdir()

    print(f"\n=== [{part_key}] Staging read-only v8.0 baseline ({slot_bytes / (1<<20):.2f} MiB) ===", flush=True)
    shutil.copyfile(orig_img, out_v80)
    assert out_v80.stat().st_size == slot_bytes

    raw_new = pdir / f"{part_key}_raw_612.img"
    ro_mounted = False
    ovl_mounted = False
    mod_stats = {}

    try:
        p4.run(["mount", "-o", "ro,loop", str(out_v80), str(ro_mnt)])
        ro_mounted = True
        p4.run(["mount", "-t", "overlay", "overlay",
                "-o", f"lowerdir={ro_mnt},upperdir={upper},workdir={ovl_work}", str(ovl_mnt)])
        ovl_mounted = True

        if part_key == "system_dlkm":
            mods_root = ovl_mnt / "lib/modules"
            orig_stems: list[str] = []
            for old_d in list(mods_root.iterdir()):
                if old_d.is_dir():
                    ml = old_d / "modules.load"
                    if ml.exists():
                        for line in ml.read_text(errors="replace").splitlines():
                            if line.strip():
                                orig_stems.append(Path(line.strip()).stem.replace("-", "_"))
                    shutil.rmtree(old_d)
            kdir = mods_root / KVER
            kernel_sub = kdir / "kernel"
            kernel_sub.mkdir(parents=True)
            p4.set_android_file_attrs(kdir, selinux_ctx, is_dir=True)
            p4.set_android_file_attrs(kernel_sub, selinux_ctx, is_dir=True)
            sys_kos = [ko for ko in sorted((artifacts / "system_dlkm").rglob("*.ko")) if not p4.is_test_module(ko.name)]
            stem_to_rel: dict[str, str] = {}
            for ko in sys_kos:
                dst = kernel_sub / ko.name
                shutil.copy2(ko, dst)
                p4.set_android_file_attrs(dst, selinux_ctx, is_dir=False)
                stem_to_rel[ko.stem.replace("-", "_")] = f"kernel/{ko.name}"
            p4.run(["/usr/sbin/depmod", "-b", str(ovl_mnt), KVER])
            dep_map: dict[str, list[str]] = {}
            for line in (kdir / "modules.dep").read_text(errors="replace").splitlines():
                if ":" in line:
                    lhs, rhs = line.split(":", 1)
                    dep_map[lhs.strip()] = [d.strip() for d in rhs.split() if d.strip()]
            load_rels: list[str] = []
            seen: set[str] = set()

            def add_rel(rel: str):
                if rel in seen or rel not in dep_map:
                    return
                seen.add(rel)
                for d in dep_map[rel]:
                    add_rel(d)
                load_rels.append(rel)

            for st in orig_stems + ["cs_dsp", "zsmalloc", "zram", "mtd", "cifs"]:
                if st in stem_to_rel:
                    add_rel(stem_to_rel[st])
            for rel in sorted(dep_map):
                add_rel(rel)
            (kdir / "modules.load").write_text("\n".join(load_rels) + "\n")
            for f in sorted(kdir.rglob("*")):
                p4.set_android_file_attrs(f, selinux_ctx, is_dir=f.is_dir())
            mod_stats = {"installed_612_ko": len(sys_kos), "modules_load_count": len(load_rels)}

            p4.run([
                "mkfs.erofs",
                "-zlz4hc,12",
                "-C", "65536",
                "-Efragments,dedupe",
                "-b4096",
                "-T", "1230768000",
                f"--mount-point=/{part_key}",
                str(raw_new),
                str(ovl_mnt),
            ])
        else:
            mod_dir = ovl_mnt / "lib/modules"
            orig_load = (mod_dir / "modules.load").read_text().splitlines() if (mod_dir / "modules.load").exists() else []
            orig_kos = sorted(mod_dir.glob("*.ko"))
            replaced = removed = added = 0
            for old_ko in orig_kos:
                stem = old_ko.stem.replace("-", "_")
                new_ko = ko_pool.get(old_ko.name) or ko_pool.get(stem)
                if new_ko:
                    shutil.copy2(new_ko, old_ko)
                    p4.set_android_file_attrs(old_ko, selinux_ctx, is_dir=False)
                    replaced += 1
                else:
                    old_ko.unlink()
                    removed += 1
            for sub in ("soc_modules", "oot_modules", "dcm_modules"):
                sd = artifacts / sub
                if not sd.exists():
                    continue
                for ko in sorted(sd.rglob("*.ko")):
                    if ko.name in ("oplus_hans.ko", "oplus_network_vnet.ko") or p4.is_test_module(ko.name):
                        continue
                    dst = mod_dir / ko.name
                    if not dst.exists():
                        shutil.copy2(ko, dst)
                        p4.set_android_file_attrs(dst, selinux_ctx, is_dir=False)
                        added += 1
            meta_stats = p4.regenerate_flat_module_metadata(
                mod_dir, dep_prefix="/vendor/lib/modules/", orig_load_order=orig_load, include_all_in_load=True
            )
            for mf in ("modules.dep", "modules.alias", "modules.softdep", "modules.load"):
                if (mod_dir / mf).exists():
                    p4.set_android_file_attrs(mod_dir / mf, selinux_ctx, is_dir=False)
            mod_stats = {
                "orig_v80_ko": len(orig_kos),
                "replaced_612_ko": replaced,
                "added_612_ko": added,
                "removed_stale_66_ko": removed,
                "final_612_ko": meta_stats["ko_count"],
                "modules_load_count": meta_stats["load_count"],
                "blocklist_rules_respected": meta_stats["blocked_rules"],
            }
            p4.run([
                "mkfs.erofs",
                "-zlz4hc,9",
                "-b4096",
                "-T", "1230768000",
                f"--mount-point=/{part_key}",
                str(raw_new),
                str(ovl_mnt),
            ])
    finally:
        if ovl_mounted:
            p4.run(["umount", str(ovl_mnt)], check=False)
        if ro_mounted:
            p4.run(["umount", str(ro_mnt)], check=False)

    raw_size = raw_new.stat().st_size
    assert raw_size <= slot_bytes, f"{part_key} EROFS ({raw_size} B) exceeds v8.0 slot ({slot_bytes} B)!"
    shutil.copyfile(raw_new, out_612)
    zero_pad_to_exact(out_612, slot_bytes)

    p4.run(["fsck.erofs", "--extract", str(out_612)])
    xattrs = {}
    p4.run(["mount", "-o", "ro,loop", str(out_612), str(ver_mnt)])
    try:
        checks = [f"lib/modules/{KVER}/modules.dep", "etc/build.prop"] if part_key == "system_dlkm" else ["lib/modules/modules.dep", "lib/modules/modules.blocklist"]
        for rel in checks:
            tp = ver_mnt / rel
            if tp.exists():
                ctx = os.getxattr(tp, "security.selinux").rstrip(b"\x00").decode("ascii", errors="replace")
                assert ctx == selinux_ctx, f"Bad SELinux xattr on {part_key}/{rel}: {ctx}"
                xattrs[rel] = ctx
    finally:
        p4.run(["umount", str(ver_mnt)], check=False)

    info = {
        "partition": part_key,
        "slot_bytes": slot_bytes,
        "raw_erofs_612_bytes": raw_size,
        "fits_in_v80_slot": True,
        "zero_resize_verified": True,
        "erofs_fsck_passed": True,
        "selinux_xattrs_verified": xattrs,
        "sha256_612": p4.sha256_file(out_612),
        "sha256_v80": p4.sha256_file(out_v80),
        "mod_stats": mod_stats,
    }
    print(f"[PASS] {part_key}: raw_612={raw_size/(1<<20):.2f} MiB <= slot={slot_bytes/(1<<20):.2f} MiB (ZERO RESIZE!), fsck+xattrs OK", flush=True)
    shutil.rmtree(pdir)
    return info


def build_surgical_slices(part_key: str, orig_img: Path, artifacts: Path, work_dir: Path, payload_dir: Path) -> dict:
    assert orig_img.exists(), f"Missing v8.0 lpunpack base image: {orig_img}"
    slot_bytes = orig_img.stat().st_size
    pdir = work_dir / f"surg_{part_key}"
    if pdir.exists():
        shutil.rmtree(pdir)
    pdir.mkdir(parents=True)

    src_img = orig_img
    new_img = pdir / f"{part_key}_612.img"
    ro_mnt = pdir / "ro_mnt"
    ver_mnt = pdir / "ver_mnt"
    ro_mnt.mkdir()
    ver_mnt.mkdir()

    if part_key == "vendor":
        target_rel = "etc/hans/oplus_hans.ko"
        src_ko = artifacts / "oplus_bridges/oplus_hans.ko"
        cfg_names = ("thermalbreakboostconfig.xml",)
        xattr_checks = ["etc/hans/oplus_hans.ko", "build.prop", "bin/hw/xmvibproxy", "bin/cos17_thermal_once"]
        required_v80_prefixes = {
            "bin/hw/xmvibproxy": "459b3526",
            "bin/cos17_thermal_once": "ff44849a",
            "etc/perf/thermalbreakboostconfig.xml": "157f66fa",
        }
    else:
        target_rel = "lib/modules/oplus_network_vnet.ko"
        src_ko = artifacts / "oplus_bridges/oplus_network_vnet.ko"
        cfg_names = ("thermalbreakboostconfig.xml", "CameraPowerOptFeature.xml")
        xattr_checks = [
            "lib/modules/oplus_network_vnet.ko",
            "etc/build.prop",
            "lib64/camera/plugins/com.xiaomi.plugin.facealignpreview.so",
            "lib64/libmorpho_Depurple.so",
        ]
        required_v80_prefixes = {
            "lib64/camera/plugins/com.xiaomi.plugin.facealignpreview.so": "916fa074",
            "lib64/libmorpho_Depurple.so": "95ab405a",
            "etc/thermalbreakboostconfig.xml": "262d586a",
        }

    assert src_ko.exists(), f"{src_ko} missing!"
    print(f"\n=== [{part_key}] Building surgical v8.0 -> 6.12.119 slices ({slot_bytes/(1<<20):.1f} MiB) ===", flush=True)

    p4.run(["mount", "-o", "ro,loop", str(src_img), str(ro_mnt)])
    try:
        before_preserved: dict[str, str] = {}
        for cn in cfg_names:
            for p in ro_mnt.rglob(cn):
                before_preserved[str(p.relative_to(ro_mnt))] = p4.sha256_file(p)
        for rel, want_pref in required_v80_prefixes.items():
            fp = ro_mnt / rel
            assert fp.exists(), f"Missing expected v8.0 asset {part_key}/{rel}"
            got_sha = p4.sha256_file(fp)
            assert got_sha.startswith(want_pref), f"v8.0 asset {part_key}/{rel} hash mismatch: {got_sha} != {want_pref}*"
            before_preserved[rel] = got_sha
        if part_key == "odm":
            rtps = sorted(ro_mnt.glob("firmware/5[0-2][0-9]_dada*_P_RTP.bin"))
            assert len(rtps) == 30, f"Expected 30 dada RTP waveforms in v8.0 odm, found {len(rtps)}"
            for p in rtps:
                before_preserved[str(p.relative_to(ro_mnt))] = p4.sha256_file(p)
            cam_files = [p for p in sorted((ro_mnt / "etc/camera").rglob("*")) if p.is_file()]
            assert len(cam_files) >= 5, f"Expected tuned camera configs in v8.0 odm/etc/camera, found {len(cam_files)}"
            for p in cam_files:
                before_preserved[str(p.relative_to(ro_mnt))] = p4.sha256_file(p)
    finally:
        p4.run(["umount", str(ro_mnt)], check=False)

    s_info = p4.surgical_erofs_replace_file(src_img, new_img, target_rel, src_ko)

    p4.run(["fsck.erofs", "--extract", str(new_img)])
    xattrs = {}
    p4.run(["mount", "-o", "ro,loop", str(new_img), str(ver_mnt)])
    try:
        for rel in xattr_checks:
            tp = ver_mnt / rel
            if tp.exists():
                ctx = os.getxattr(tp, "security.selinux").rstrip(b"\x00").decode("ascii", errors="replace")
                assert ctx.startswith("u:object_r:"), f"Bad xattr on {part_key}/{rel}: {ctx}"
                xattrs[rel] = ctx
        got_ko_sha = p4.sha256_file(ver_mnt / target_rel)
        want_ko_sha = p4.sha256_file(src_ko)
        assert got_ko_sha == want_ko_sha, f"Mounted readback mismatch on {part_key}/{target_rel}"
        after_preserved = {rel: p4.sha256_file(ver_mnt / rel) for rel in before_preserved}
        assert before_preserved == after_preserved, f"Preserved v8.0 asset mutated on {part_key}!"
    finally:
        p4.run(["umount", str(ver_mnt)], check=False)

    ino_blk = (s_info["nid"] * 32) // 4096
    slice_specs = [
        (0, 1),
        (ino_blk, 1),
        (s_info["appended_blocks_start"], s_info["appended_blocks_count"]),
    ]

    dir_v80 = payload_dir / f"v80/{part_key}_slices"
    dir_612 = payload_dir / f"612/{part_key}_slices"
    dir_v80.mkdir(parents=True, exist_ok=True)
    dir_612.mkdir(parents=True, exist_ok=True)

    slice_lines = ["# blk_off blk_cnt sha256_v80 sha256_612 entry_v80 entry_612"]
    slices_meta = []
    for off, cnt in slice_specs:
        b_v80 = read_blocks(src_img, off, cnt)
        b_612 = read_blocks(new_img, off, cnt)
        assert b_v80 != b_612, f"Expected change at {part_key} blk {off}"
        sh_v80 = sha256_bytes(b_v80)
        sh_612 = sha256_bytes(b_612)
        fn = f"blk_{off}_{cnt}.bin"
        (dir_v80 / fn).write_bytes(b_v80)
        (dir_612 / fn).write_bytes(b_612)
        ent_v80 = f"payload/v80/{part_key}_slices/{fn}"
        ent_612 = f"payload/612/{part_key}_slices/{fn}"
        slice_lines.append(f"{off} {cnt} {sh_v80} {sh_612} {ent_v80} {ent_612}")
        slices_meta.append({"blk_off": off, "blk_cnt": cnt, "sha256_v80": sh_v80, "sha256_612": sh_612})

    (payload_dir / f"{part_key}_slices.txt").write_text("\n".join(slice_lines) + "\n")

    v80_summary = {rel: after_preserved[rel] for rel in required_v80_prefixes}
    if part_key == "odm":
        v80_summary["dada_rtp_waveforms_verified"] = 30
        v80_summary["odm_etc_camera_files_verified"] = sum(1 for k in after_preserved if k.startswith("etc/camera/"))

    info = {
        "partition": part_key,
        "slot_bytes": slot_bytes,
        "fits_in_v80_slot": True,
        "zero_resize_verified": True,
        "erofs_fsck_passed": True,
        "selinux_xattrs_verified": xattrs,
        "mounted_readback_sha256_verified": True,
        "mounted_readback_sha256": want_ko_sha,
        "v80_assets_verified_intact": v80_summary,
        "preserved_files_total_verified": len(after_preserved),
        "full_sha256_v80": p4.sha256_file(src_img),
        "full_sha256_612": p4.sha256_file(new_img),
        "slices": slices_meta,
        "total_slice_bytes": sum(c * 4096 for _, c in slice_specs),
    }
    print(
        f"[PASS] {part_key}: {len(slice_specs)} slices ({info['total_slice_bytes']//1024} KiB), "
        f"fsck+readback+xattrs+{len(after_preserved)} v8.0 files 100% intact!",
        flush=True,
    )
    shutil.rmtree(pdir)
    return info


def write_zip_from_entries(out_zip: Path, file_map: dict[str, Path | bytes]) -> dict:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        for rel in sorted(file_map):
            src = file_map[rel]
            zi = zipfile.ZipInfo(rel, date_time=(2026, 11, 29, 14, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            is_exec = rel.endswith("update-binary") or rel.endswith("keycheck")
            zi.external_attr = (0o100755 if is_exec else 0o100644) << 16
            if isinstance(src, Path):
                with src.open("rb") as fh:
                    zf.writestr(zi, fh.read())
            else:
                zf.writestr(zi, src)
    with zipfile.ZipFile(out_zip, "r") as zf:
        bad = zf.testzip()
        assert bad is None, f"Corrupt ZIP entry in {out_zip}: {bad}"
        entries = [(zi.filename, zi.file_size, zi.compress_size) for zi in zf.infolist()]
    sha = p4.sha256_file(out_zip)
    sz = out_zip.stat().st_size
    print(f"[ZIP OK] {out_zip.name}: {sz/(1<<20):.2f} MiB ({len(entries)} entries), sha256={sha}", flush=True)
    return {"file": out_zip.name, "path": str(out_zip), "bytes": sz, "sha256": sha, "entries": entries}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifacts-bakasu", required=True, type=Path)
    ap.add_argument("--image-ksu", required=True, type=Path)
    ap.add_argument("--orig-dir", required=True, type=Path, help="Read-only v8.0 lpunpack+boot images directory")
    ap.add_argument("--keycheck", type=Path, default=KEYCHECK_BIN)
    ap.add_argument("--work-dir", required=True, type=Path)
    ap.add_argument("--out-zip", required=True, type=Path)
    ap.add_argument("--variants-dir", required=True, type=Path)
    args = ap.parse_args()

    assert args.keycheck.exists(), f"Static ARM64 keycheck binary missing: {args.keycheck}"
    orig_dir = args.orig_dir.resolve()
    for req in ("boot.img", "vendor_boot_stock.img", "vendor_boot_uvoc.img", "system_dlkm_a.img", "vendor_dlkm_a.img", "vendor_a.img", "odm_a.img"):
        assert (orig_dir / req).exists(), f"Missing v8.0 base image: {orig_dir / req}"

    work_dir = args.work_dir.resolve()
    stage = work_dir / "zip_stage"
    if stage.exists():
        shutil.rmtree(stage)
    payload_612 = stage / "payload/612"
    payload_v80 = stage / "payload/v80"
    payload_bin = stage / "payload/bin"
    meta_dir = stage / "META-INF/com/google/android"
    for d in (payload_612, payload_v80, payload_bin, meta_dir):
        d.mkdir(parents=True)

    ko_pool = p4.collect_built_ko_pool(args.artifacts_bakasu)
    print(f"[TWRP-V4-v8.0] Loaded {len(ko_pool)//2} unique 6.12.119 .ko modules + static ARM64 keycheck ({args.keycheck.stat().st_size} B)", flush=True)

    # 1. Repack dual 6.12.119 boot images against v8.0 boot.img (BakaSU 35289 + KernelSU 32741)
    img_bakasu = args.artifacts_bakasu / "boot/Image-bakasu"
    if not img_bakasu.exists():
        img_bakasu = args.artifacts_bakasu / "boot/Image"
    boot_bakasu = repack_boot_variant(orig_dir / "boot.img", img_bakasu, work_dir, payload_612 / "boot_bakasu.img", "bakasu")
    boot_ksu = repack_boot_variant(orig_dir / "boot.img", args.image_ksu, work_dir, payload_612 / "boot_ksu.img", "ksu")

    # 2. Build 6.12.119 vendor_boot_stock.img & vendor_boot_uvoc.img against v8.0 vendor_boot
    vb_612 = p4.build_vendor_boot_imgs(args.artifacts_bakasu, work_dir, payload_612, ko_pool)

    # 3. Copy exact read-only v8.0 original boot & vendor_boot_{stock,uvoc}
    for name in ("boot.img", "vendor_boot_stock.img", "vendor_boot_uvoc.img"):
        shutil.copy2(orig_dir / name, payload_v80 / name)

    v80_boot_info = {"size": (payload_v80 / "boot.img").stat().st_size, "sha256": p4.sha256_file(payload_v80 / "boot.img")}
    v80_vb_stock_info = {"size": (payload_v80 / "vendor_boot_stock.img").stat().st_size, "sha256": p4.sha256_file(payload_v80 / "vendor_boot_stock.img")}
    v80_vb_uvoc_info = {"size": (payload_v80 / "vendor_boot_uvoc.img").stat().st_size, "sha256": p4.sha256_file(payload_v80 / "vendor_boot_uvoc.img")}

    # 4. Build zero-resize 6.12.119 & exact v8.0 system_dlkm and vendor_dlkm
    sysdlkm_info = build_zero_resize_dlkm(
        "system_dlkm", orig_dir / "system_dlkm_a.img", args.artifacts_bakasu, work_dir,
        payload_612 / "system_dlkm.img", payload_v80 / "system_dlkm.img", ko_pool
    )
    vdlkm_info = build_zero_resize_dlkm(
        "vendor_dlkm", orig_dir / "vendor_dlkm_a.img", args.artifacts_bakasu, work_dir,
        payload_612 / "vendor_dlkm.img", payload_v80 / "vendor_dlkm.img", ko_pool
    )

    # 5. Build surgical 3-slice v8.0 vendor & odm forward + restore slices (with full v8.0 asset assertions!)
    vendor_info = build_surgical_slices("vendor", orig_dir / "vendor_a.img", args.artifacts_bakasu, work_dir, stage / "payload")
    odm_info = build_surgical_slices("odm", orig_dir / "odm_a.img", args.artifacts_bakasu, work_dir, stage / "payload")

    # 6. Emit checksums.env, keycheck, update-binary, dummy updater-script
    env_lines = [
        f'SHA_612_BOOT_BAKASU="{boot_bakasu["sha256"]}"',
        f'SHA_612_BOOT_BAKASU_BYTES={boot_bakasu["size"]}',
        f'SHA_612_BOOT_KSU="{boot_ksu["sha256"]}"',
        f'SHA_612_BOOT_KSU_BYTES={boot_ksu["size"]}',
        f'SHA_612_VBOOT_STOCK="{vb_612["vendor_boot_stock"]["sha256"]}"',
        f'SHA_612_VBOOT_STOCK_BYTES={vb_612["vendor_boot_stock"]["size"]}',
        f'SHA_612_VBOOT_UVOC="{vb_612["vendor_boot_uvoc"]["sha256"]}"',
        f'SHA_612_VBOOT_UVOC_BYTES={vb_612["vendor_boot_uvoc"]["size"]}',
        f'SHA_612_SYSDLKM="{sysdlkm_info["sha256_612"]}"',
        f'SHA_612_SYSDLKM_BYTES={sysdlkm_info["slot_bytes"]}',
        f'SHA_612_VDLKM="{vdlkm_info["sha256_612"]}"',
        f'SHA_612_VDLKM_BYTES={vdlkm_info["slot_bytes"]}',
        f'SHA_V80_BOOT="{v80_boot_info["sha256"]}"',
        f'SHA_V80_BOOT_BYTES={v80_boot_info["size"]}',
        f'SHA_V80_VBOOT_STOCK="{v80_vb_stock_info["sha256"]}"',
        f'SHA_V80_VBOOT_STOCK_BYTES={v80_vb_stock_info["size"]}',
        f'SHA_V80_VBOOT_UVOC="{v80_vb_uvoc_info["sha256"]}"',
        f'SHA_V80_VBOOT_UVOC_BYTES={v80_vb_uvoc_info["size"]}',
        f'SHA_V80_SYSDLKM="{sysdlkm_info["sha256_v80"]}"',
        f'SHA_V80_SYSDLKM_BYTES={sysdlkm_info["slot_bytes"]}',
        f'SHA_V80_VDLKM="{vdlkm_info["sha256_v80"]}"',
        f'SHA_V80_VDLKM_BYTES={vdlkm_info["slot_bytes"]}',
    ]
    (stage / "payload/checksums.env").write_text("\n".join(env_lines) + "\n")
    shutil.copy2(args.keycheck, payload_bin / "keycheck")
    os.chmod(payload_bin / "keycheck", 0o755)
    shutil.copy2(UPDATE_BINARY_SRC, meta_dir / "update-binary")
    os.chmod(meta_dir / "update-binary", 0o755)
    (meta_dir / "updater-script").write_text("# Dummy file; real installer is META-INF/com/google/android/update-binary\n")

    manifest = {
        "installer_version": "v4-twrp-v8.0-keycheck-and-standalone-variants",
        "kernel_release": KVER,
        "device": "dada",
        "rom_baseline": "ColorOS 17 V6 Port MOD v8.0 (PLZ110_11.C.17_1180_202611291330)",
        "super_img_sha256": "9b0b2df9a3e38a4ed622a1351a950e82f8b1d776560957c0cc7e86e1f3e0a6c0",
        "zero_super_resize": True,
        "keycheck_aarch64_static": {
            "bytes": args.keycheck.stat().st_size,
            "sha256": p4.sha256_file(args.keycheck),
        },
        "root_variants": {
            "bakasu": {"ksu_version": 35289, "commit": "99ff0a27ca54", "boot": boot_bakasu},
            "kernelsu": {"ksu_version": 32741, "commit": "339c2ac700e7", "boot": boot_ksu},
        },
        "vendor_boot_612": vb_612,
        "v80_restore_boot": {
            "boot": v80_boot_info,
            "vendor_boot_stock": v80_vb_stock_info,
            "vendor_boot_uvoc": v80_vb_uvoc_info,
        },
        "partitions": {
            "system_dlkm": sysdlkm_info,
            "vendor_dlkm": vdlkm_info,
            "vendor": vendor_info,
            "odm": odm_info,
        },
    }
    (stage / "OTA_MANIFEST.json").write_text(json.dumps(manifest, indent=2))

    # 7. Package Interactive v4 All-In-One ZIP (contains keycheck + all 6.12 & v8.0 payloads)
    print(f"\n=== Packaging Interactive v4 All-In-One ZIP (v8.0 Target) ===", flush=True)
    all_entries = {str(p.relative_to(stage)): p for p in sorted(stage.rglob("*")) if p.is_file()}
    main_zip_info = write_zip_from_entries(args.out_zip, all_entries)
    manifest["zip_path"] = main_zip_info["path"]
    manifest["zip_bytes"] = main_zip_info["bytes"]
    manifest["zip_sha256"] = main_zip_info["sha256"]
    manifest["zip_entries"] = main_zip_info["entries"]

    # 8. Package 5 Standalone Zero-Prompt Instant-Flash Variant ZIPs (v8.0 Target)
    print(f"\n=== Packaging 5 Standalone Zero-Prompt Variant ZIPs (v8.0 Target) ===", flush=True)
    base_common = {
        "META-INF/com/google/android/update-binary": meta_dir / "update-binary",
        "META-INF/com/google/android/updater-script": meta_dir / "updater-script",
        "payload/checksums.env": stage / "payload/checksums.env",
        "payload/vendor_slices.txt": stage / "payload/vendor_slices.txt",
        "payload/odm_slices.txt": stage / "payload/odm_slices.txt",
        "OTA_MANIFEST.json": stage / "OTA_MANIFEST.json",
    }
    slices_612 = {
        str(p.relative_to(stage)): p
        for d in (payload_612 / "vendor_slices", payload_612 / "odm_slices")
        for p in sorted(d.glob("*.bin"))
    }
    slices_v80 = {
        str(p.relative_to(stage)): p
        for d in (payload_v80 / "vendor_slices", payload_v80 / "odm_slices")
        for p in sorted(d.glob("*.bin"))
    }

    variant_specs = [
        (
            "Kernel-6.12.119-tarostream-BakaSU-StockGPU-v8.0.zip",
            "612", "bakasu", "stock", "Kernel 6.12.119 + BakaSU (35289) + Stock GPU (v8.0)",
            {
                "payload/612/boot_bakasu.img": payload_612 / "boot_bakasu.img",
                "payload/612/vendor_boot_stock.img": payload_612 / "vendor_boot_stock.img",
                "payload/612/system_dlkm.img": payload_612 / "system_dlkm.img",
                "payload/612/vendor_dlkm.img": payload_612 / "vendor_dlkm.img",
                **slices_612,
            },
        ),
        (
            "Kernel-6.12.119-tarostream-BakaSU-UVOC_GPU-v8.0.zip",
            "612", "bakasu", "uvoc", "Kernel 6.12.119 + BakaSU (35289) + UVOC GPU (1100MHz, v8.0)",
            {
                "payload/612/boot_bakasu.img": payload_612 / "boot_bakasu.img",
                "payload/612/vendor_boot_uvoc.img": payload_612 / "vendor_boot_uvoc.img",
                "payload/612/system_dlkm.img": payload_612 / "system_dlkm.img",
                "payload/612/vendor_dlkm.img": payload_612 / "vendor_dlkm.img",
                "payload/612/dtb_0_uvoc_verified.diff": payload_612 / "dtb_0_uvoc_verified.diff",
                **slices_612,
            },
        ),
        (
            "Kernel-6.12.119-tarostream-KernelSU-StockGPU-v8.0.zip",
            "612", "kernelsu", "stock", "Kernel 6.12.119 + KernelSU (32741) + Stock GPU (v8.0)",
            {
                "payload/612/boot_ksu.img": payload_612 / "boot_ksu.img",
                "payload/612/vendor_boot_stock.img": payload_612 / "vendor_boot_stock.img",
                "payload/612/system_dlkm.img": payload_612 / "system_dlkm.img",
                "payload/612/vendor_dlkm.img": payload_612 / "vendor_dlkm.img",
                **slices_612,
            },
        ),
        (
            "Kernel-6.12.119-tarostream-KernelSU-UVOC_GPU-v8.0.zip",
            "612", "kernelsu", "uvoc", "Kernel 6.12.119 + KernelSU (32741) + UVOC GPU (1100MHz, v8.0)",
            {
                "payload/612/boot_ksu.img": payload_612 / "boot_ksu.img",
                "payload/612/vendor_boot_uvoc.img": payload_612 / "vendor_boot_uvoc.img",
                "payload/612/system_dlkm.img": payload_612 / "system_dlkm.img",
                "payload/612/vendor_dlkm.img": payload_612 / "vendor_dlkm.img",
                "payload/612/dtb_0_uvoc_verified.diff": payload_612 / "dtb_0_uvoc_verified.diff",
                **slices_612,
            },
        ),
        (
            "Restore-Kernel-6.6.163-v8.0-Original.zip",
            "v80", "v80-orig", "uvoc", "Restore Original ColorOS 17 v8.0 Kernel 6.6.163 (UVOC GPU)",
            {
                "payload/v80/boot.img": payload_v80 / "boot.img",
                "payload/v80/vendor_boot_uvoc.img": payload_v80 / "vendor_boot_uvoc.img",
                "payload/v80/system_dlkm.img": payload_v80 / "system_dlkm.img",
                "payload/v80/vendor_dlkm.img": payload_v80 / "vendor_dlkm.img",
                **slices_v80,
            },
        ),
    ]

    variants_manifest = {}
    for fname, mode, root_c, gpu_c, label, files in variant_specs:
        preset_env = (
            f'PRESET_MODE="{mode}"\n'
            f'PRESET_ROOT="{root_c}"\n'
            f'PRESET_GPU="{gpu_c}"\n'
            f'PRESET_LABEL="{label}"\n'
        ).encode("utf-8")
        v_entries = {**base_common, **files, "payload/preset.env": preset_env}
        v_info = write_zip_from_entries(args.variants_dir / fname, v_entries)
        v_info["mode"] = mode
        v_info["root"] = root_c
        v_info["gpu"] = gpu_c
        v_info["label"] = label
        variants_manifest[fname] = v_info

    manifest["standalone_variants"] = variants_manifest
    report_path = args.out_zip.with_suffix(".manifest.json")
    report_path.write_text(json.dumps(manifest, indent=2))
    shutil.rmtree(stage)
    print(f"\n[TWRP-V4-v8.0 ALL COMPLETE] Interactive v4 + 5 Standalone Zero-Prompt ZIPs -> {report_path}", flush=True)


if __name__ == "__main__":
    main()
