#!/usr/bin/env python3
"""
Build Dodge-CLO SM8750 (sun) 6.12 SoC modules cleanly against cached GKI 6.12.120 out_gki
by AST-parsing all **/modules.bzl files in dodge-sm8750-qcom and configs/sun_perf*.bzl.

Two-pass Kbuild architecture:
  1. Generate soc_autoconf.h (excluding symbols already defined in GKI autoconf.h).
  2. Emit clean per-directory Kbuild files enforcing -mgeneral-regs-only across all
     enabled SM8750 modules and compile all .o objects in parallel (make -k).
  3. Filter to every module whose .o objects compiled cleanly, re-emit Kbuild, and
     run a clean MODPOST pass so all 200+ SM8750 modules resolve inter-module symbols
      and emit one unified Module.symvers for Stage 4b/5a/5b.
After Stage 4b MCA, --relink-after-mca reuses the retained Pass 2 M-tree to
version the three Stage 4a consumers of MCA, without restaging other modules.
"""
import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

DADA_OVERRIDES = {
    "CONFIG_ARCH_SUN": "y",
    "CONFIG_MI_HARDWARE_ID": "m",
    "CONFIG_XIAOMI_IR_SPI": "m",
    "CONFIG_HL7603_BOOST": "m",
    "CONFIG_INPUT_FINGERPRINT": "y",
    "CONFIG_FINGERPRINT_MI_FP": "m",
    "CONFIG_GPIO_MI_T1": "m",
    "CONFIG_XIAOMI_WIFI_GPIO": "m",
    "CONFIG_MI_THERMAL_INTERFACE": "m",
    "CONFIG_MI_THERMAL_INTERFACE_MCA": "y",
    "CONFIG_XM_POWER_SUPPLY": "m",
    "CONFIG_MITEE": "m",
    "CONFIG_QTI_BATTERY_CHARGER": "n",
    "CONFIG_TEE": "n",
    "CONFIG_QCOM_PANEL_EVENT_NOTIFIER": "m",
    "CONFIG_INPUT_QCOM_HV_HAPTICS": "m",
    "CONFIG_SCHED_WALT": "m",
    "CONFIG_QCOM_SCM": "m",
    "CONFIG_QTEE_SHM_BRIDGE": "y",
    "CONFIG_QCOM_TZMEM": "m",
    "CONFIG_QCOM_TZMEM_MODE_SHMBRIDGE": "y",
    "CONFIG_QCOM_VM_ALIVE_LOG_ENCRYPT": "y",
    # Disabled on Xiaomi dada: minidump_smem.c interferes with Xiaomi SMEM md_global_toc & breaks last_kmsg capture
    "CONFIG_QCOM_MINIDUMP_SMEM": "n",
    "CONFIG_QCOM_MEMORY_DUMP_V2": "n",
    "CONFIG_OF": "y",
    "CONFIG_PM": "y",
    "CONFIG_CFG80211_REQUIRE_SIGNED_REGDB": "n",
    "CONFIG_CFG80211_USE_KERNEL_REGDB_KEYS": "n",
    "CONFIG_QCOM_WATCHDOG_BARK_TIME": "11000",
    "CONFIG_QCOM_WATCHDOG_PET_TIME": "9360",
    "CONFIG_QCOM_WATCHDOG_IPI_PING": "y",
    "CONFIG_QCOM_WATCHDOG_WAKEUP_ENABLE": "y",
    "CONFIG_SCHED_WALT_NR_CPUS": "8",
    "CONFIG_QCOM_RPMH_TIMEOUT": "10000",
    "CONFIG_QRTR_NODE_ID": "1",
    "CONFIG_QRTR_WAKEUP_MS": "1000",
    "CONFIG_RPROC_SYSMON_SHUTDOWN_NOTIF_TIMEOUT": "1000",
}


def parse_bzl_dict(bzl_path: Path) -> dict[str, str]:
    tree = ast.parse(bzl_path.read_text(errors="replace"))
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for k, v in zip(node.value.keys, node.value.values):
                if isinstance(k, ast.Constant) and isinstance(v, ast.Constant):
                    out[str(k.value)] = str(v.value)
    return out


def parse_gki_autoconf(autoconf_h: Path) -> dict[str, str]:
    out = {}
    if not autoconf_h.exists():
        return out
    for line in autoconf_h.read_text(errors="replace").splitlines():
        m = re.match(r"^#define\s+(CONFIG_[A-Za-z0-9_]+)\s+(.*)$", line.strip())
        if m:
            key, val = m.group(1), m.group(2).strip()
            if key.endswith("_MODULE"):
                out[key[:-7]] = "m"
            else:
                out[key] = "y" if val == "1" else val.strip('"')
    return out


