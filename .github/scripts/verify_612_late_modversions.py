#!/usr/bin/env python3
"""Verify the late Stage 5 modpost edges in the just-staged build artifacts."""

import argparse
from pathlib import Path
import struct
import sys

from build_dodge_soc_612 import ModuleElf, read_symvers, require


def check_edge(provider, consumer, symvers, symbols):
    exports = ModuleElf(provider).exports()
    rows = read_symvers(symvers)
    undefined, versions, depends = ModuleElf(consumer).consumer()
    for name in symbols:
        require(name in rows, f"{symvers}: no provider row for {name}")
        crc, owner, kind, namespace = rows[name]
        require(Path(owner).name == provider.stem and exports.get(name) == (crc, kind, namespace),
                f"{provider.name}: staged ELF does not match the provider row for {name}")
        require(name in undefined and versions.get(name) == crc,
                f"{consumer.name}: missing import or incorrect consumer CRC for {name}")
    require(provider.stem.replace('-', '_') in depends,
            f"{consumer.name}: no modinfo dependency on {provider.stem}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dist", type=Path)
    dist = ap.parse_args().dist
    oot, dcm = dist / "oot_modules", dist / "dcm_modules"
    check_edge(oot / "cnss_utils.ko", oot / "btpower.ko",
               dist / "logs/stage5_oot_qcom_wlan_platform.symvers", ("cnss_utils_fmd_status",))
    check_edge(dcm / "millet_core.ko", dcm / "binder_gki.ko",
               dcm / "logs/millet_core.symvers", ("millet_binder_switch", "millet_debug"))
    print("[stage5] Verified staged CNSS/BT and Millet/binder ELF imports, CRCs and dependencies")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, struct.error) as err:
        sys.exit(f"[stage5] ERROR: {err}")
