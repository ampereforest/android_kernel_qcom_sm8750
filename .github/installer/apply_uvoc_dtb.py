#!/usr/bin/env python3
"""
Apply the validated Xiaomi 15 (dada, SM8750 speed_bin=232 / 0xe8) 14-level GPU UVOC
curve (peak 1100 MHz @ TURBO 0x180) onto a DTB or multi-DTB blob inside staging/,
and perform full dtc round-trip diff verification (0 changes outside qcom,gpu-pwrlevels-2).
"""
import argparse
import difflib
import re
import struct
import subprocess
import sys
from pathlib import Path

CORNER_TO_HEX = {
    "RETENTION": 0x10,
    "MIN_SVS":   0x30,
    "LSVS_D3":   0x32,
    "LSVS_D2":   0x34,
    "LSVS_D1":   0x38,
    "LSVS_D0":   0x3C,
    "LSVS":      0x40,
    "LSVS_P1":   0x48,
    "LSVS_L1":   0x50,
    "LSVS_L2":   0x60,
    "SVS":       0x80,
    "SVS_L0":    0x90,
    "SVS_L1":    0xC0,
    "SVS_L2":    0xE0,
    "NOM":       0x100,
    "NOM_L0":    0x120,
    "NOM_L1":    0x140,
    "NOM_L2":    0x150,
    "TURBO":     0x180,
    "TURBO_L1":  0x1A0,
    "TURBO_L3":  0x1C0,
}

UVOC_TARGETS = [
    (0,  1100000000, "TURBO"),
    (1,  1050000000, "NOM_L2"),
    (2,   967000000, "NOM"),
    (3,   900000000, "SVS_L2"),
    (4,   840000000, "SVS_L1"),
    (5,   780000000, "SVS_L0"),
    (6,   680000000, "SVS"),
    (7,   620000000, "LSVS_L2"),
    (8,   525000000, "LSVS_P1"),
    (9,   443000000, "LSVS_D0"),
    (10,  389000000, "LSVS_D1"),
    (11,  342000000, "LSVS_D2"),
    (12,  222000000, "MIN_SVS"),
    (13,  160000000, "RETENTION"),
]


def find_node_span(text: str, node_name: str) -> tuple[int, int]:
    idx = text.find(node_name)
    if idx < 0:
        raise RuntimeError(f"Node {node_name} not found")
    brace = text.find("{", idx)
    depth = 0
    for i in range(brace, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                end = text.find(";", i)
                return idx, end + 1
    raise RuntimeError(f"Unbalanced braces for {node_name}")


def patch_pwrlevels_2(dts_text: str) -> str:
    start, end = find_node_span(dts_text, "qcom,gpu-pwrlevels-2")
    node = dts_text[start:end]
    sb = re.search(r"qcom,speed-bin\s*=\s*<(0x[0-9a-fA-F]+)>", node)
    if not sb or int(sb.group(1), 16) != 0xE8:
        raise RuntimeError(f"Expected speed-bin 0xe8 (232), got {sb.group(1) if sb else None}")

    target_map = {reg: (freq, CORNER_TO_HEX[cname]) for reg, freq, cname in UVOC_TARGETS}

    def repl_level(m: re.Match) -> str:
        reg = int(m.group(1))
        block = m.group(0)
        if reg not in target_map:
            return block
        new_freq, new_lvl = target_map[reg]
        assert new_freq <= 1100000000
        block, n1 = re.subn(r"(qcom,gpu-freq\s*=\s*<)0x[0-9a-fA-F]+(>)", rf"\g<1>0x{new_freq:x}\2", block, count=1)
        block, n2 = re.subn(r"(qcom,level\s*=\s*<)0x[0-9a-fA-F]+(>)", rf"\g<1>0x{new_lvl:x}\2", block, count=1)
        if n1 != 1 or n2 != 1:
            raise RuntimeError(f"Failed replacing freq/level at @{reg}")
        return block

    patched_node, count = re.subn(r"qcom,gpu-pwrlevel@(\d+)\s*\{.*?\};", repl_level, node, flags=re.S)
    assert count == 14, f"Expected 14 levels patched, got {count}"
    return dts_text[:start] + patched_node + dts_text[end:]


def split_dtbs(blob: bytes) -> list[bytes]:
    out = []
    off = 0
    while off < len(blob):
        magic = struct.unpack_from(">I", blob, off)[0]
        if magic != 0xD00DFEED:
            if all(b == 0 for b in blob[off:]):
                break
            raise RuntimeError(f"Bad FDT magic 0x{magic:08x} at {off}")
        sz = struct.unpack_from(">I", blob, off + 4)[0]
        out.append(blob[off:off + sz])
        off += sz
    return out


def patch_dtb_blob(in_dtb: Path, out_dtb: Path, work_dir: Path, diff_out: Path | None = None):
    work_dir.mkdir(parents=True, exist_ok=True)
    dtbs = split_dtbs(in_dtb.read_bytes())
    assert len(dtbs) >= 1, "Empty DTB blob"

    # Patch DTB #0 (verify speed_bin=0xe8 exists in DTB #0)
    dtb0_in = work_dir / "dtb_0_in.dtb"
    dts0_in = work_dir / "dtb_0_in.dts"
    dts0_out = work_dir / "dtb_0_uvoc.dts"
    dtb0_out = work_dir / "dtb_0_uvoc.dtb"
    dts0_rt = work_dir / "dtb_0_roundtrip.dts"

    dtb0_in.write_bytes(dtbs[0])
    subprocess.run(["dtc", "-I", "dtb", "-O", "dts", "-o", str(dts0_in), str(dtb0_in)], check=True, capture_output=True)
    stock_dts = dts0_in.read_text()
    uvoc_dts = patch_pwrlevels_2(stock_dts)
    dts0_out.write_text(uvoc_dts)

    subprocess.run(["dtc", "-I", "dts", "-O", "dtb", "-o", str(dtb0_out), str(dts0_out)], check=True, capture_output=True)
    subprocess.run(["dtc", "-I", "dtb", "-O", "dts", "-o", str(dts0_rt), str(dtb0_out)], check=True, capture_output=True)

    rt_dts = dts0_rt.read_text()
    s0, e0 = find_node_span(stock_dts, "qcom,gpu-pwrlevels-2")
    s1, e1 = find_node_span(rt_dts, "qcom,gpu-pwrlevels-2")
    assert stock_dts[:s0] == rt_dts[:s1] and stock_dts[e0:] == rt_dts[e1:], "Unexpected diff outside qcom,gpu-pwrlevels-2!"

    if diff_out:
        diff_txt = "".join(difflib.unified_diff(
            stock_dts.splitlines(keepends=True),
            rt_dts.splitlines(keepends=True),
            fromfile="dtb_0_stock.dts",
            tofile="dtb_0_uvoc.dts",
            n=2,
        ))
        diff_out.write_text(diff_txt)

    dtbs[0] = dtb0_out.read_bytes()
    out_dtb.write_bytes(b"".join(dtbs))
    print(f"[UVOC] Patched {in_dtb.name} ({len(dtbs)} DTBs) -> {out_dtb} ({out_dtb.stat().st_size} B), round-trip 0-delta outside pwrlevels-2 OK")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in-dtb", required=True, type=Path)
    ap.add_argument("--out-dtb", required=True, type=Path)
    ap.add_argument("--work-dir", required=True, type=Path)
    ap.add_argument("--diff-out", type=Path, default=None)
    args = ap.parse_args()
    patch_dtb_blob(args.in_dtb, args.out_dtb, args.work_dir, args.diff_out)


if __name__ == "__main__":
    main()