def eval_ast(node, env: dict):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return env.get(node.id, node.id)
    if isinstance(node, (ast.List, ast.Tuple)):
        out = []
        for elt in node.elts:
            v = eval_ast(elt, env)
            if isinstance(v, list):
                out.extend(v)
            elif v is not None:
                out.append(v)
        return out
    if isinstance(node, ast.Dict):
        d = {}
        for k, v in zip(node.keys, node.values):
            d[eval_ast(k, env)] = eval_ast(v, env)
        return d
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = eval_ast(node.left, env)
        right = eval_ast(node.right, env)
        if isinstance(left, list) and isinstance(right, list):
            return left + right
        if isinstance(left, str) and isinstance(right, str):
            return left + right
    return None


def parse_all_modules_bzl(dq: Path) -> list[dict]:
    mods = []
    for bzl in sorted(dq.rglob("modules.bzl")):
        try:
            tree = ast.parse(bzl.read_text(errors="replace"))
        except SyntaxError:
            continue
        env = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                env[node.targets[0].id] = eval_ast(node.value, env)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "register"):
                info = {"_bzl": str(bzl.relative_to(dq))}
                for kw in node.keywords:
                    if kw.arg:
                        info[kw.arg] = eval_ast(kw.value, env)
                if info.get("name") and info.get("out"):
                    mods.append(info)
    return mods


def config_enabled(cfg_name, cfg_map: dict[str, str]) -> bool:
    if not cfg_name or cfg_name in ("m", "y"):
        return True
    if not isinstance(cfg_name, str):
        return False
    val = cfg_map.get(cfg_name)
    return val in ("y", "m")


def write_soc_autoconf(cfg_map: dict[str, str], gki_cfg: dict[str, str], out_h: Path):
    lines = [
        "/* Auto-generated SM8750 (sun) + Xiaomi 15 (dada) 6.12.120 SoC autoconf */",
        "#ifndef __TAROSTREAM_SOC_AUTOCONF_H__",
        "#define __TAROSTREAM_SOC_AUTOCONF_H__",
    ]
    for k in sorted(cfg_map):
        if not k.startswith("CONFIG_"):
            continue
        v = cfg_map[k]
        # Skip macros already defined with the same value in GKI autoconf.h
        if k in gki_cfg and gki_cfg[k] == v:
            continue
        if v == "n":
            continue
        elif v == "y":
            lines.append(f"#ifndef {k}")
            lines.append(f"#define {k} 1")
            lines.append("#endif")
        elif v == "m":
            lines.append(f"#ifndef {k}_MODULE")
            lines.append(f"#define {k}_MODULE 1")
            lines.append("#endif")
        elif v.isdigit():
            lines.append(f"#ifndef {k}")
            lines.append(f"#define {k} {v}")
            lines.append("#endif")
        else:
            esc = v.replace('"', '\\"')
            lines.append(f"#ifndef {k}")
            lines.append(f'#define {k} "{esc}"')
            lines.append("#endif")
    lines.append("#endif")
    out_h.write_text("\n".join(lines) + "\n")


def collect_enabled_modules(dq: Path, all_mods: list[dict], cfg_map: dict[str, str]) -> list[dict]:
    selected = []
    seen_out = set()
    for m in all_mods:
        cfg = m.get("config")
        if not config_enabled(cfg, cfg_map):
            continue
        out_ko = m["out"]
        if not isinstance(out_ko, str) or not out_ko.endswith(".ko"):
            continue
        # Skip QTI battery charger (replaced by Xiaomi MCA), memory_dump_v2 (PS_HOLD reset on Xiaomi dada),
        # legacy qseecom_dlkm (replaced by smcinvoke on SM8750), and Oplus-only drivers.
        # NOTE: ufs-qcom.ko MUST be built because CONFIG_SCSI_UFS_QCOM is not set in GKI Image!
        if out_ko in ("qti_battery_charger.ko", "oplus_bsp_chg.ko", "memory_dump_v2.ko", "qseecom_dlkm.ko"):
            continue
        if out_ko in seen_out:
            continue

        c_srcs = []
        for s in (m.get("srcs") or []):
            if isinstance(s, str) and (s.endswith(".c") or s.endswith(".S")) and (dq / s).exists():
                c_srcs.append(s)

        cond = m.get("conditional_srcs") or {}
        if isinstance(cond, dict):
            for ck, branches in cond.items():
                if not isinstance(branches, dict):
                    continue
                is_on = config_enabled(ck, cfg_map)
                chosen = branches.get(is_on) or branches.get(str(is_on)) or []
                if isinstance(chosen, list):
                    for s in chosen:
                        if isinstance(s, str) and (s.endswith(".c") or s.endswith(".S")) and (dq / s).exists():
                            if s not in c_srcs:
                                c_srcs.append(s)

        if not c_srcs:
            continue

        # Determine module directory (common directory of first src)
        first_dir = str(Path(c_srcs[0]).parent)
        rel_objs = []
        valid = True
        for s in c_srcs:
            rel = os.path.relpath(s, first_dir)
            if rel.startswith(".."):
                # Keep at root if spans multiple sibling dirs
                valid = False
                break
            rel_objs.append(rel[:-2] + ".o")

        if not valid:
            # Place in root dir with full relative paths
            first_dir = "."
            rel_objs = [s[:-2] + ".o" for s in c_srcs]

        # Fix Kbuild circular dependency when a multi-object module shares its stem with one of its own .o files
        # (e.g. mpam.ko built from mpam.c + mpam_rpmsg.c -> copy mpam.c to mpam__core.c)
        mod_stem = out_ko[:-3]
        if len(rel_objs) > 1 and f"{mod_stem}.o" in rel_objs:
            idx = rel_objs.index(f"{mod_stem}.o")
            orig_src = dq / c_srcs[idx]
            core_src = orig_src.with_name(f"{mod_stem}__core{orig_src.suffix}")
            shutil.copy2(orig_src, core_src)
            c_srcs[idx] = str(core_src.relative_to(dq))
            rel_objs[idx] = f"{mod_stem}__core.o"

        seen_out.add(out_ko)
        copts = [c for c in (m.get("copts") or []) if isinstance(c, str) and c != "-Werror"]
        ldefs = [d for d in (m.get("local_defines") or []) if isinstance(d, str)]
        incs = [i for i in (m.get("includes") or []) if isinstance(i, str)]

        selected.append({
            "name": m["name"],
            "out": out_ko,
            "stem": mod_stem,
            "dir": first_dir,
            "objs": rel_objs,
            "srcs": c_srcs,
            "copts": copts,
            "local_defines": ldefs,
            "includes": incs,
        })
    return selected


GEN_MARKER = "# AUTO-GENERATED BY build_dodge_soc_612.py"

# Exact #44 M-tree paths (relative to the original external M= root).
MCA_DIR = Path("drivers/power/supply/mca")
MCA_PROXY = MCA_DIR / "mca_hardware_ic/subpmic/mca_qcom_subpmic_proxy.ko"
MCA_CONSUMERS = {
    Path("drivers/input/misc/qcom-hv-haptics.ko"): (
        "register_hboost_event_notifier", "unregister_hboost_event_notifier",
    ),
    Path("drivers/leds/flash/leds-qcom-flash.ko"): ("qti_battery_charger_get_prop",),
    Path("drivers/leds/leds-qti-flash.ko"): ("qti_battery_charger_get_prop",),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def read_symvers(path):
    exports = {}
    for line in path.read_text().splitlines():
        crc, name, module, kind, namespace = line.split("\t")
        require(re.fullmatch(r"0x[0-9a-fA-F]{8}", crc) and name and module
                and kind in ("EXPORT_SYMBOL", "EXPORT_SYMBOL_GPL") and name not in exports,
                f"invalid or ambiguous export {name!r} in {path}")
        exports[name] = (int(crc, 16), module, kind, namespace)
    require(exports, f"empty symbol map: {path}")
    return exports


class ModuleElf:
    """Read only the ARM64 ET_REL sections needed for this MODVERSIONS gate."""

    def __init__(self, path):
        self.path = path
        self.data = path.read_bytes()
        require(self.data[:7] == b"\x7fELF\x02\x01\x01", f"not ELF64 little-endian: {path}")
        etype, machine, version, _, _, off, _, ehsize, _, _, size, count, names = \
            struct.unpack_from("<HHIQQQIHHHHHH", self.data, 16)
        require((etype, machine, version, ehsize, size) == (1, 183, 1, 64, 64)
                and 0 < names < count and off + size * count <= len(self.data),
                f"invalid ARM64 module: {path}")
        self.sections = list(struct.iter_unpack("<IIQQQQIIQQ", self.data[off:off + size * count]))
        shstrtab = self.section(names, 3)
        self.names = [self.string(shstrtab, header[0]) for header in self.sections]
        self.symtab = self.index(".symtab")
        symtab = self.sections[self.symtab]
        require(symtab[9] == 24, f"invalid symbol table: {path}")
        self.strings = self.section(symtab[6], 3)
        self.symbols = list(struct.iter_unpack("<IBBHQQ", self.section(self.symtab, 2)))

    @staticmethod
    def string(data, offset):
        return data[offset:data.index(b"\0", offset)].decode("ascii")

    def index(self, name):
        matches = [i for i, key in enumerate(self.names) if key == name]
        require(len(matches) == 1, f"expected exactly one {name} section: {self.path}")
        return matches[0]

    def section(self, index, kind):
        require(0 < index < len(self.sections), f"invalid section index: {self.path}")
        _, actual, flags, _, off, size, *_ = self.sections[index]
        require(actual == kind and (kind != 1 or flags & 2) and off + size <= len(self.data),
                f"invalid section {index}: {self.path}")
        return self.data[off:off + size]

    def consumer(self):
        require(not {"__version_ext_names", "__version_ext_crcs"}.intersection(self.names),
                f"extended MODVERSIONS unsupported: {self.path}")
        index = self.index("__versions")
        require(not any(h[1] in (4, 9) and h[7] == index for h in self.sections),
                f"relocated MODVERSIONS unsupported: {self.path}")
        versions = {}
        for crc, raw in struct.iter_unpack("<Q56s", self.section(index, 1)):
            name = self.string(raw, 0)
            require(name and not any(raw[len(name):]) and crc <= 0xffffffff and name not in versions,
                    f"invalid consumer version {name!r}: {self.path}")
            versions[name] = crc
        undefined = {self.string(self.strings, name) for name, info, _, shndx, _, _ in self.symbols
                     if name and info >> 4 == 1 and shndx == 0}
        metadata = self.section(self.index(".modinfo"), 1).split(b"\0")
        depends = [x.removeprefix(b"depends=").decode("ascii") for x in metadata if x.startswith(b"depends=")]
        require(len(depends) == 1 and "module_layout" in versions, f"incomplete modpost metadata: {self.path}")
        return undefined, versions, set(filter(None, depends[0].split(",")))

    def exports(self):
        """Resolve real PREL32 export records and their paired CRC slots."""
        exports = {}
        strings = self.index("__ksymtab_strings")
        names = self.section(strings, 1)
        for suffix, kind in (("", "EXPORT_SYMBOL"), ("_gpl", "EXPORT_SYMBOL_GPL")):
            tab, crc = f"__ksymtab{suffix}", f"__kcrctab{suffix}"
            if tab not in self.names and crc not in self.names:
                continue
            tab_idx, crc_idx = self.index(tab), self.index(crc)
            length = len(self.section(tab_idx, 1))
            crcs = self.section(crc_idx, 1)
            relas = [i for i, h in enumerate(self.sections) if h[1] in (4, 9) and h[7] == tab_idx]
            require(length % 12 == 0 and len(crcs) == 4 * (length // 12) and len(relas) == 1
                    and not any(h[1] in (4, 9) and h[7] == crc_idx for h in self.sections),
                    f"invalid export layout: {self.path}")
            rela = self.sections[relas[0]]
            require(rela[6] == self.symtab and rela[9] == 24, f"invalid export relocations: {self.path}")
            refs = {}
            for off, info, addend in struct.iter_unpack("<QQq", self.section(relas[0], 4)):
                require(off % 4 == 0 and off < length and off not in refs and info & 0xffffffff == 261
                        and 0 < info >> 32 < len(self.symbols), f"invalid PREL32 export: {self.path}")
                _, _, _, section, value, _ = self.symbols[info >> 32]
                refs[off] = (section, value + addend)
            require(len(refs) == length // 4, f"missing PREL32 exports: {self.path}")
            for i, (crc_value,) in enumerate(struct.iter_unpack("<I", crcs)):
                target, value = refs[12 * i]
                name_section, name = refs[12 * i + 4]
                ns_section, namespace = refs[12 * i + 8]
                require(0 < target < len(self.sections) and self.sections[target][2] & 2
                        and 0 <= value < self.sections[target][5] and name_section == ns_section == strings
                        and min(name, namespace) >= 0, f"invalid export reference: {self.path}")
                key = self.string(names, name)
                require(key and key not in exports, f"invalid ELF export {key!r}: {self.path}")
                exports[key] = (crc_value, kind, self.string(names, namespace))
        return exports


def emit_kbuild_tree(dq: Path, mods: list[dict], extra_inc_flags: str):
    # Remove ONLY previously auto-generated Kbuild files (preserve mca/Kbuild, etc.)
    for old_kb in dq.rglob("Kbuild"):
        try:
            if GEN_MARKER in old_kb.read_text(errors="replace")[:128]:
                old_kb.unlink(missing_ok=True)
        except OSError:
            pass

    by_dir: dict[str, list[dict]] = {}
    for m in mods:
        by_dir.setdefault(m["dir"], []).append(m)

    # Also build subdir hierarchy from root "."
    subdirs_of: dict[str, set[str]] = {}
    for d in by_dir:
        if d == ".":
            continue
        cur = Path(d)
        while True:
            parent = str(cur.parent) if str(cur.parent) != "" else "."
            child = cur.name + "/"
            subdirs_of.setdefault(parent, set()).add(child)
            if parent == ".":
                break
            cur = cur.parent

    all_dirs = set(by_dir.keys()) | set(subdirs_of.keys()) | {"."}
    for d in sorted(all_dirs):
        lines = [
            GEN_MARKER,
            f"ccflags-y += -mgeneral-regs-only -Wno-error -I$(src) {extra_inc_flags}",
        ]
        # Collect unique dir-level flags/includes
        dir_incs = set()
        dir_defs = set()
        for m in by_dir.get(d, []):
            for inc in m["includes"]:
                p = dq / inc
                if p.exists():
                    dir_incs.add(f"-I{p}")
            for df in m["local_defines"]:
                dir_defs.add(f"-D{df}")
            for cp in m["copts"]:
                if cp.startswith(("-D", "-I", "-Wno-")):
                    dir_defs.add(cp)
            # Add parent dirs of sources inside this dir for relative header lookup
            for s in m["srcs"]:
                sp = (dq / s).parent
                dir_incs.add(f"-I{sp}")

        if dir_incs:
            lines.append("ccflags-y += " + " ".join(sorted(dir_incs)))
        if dir_defs:
            lines.append("ccflags-y += " + " ".join(sorted(dir_defs)))

        for sub in sorted(subdirs_of.get(d, set())):
            lines.append(f"obj-y += {sub}")

        for m in by_dir.get(d, []):
            stem = m["stem"]
            objs = m["objs"]
            lines.append(f"obj-m += {stem}.o")
            if not (len(objs) == 1 and objs[0] == f"{stem}.o"):
                lines.append(f"{stem}-y := {' '.join(objs)}")

        kb = (dq / d / "Kbuild") if d != "." else (dq / "Kbuild")
        kb.parent.mkdir(parents=True, exist_ok=True)
        kb.write_text("\n".join(lines) + "\n")


def soc_modules_cmd(args, dq, kout, ksrc):
    nostdinc = (
        f"-nostdinc -I{dq}/include -I{dq}/include/uapi "
        f"-I{dq}/arch/arm64/include -I{dq} -I{ksrc} "
        f"-include {args.out_autoconf.resolve()}"
    )
    return [
        "make", f"-j{args.jobs}", "-C", str(kout), f"M={dq}",
        "ARCH=arm64", "LLVM=1", "LLVM_IAS=1",
        f"NOSTDINC_FLAGS={nostdinc}",
        "KCFLAGS=-mgeneral-regs-only -Wno-error",
        "KBUILD_MODPOST_WARN=1", "KBUILD_EXTRA_SYMBOLS=", "modules",
    ]


def mca_outputs(dq, out_dir, log_dir):
    return (dq / MCA_DIR / "Module.symvers", log_dir / "stage4_mca.symvers",
            dq / MCA_PROXY, out_dir / MCA_PROXY.name, log_dir / "stage4_mca.log")


def snapshot_pass2(args, dq, kout, cmd, out_dir, log_dir):
    """Record the original build inputs and consumer bytes before Stage 4b runs."""
    require(not any(p.exists() for p in mca_outputs(dq, out_dir, log_dir)),
            "MCA outputs already exist before Stage 4b; start with a fresh M-tree")
    order = dq / "modules.order"

    def obj_path(line):
        path = dq / line  # Kbuild emits absolute paths for this M= invocation.
        require(path.is_relative_to(dq) and path == path.resolve() and path.suffix == ".o",
                f"unexpected Stage 4a object path: {line}")
        return path

    objects = [obj_path(line) for line in order.read_text().splitlines()]
    require(len(set(objects)) == len(objects), "duplicate objects in Stage 4a modules.order")
    require(all(dq / ko.with_suffix(".o") in objects for ko in MCA_CONSUMERS),
            "required Stage 4a consumer missing from modules.order")
    with_kbuild = {path for o in objects for path in o.parents if path.is_relative_to(dq)}
    kbuilds = {path / "Kbuild" for path in with_kbuild}
    for kb in kbuilds:
        require(kb.read_text().startswith(GEN_MARKER), f"not a retained Stage 4a Kbuild: {kb}")

    inputs = {order, dq / ".module-common.o", args.out_autoconf.resolve(), kout / ".config",
              kout / "Module.symvers", kout / "include/config/auto.conf", kout / "include/generated/autoconf.h",
              kout / "scripts/mod/modpost", kout / "scripts/module.lds"} | kbuilds | set(objects)
    for obj in objects:
        mod = obj.with_suffix(".mod")
        parts = mod.read_text().splitlines()
        require(parts, f"missing component objects in {mod}")
        inputs.add(mod)
        for part in map(obj_path, parts):
            inputs.add(part)
            # MODPOST reads #SYMVER records from the retained component command files.
            inputs.add(part.with_name(f".{part.name}.cmd"))
        # Reject an unplanned metadata change that would require restaging more
        # than the three named consumers. modpost leaves unchanged .mod.c alone.
        if obj.with_suffix(".ko").relative_to(dq) not in MCA_CONSUMERS:
            inputs.add(obj.with_suffix(".mod.c"))

    return {
        "command": cmd,
        "build_paths": [str(p.resolve()) for p in (out_dir, args.out_symvers, log_dir)],
        "toolchain": toolchain(),
        "inputs": {str(p): [p.stat().st_mtime_ns, digest(p)] for p in sorted(inputs)},
        "symvers": digest(dq / "Module.symvers"),
        "consumers": {str(ko): digest(dq / ko) for ko in MCA_CONSUMERS},
    }


def toolchain():
    tools = {}
    for name in ("make", "clang", "ld.lld"):
        found = shutil.which(name)
        require(found, f"Stage 4a tool not found: {name}")
        path = Path(found).resolve()
        st = path.stat()
        tools[name] = [str(path), st.st_size, st.st_mtime_ns]
    return tools


def check_pass2_inputs(state):
    require(state["toolchain"] == toolchain(), "Stage 4a toolchain changed before/during relink")
    for name, (mtime, sha) in state["inputs"].items():
        path = Path(name)
        require(path.stat().st_mtime_ns == mtime and digest(path) == sha,
                f"Stage 4a build input changed before/during relink: {path}")


def require_build_log(text, modpost, modules, *, exact=False):
    lines = [line.strip() for line in text.splitlines()]
    require(f"MODPOST {modpost}" in lines, f"no fresh MODPOST for {modpost}")
    linked = [m.group(1) for line in lines if (m := re.fullmatch(r"LD \[M\]\s+(.+\.ko)", line))]
    expected = list(map(str, modules))
    require(set(expected) <= set(linked), f"no fresh final link for {sorted(set(expected) - set(linked))}")
    if exact:
        require(sorted(linked) == sorted(expected), f"unexpected Stage 4a final link set: {linked}")


def relink_after_mca(args, dq, kout, cmd, out_dir, log_dir):
    state_file = dq / ".stage4a_pass2.json"
    state = json.loads(state_file.read_text())
    require(state["command"] == cmd and state["build_paths"] ==
            [str(p.resolve()) for p in (out_dir, args.out_symvers, log_dir)],
            "relink arguments differ from Stage 4a Pass 2")
    check_pass2_inputs(state)

    old_map = dq / "Module.symvers"
    require(digest(old_map) == digest(args.out_symvers) == state["symvers"],
            "retained/staged Stage 4a symbol map differs from Pass 2")
    old_api = read_symvers(old_map)
    mca_map, mca_saved, provider, provider_staged, mca_log = mca_outputs(dq, out_dir, log_dir)
    require(all(p.stat().st_mtime_ns >= state_file.stat().st_mtime_ns
                for p in (mca_map, mca_saved, provider, provider_staged, mca_log)),
            "MCA outputs are older than the retained Stage 4a Pass 2 state")
    require_build_log(mca_log.read_text(), mca_map, [provider])
    mca_inputs = {p: digest(p) for p in (mca_map, mca_saved, provider, provider_staged)}
    require(mca_inputs[mca_map] == mca_inputs[mca_saved] and mca_inputs[provider] == mca_inputs[provider_staged],
            "staged MCA map/provider differs from the just-built M-tree outputs")
    mca_api = read_symvers(mca_saved)
    gki_api = read_symvers(kout / "Module.symvers")
    overlaps = mca_api.keys() & (old_api.keys() | gki_api.keys())
    require(not overlaps, f"MCA exports collide with original Stage 4a inputs: {sorted(overlaps)}")
    proxy_exports = ModuleElf(provider).exports()
    needed = {symbol for symbols in MCA_CONSUMERS.values() for symbol in symbols}
    expected = {}
    for name in needed:
        require(name in mca_api, f"missing MCA provider for {name}")
        crc, owner, kind, namespace = mca_api[name]
        require(owner == str(provider.with_suffix("")) and proxy_exports.get(name) == (crc, kind, namespace),
                f"MCA proxy ELF does not prove the symbol map row for {name}")
        expected[name] = crc

    old_consumers = {}
    for ko, names in MCA_CONSUMERS.items():
        require(digest(dq / ko) == digest(out_dir / ko.name) == state["consumers"][str(ko)],
                f"{ko.name} is not the retained/staged Stage 4a output")
        undefined, versions, depends = ModuleElf(dq / ko).consumer()
        require((undefined & mca_api.keys()) == set(names) and not (versions.keys() & set(names)),
                f"{ko.name} does not have the expected unversioned MCA imports")
        old_consumers[ko] = (undefined, versions, depends)

    # Removing the rule outputs forces the 6.12 modpost and final-link recipes
    # without removing modules.order, any original .o, or any config/Kbuild.
    old_map.unlink()
    for ko in MCA_CONSUMERS:
        for suffix in (".ko", ".mod.c", ".mod.o"):
            (dq / ko.with_suffix(suffix)).unlink()
    relink_cmd = [*cmd[:-2], f"KBUILD_EXTRA_SYMBOLS={mca_saved}", cmd[-1]]
    res = subprocess.run(relink_cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
    build_log = res.stdout + "\n" + res.stderr
    relink_log = log_dir / "stage4a_soc_relink_after_mca.log"
    relink_log.write_text(build_log)
    require(res.returncode == 0, f"Stage 4a relink failed (rc={res.returncode}); see {relink_log}")
    require_build_log(build_log, old_map, [dq / ko for ko in MCA_CONSUMERS], exact=True)
    for line in build_log.splitlines():
        require(not ("modpost:" in line and any(f'"{name}"' in line for name in needed)),
                f"unresolved or invalid MCA import during relink: {line}")
    check_pass2_inputs(state)
    require(all(digest(p) == sha for p, sha in mca_inputs.items()), "MCA map/provider changed during relink")
    new_api = read_symvers(old_map)
    if new_api != old_api:
        changed = sorted(name for name in old_api.keys() | new_api.keys() if old_api.get(name) != new_api.get(name))
        raise ValueError(f"Stage 4a exported API changed; Stage 4b would need rebuilding: {changed[:20]}")

    for ko, names in MCA_CONSUMERS.items():
        undefined, versions, depends = ModuleElf(dq / ko).consumer()
        old_undefined, old_versions, old_depends = old_consumers[ko]
        require(undefined == old_undefined and versions == (old_versions | {name: expected[name] for name in names})
                and depends == (old_depends | {MCA_PROXY.stem}),
                f"{ko.name} did not gain exactly the expected MCA versions and dependency")

    # Do not recursively copy the M-tree: that would overwrite Stage 4b KOs.
    for ko in MCA_CONSUMERS:
        shutil.copy2(dq / ko, out_dir / ko.name)
    shutil.copy2(old_map, args.out_symvers)
    print("[soc] Stage 4a relink after MCA: verified 4 new version records in 3 restaged KOs; exports unchanged", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dodge-qcom", required=True, type=Path)
    ap.add_argument("--kbuild-out", required=True, type=Path)
    ap.add_argument("--ksrc", type=Path, default=None)
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--out-autoconf", required=True, type=Path)
    ap.add_argument("--out-symvers", required=True, type=Path)
    ap.add_argument("--log-dir", required=True, type=Path)
    ap.add_argument("--jobs", default=str(os.cpu_count() or 4))
    ap.add_argument("--relink-after-mca", action="store_true", help="relink the retained Stage 4a M-tree after Stage 4b MCA")
    args = ap.parse_args()

    dq = args.dodge_qcom.resolve()
    kout = args.kbuild_out.resolve()
    ksrc = args.ksrc.resolve() if args.ksrc else kout.parent.resolve()
    out_dir = args.out_dir.resolve()
    log_dir = args.log_dir.resolve()
    cmd_pass2 = soc_modules_cmd(args, dq, kout, ksrc)
    if args.relink_after_mca:
        relink_after_mca(args, dq, kout, cmd_pass2, out_dir, log_dir)
        return

    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    # 1. Load sun_perf + sun_perf_oplus + dada overrides + GKI autoconf
    gki_cfg = parse_gki_autoconf(kout / "include/generated/autoconf.h")
    soc_cfg = dict(gki_cfg)
    for rel in ("configs/sun_perf.bzl", "configs/sun_perf_oplus.bzl"):
        p = dq / rel
        if p.exists():
            soc_cfg.update(parse_bzl_dict(p))
    soc_cfg.update(DADA_OVERRIDES)

    write_soc_autoconf(soc_cfg, gki_cfg, args.out_autoconf)
    print(f"[soc] Wrote {args.out_autoconf} (merged {len(soc_cfg)} configs)", flush=True)

    # 1b. Stage in-tree GKI net/wireless & net/mac80211 sources into dodge-qcom so cfg80211.ko & mac80211.ko build cleanly
    for net_sub in ("net/wireless", "net/mac80211"):
        src_net = ksrc / net_sub
        dst_net = dq / net_sub
        if src_net.exists() and dst_net.exists():
            copied_net = 0
            for f in src_net.iterdir():
                if f.is_file() and f.suffix in (".c", ".h") and not (dst_net / f.name).exists():
                    shutil.copy2(f, dst_net / f.name)
                    copied_net += 1
            print(f"[soc] Staged {copied_net} files from {net_sub} into dodge-qcom/{net_sub}", flush=True)

    # 2. Parse all modules.bzl
    all_mods = parse_all_modules_bzl(dq)
    enabled = collect_enabled_modules(dq, all_mods, soc_cfg)
    print(f"[soc] Parsed {len(all_mods)} total modules.bzl entries -> {len(enabled)} enabled for SM8750 sun+dada", flush=True)

    # Add root + arch + internal include paths needed by QCOM SoC drivers (WALT, clk, gunyah, ufs, dwc3, thermal, etc.)
    common_incs = f"-I{dq} -I{dq}/arch/arm64/include -I{ksrc} " + " ".join(
        f"-I{dq / p}" for p in (
            "include",
            "include/uapi",
            "drivers/soc/qcom",
            "drivers/clk/qcom",
            "drivers/pinctrl/qcom",
            "drivers/interconnect/qcom",
            "drivers/thermal/qcom",
            "drivers/iommu",
            "drivers/iommu/arm/arm-smmu-v3",
            "drivers/usb/dwc3",
            "drivers/ufs/core",
            "drivers/ufs/host",
            "drivers/base/regmap",
            "drivers/dma-buf/heaps",
            "drivers/remoteproc",
            "drivers/virt/gunyah",
            "kernel/sched/walt",
        ) if (dq / p).exists()
    )

    # Pass 1: Compile all enabled modules in parallel with -k
    emit_kbuild_tree(dq, enabled, common_incs)
    cmd_pass1 = [cmd_pass2[0], "-k", *cmd_pass2[1:]]
    print(f"[soc] Pass 1: compiling {len(enabled)} SM8750 SoC modules in parallel...", flush=True)
    res1 = subprocess.run(cmd_pass1, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    (log_dir / "stage4a_soc_pass1.log").write_text(res1.stdout + "\n" + res1.stderr)

    # Check which modules built all of their .o objects
    passed_mods = []
    failed_mods = []
    for m in enabled:
        base = dq if m["dir"] == "." else (dq / m["dir"])
        missing_o = [o for o in m["objs"] if not (base / o).exists()]
        if not missing_o:
            passed_mods.append(m)
        else:
            failed_mods.append({"out": m["out"], "name": m["name"], "missing_objs": missing_o[:5]})

    print(f"[soc] Pass 1 result: {len(passed_mods)}/{len(enabled)} modules compiled all .o cleanly ({len(failed_mods)} failed)", flush=True)

    # Pass 2: Re-emit Kbuild with ONLY passing modules and run clean link + MODPOST + Module.symvers
    require(passed_mods, "no Stage 4a modules reached Pass 2")
    emit_kbuild_tree(dq, passed_mods, common_incs)
    print(f"[soc] Pass 2: linking & MODPOSTing {len(passed_mods)} SM8750 SoC modules...", flush=True)
    res2 = subprocess.run(cmd_pass2, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
    pass2_log = log_dir / "stage4a_soc_pass2.log"
    pass2_log.write_text(res2.stdout + "\n" + res2.stderr)
    require(res2.returncode == 0, f"Stage 4a Pass 2 failed (rc={res2.returncode}); see {pass2_log}")
    pass2_state = snapshot_pass2(args, dq, kout, cmd_pass2, out_dir, log_dir)

    built_kos = []
    for ko in sorted(dq.rglob("*.ko")):
        shutil.copy2(ko, out_dir / ko.name)
        built_kos.append({"ko": ko.name, "size": ko.stat().st_size})

    msym = dq / "Module.symvers"
    sym_lines = 0
    if msym.exists() and msym.stat().st_size > 0:
        shutil.copy2(msym, args.out_symvers)
        sym_lines = len(msym.read_text(errors="replace").splitlines())

    manifest = {
        "total_bzl_entries": len(all_mods),
        "enabled_for_sun_dada": len(enabled),
        "pass1_compiled": len(passed_mods),
        "built_ko_count": len(built_kos),
        "symvers_exported": sym_lines,
        "built": built_kos,
        "failed": failed_mods,
    }
    (out_dir / "stage4a_soc_manifest.json").write_text(json.dumps(manifest, indent=2))
    (dq / ".stage4a_pass2.json").write_text(json.dumps(pass2_state, indent=2))
    print(f"[soc] DONE: built_ko={len(built_kos)}, symvers_exported={sym_lines}, failed={len(failed_mods)}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, struct.error, subprocess.TimeoutExpired) as err:
        sys.exit(f"[soc] ERROR: {err}")
