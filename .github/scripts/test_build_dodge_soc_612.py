#!/usr/bin/env python3
"""Offline Stage 4a relink tests. Use TMPDIR under Project1/tmp.

Set SOC_CI44_ARCHIVE to also check the unmodified #44 artifacts.
No test invokes Kbuild or rewrites the archived KOs.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import build_dodge_soc_612 as soc
from verify_612_late_modversions import check_edge


def elf(path, imports=(), versions=None, depends=(), exports=None):
    """Emit a small synthetic ARM64 ET_REL fixture, not a loadable module."""
    sections = [("", 0, 0, b"", 0, 0, 0)]
    shstr = bytearray(b"\0")
    strtab = bytearray(b"\0")
    symtab = bytearray(24)

    def string(table, name):
        offset = len(table)
        table.extend(name.encode() + b"\0")
        return offset

    def section(name, kind, flags, data, link=0, info=0, entsize=0):
        name = string(shstr, name)
        sections.append((name, kind, flags, data, link, info, entsize))
        return len(sections) - 1

    def symbol(name, bind, shndx, value=0):
        index = len(symtab) // 24
        symtab.extend(struct.pack("<IBBHQQ", string(strtab, name), bind << 4, 0, shndx, value, 0))
        return index

    shstrings = section(".shstrtab", 3, 0, shstr)
    symstrings = section(".strtab", 3, 0, strtab)
    symbol_table = section(".symtab", 2, 0, symtab, symstrings, entsize=24)
    for name in imports:
        symbol(name, 1, 0)
    if versions is not None:
        section("__versions", 1, 2, b"".join(struct.pack("<Q56s", crc, name.encode()) for name, crc in versions.items()))
        section(".modinfo", 1, 2, f"depends={','.join(depends)}\0".encode())
    if exports is not None:
        text = section(".text", 1, 6, b"\0" * 4)
        tab = section("__ksymtab", 1, 2, b"\0" * (12 * len(exports)))
        section("__kcrctab", 1, 2, b"".join(struct.pack("<I", crc) for crc in exports.values()))
        names = bytearray(b"\0")
        names_index = section("__ksymtab_strings", 1, 2, names)
        names_symbol = symbol("__ksymtab_strings", 0, names_index)
        relocations = bytearray()
        for i, name in enumerate(exports):
            for j, (ref, addend) in enumerate(((symbol(name, 1, text), 0),
                                               (names_symbol, string(names, name)), (names_symbol, 0))):
                relocations.extend(struct.pack("<QQq", 12 * i + 4 * j, ref << 32 | 261, addend))
        section(".rela__ksymtab", 4, 0, relocations, symbol_table, tab, 24)

    body = bytearray(64)
    headers = bytearray(64)
    for name, kind, flags, data, link, info, entsize in sections[1:]:
        headers.extend(struct.pack("<IIQQQQIIQQ", name, kind, flags, 0, len(body), len(data), link, info, 1, entsize))
        body.extend(data)
    body[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHIQQQIHHHHHH", body, 16, 1, 183, 1, 0, 0, len(body), 0, 64, 0, 0, 64, len(sections), shstrings)
    path.write_bytes(body + headers)


def row(name, module, value):
    return f"0x{value:08x}\t{name}\t{module}\tEXPORT_SYMBOL\t\n"


class RelinkTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"], prefix="stage4a-relink-")
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.dq = root / "dodge-qcom"
        self.kout = root / "out_gki"
        self.dist = root / "dist"
        self.logs = root / "logs"
        self.dist.mkdir()
        self.logs.mkdir()
        self.args = SimpleNamespace(out_autoconf=root / "soc_autoconf.h", jobs="4",
                                    out_symvers=self.logs / "stage4a_soc_all.symvers")
        self.cmd = soc.soc_modules_cmd(self.args, self.dq, self.kout, root)
        self.old_map = self.dq / "Module.symvers"
        self.mca_map, self.mca_saved, self.provider, self.provider_staged, self.mca_log = \
            soc.mca_outputs(self.dq, self.dist, self.logs)
        self.old_versions = {"module_layout": 17, "initial_import": 42}
        self.required = {name: i for i, name in enumerate(sorted({s for v in soc.MCA_CONSUMERS.values() for s in v}), 200)}

        toolchain = patch.object(soc, "toolchain", return_value={"clang": ["/fixture/clang", 345, 999]})
        toolchain.start()
        self.addCleanup(toolchain.stop)
        self.write(self.args.out_autoconf, "#define CONFIG_XM_POWER_SUPPLY_MODULE 1\n")
        for rel in (".config", "scripts/mod/modpost", "scripts/module.lds",
                    "include/config/auto.conf", "include/generated/autoconf.h"):
            self.write(self.kout / rel, "fixture\n")
        self.write(self.kout / "Module.symvers", row("initial_import", "vmlinux", 42))
        self.write(self.dq / ".module-common.o", "original shared object")
        objects = []
        for ko, names in soc.MCA_CONSUMERS.items():
            obj = (self.dq / ko).with_suffix(".o")
            objects.append(obj)
            for directory in obj.parents:
                if directory.is_relative_to(self.dq):
                    self.write(directory / "Kbuild", soc.GEN_MARKER + "\n")
            self.write(obj, "original compiled object")
            self.write(obj.with_name(f".{obj.name}.cmd"), "#SYMVER fixture")
            self.write(obj.with_suffix(".mod"), f"{obj}\n")
            for suffix in (".mod.c", ".mod.o"):
                self.write(obj.with_suffix(suffix), "original generated output")
            elf(self.dq / ko, ("initial_import", *names), self.old_versions, ("initial_dep",))
            shutil.copy2(self.dq / ko, self.dist / ko.name)
        self.other_obj = self.dq / "stage4b_other.o"
        self.write(self.other_obj, "original unrelated object")
        self.write(self.other_obj.with_name(f".{self.other_obj.name}.cmd"), "#SYMVER fixture")
        self.write(self.other_obj.with_suffix(".mod"), f"{self.other_obj}\n")
        self.write(self.other_obj.with_suffix(".mod.c"), "unchanged modpost metadata")
        objects.append(self.other_obj)
        self.write(self.dq / "modules.order", "".join(f"{obj}\n" for obj in objects))
        self.api = row("stage4a_export", objects[0].with_suffix(""), 117)
        self.write(self.old_map, self.api)
        self.write(self.args.out_symvers, self.api)
        self.state = self.dq / ".stage4a_pass2.json"
        self.state.write_text(json.dumps(soc.snapshot_pass2(self.args, self.dq, self.kout, self.cmd, self.dist, self.logs)))
        self.provider.parent.mkdir(parents=True)
        elf(self.provider, exports=self.required)
        shutil.copy2(self.provider, self.provider_staged)
        self.mca_api = "".join(row(name, self.provider.with_suffix(""), value) for name, value in self.required.items())
        self.mca_map.write_text(self.mca_api)
        self.mca_saved.write_text(self.mca_api)
        self.mca_log.write_text(f"  MODPOST {self.mca_map}\n  LD [M]  {self.provider}\n")

        self.unrelated = self.dist / "stage4b_other.ko"
        self.unrelated.write_bytes(b"actual Stage 4b choice")
        (self.dq / self.unrelated.name).write_bytes(b"wrong alternate M-tree copy")
        self.staged = {p: p.read_bytes() for p in [*self.dist.iterdir(), self.args.out_symvers]}

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_relink(self):
        soc.relink_after_mca(self.args, self.dq, self.kout, self.cmd, self.dist, self.logs)

    def fake_make(self, cmd, *, api=None, corrupt=None, fail=False, missing_log=False, warn=False,
                  rebuild=False, change_other=False, extra_link=False, **kwargs):
        self.assertEqual(cmd, [*self.cmd[:-2], f"KBUILD_EXTRA_SYMBOLS={self.mca_saved}", "modules"])
        self.assertFalse(self.old_map.exists())
        messages = [f"  MODPOST {self.old_map}"]
        self.old_map.write_text(self.api if api is None else api)
        for ko, names in soc.MCA_CONSUMERS.items():
            for suffix in (".ko", ".mod.c", ".mod.o"):
                self.assertFalse((self.dq / ko.with_suffix(suffix)).exists())
            self.assertEqual((self.dq / ko.with_suffix(".o")).read_text(), "original compiled object")
            versions = self.old_versions | {name: self.required[name] for name in names}
            if corrupt == (ko, "missing"):
                versions.pop(names[0])
            elif corrupt == (ko, "wrong"):
                versions[names[0]] += 1
            depends = ("initial_dep", soc.MCA_PROXY.stem) if corrupt != (ko, "depends") else ("initial_dep",)
            elf(self.dq / ko, ("initial_import", *names), versions, depends)
            messages.append(f"  LD [M]  {self.dq / ko}")
        if rebuild:
            (self.dq / next(iter(soc.MCA_CONSUMERS)).with_suffix(".o")).write_text("different object")
        if change_other:
            self.other_obj.with_suffix(".mod.c").write_text("new version record outside the three consumers")
        if warn:
            messages.append(f'WARNING: modpost: "{next(iter(self.required))}" [unknown.ko] undefined!')
        if extra_link:
            messages.append(f"  LD [M]  {self.other_obj.with_suffix('.ko')}")
        return subprocess.CompletedProcess(cmd, 2 if fail else 0, "\n".join(messages[1:] if missing_log else messages), "")

    def expect_rejected(self, message):
        with self.assertRaisesRegex(ValueError, message):
            self.run_relink()
        for path, original in self.staged.items():
            self.assertEqual(path.read_bytes(), original, path)

    def test_success_restages_only_the_three_consumers_and_map(self):
        with patch.object(soc.subprocess, "run", side_effect=self.fake_make) as run:
            self.run_relink()
            run.assert_called_once()
        for ko, names in soc.MCA_CONSUMERS.items():
            versions = soc.ModuleElf(self.dist / ko.name).consumer()[1]
            self.assertEqual(versions, self.old_versions | {name: self.required[name] for name in names})
        self.assertEqual(self.args.out_symvers.read_text(), self.api)
        self.assertEqual(self.unrelated.read_bytes(), self.staged[self.unrelated])
        self.assertEqual(self.provider_staged.read_bytes(), self.staged[self.provider_staged])

    def test_reject_export_drift(self):
        with patch.object(soc.subprocess, "run", side_effect=lambda cmd, **kw: self.fake_make(cmd, api=self.api.replace("00000075", "00000076"), **kw)):
            self.expect_rejected("exported API changed")

    def test_reject_missing_wrong_or_incomplete_version_metadata(self):
        for failure in ("missing", "wrong", "depends"):
            with self.subTest(failure=failure):
                if failure != "missing":
                    self.setUp()
                ko = next(iter(soc.MCA_CONSUMERS))
                with patch.object(soc.subprocess, "run", side_effect=lambda cmd, **kw: self.fake_make(cmd, corrupt=(ko, failure), **kw)):
                    self.expect_rejected("expected MCA versions and dependency")

    def test_reject_unsafe_build_results(self):
        cases = {"fail": "relink failed", "missing_log": "no fresh MODPOST", "warn": "unresolved or invalid MCA",
                 "rebuild": "Stage 4a build input changed", "change_other": "stage4b_other.mod.c",
                 "extra_link": "unexpected Stage 4a final link set"}
        for i, (failure, message) in enumerate(cases.items()):
            with self.subTest(failure=failure):
                if i:
                    self.setUp()
                with patch.object(soc.subprocess, "run", side_effect=lambda cmd, **kw: self.fake_make(cmd, **{failure: True}, **kw)):
                    self.expect_rejected(message)

    def test_reject_foreign_provider_map(self):
        self.mca_saved.write_text(self.mca_api + self.api)
        with patch.object(soc.subprocess, "run") as run:
            self.expect_rejected("staged MCA map/provider differs")
            run.assert_not_called()

    def test_reject_nonmatching_elf_provider(self):
        name = next(iter(self.required))
        self.mca_map.write_text(self.mca_api.replace(f"0x{self.required[name]:08x}", "0x11111111"))
        shutil.copy2(self.mca_map, self.mca_saved)
        with patch.object(soc.subprocess, "run") as run:
            self.expect_rejected("MCA proxy ELF does not prove")
            run.assert_not_called()

    def test_reject_duplicate_provider_row(self):
        self.mca_saved.write_text(self.mca_api + self.mca_api.splitlines(keepends=True)[0])
        shutil.copy2(self.mca_saved, self.mca_map)
        with patch.object(soc.subprocess, "run") as run:
            self.expect_rejected("ambiguous export")
            run.assert_not_called()

    def test_reject_changed_config(self):
        self.args.out_autoconf.write_text("#define CONFIG_QTI_BATTERY_CHARGER_MODULE 1\n")
        with patch.object(soc.subprocess, "run") as run:
            self.expect_rejected("Stage 4a build input changed")
            run.assert_not_called()

    def test_reject_changed_component_symver_input(self):
        cmd = self.other_obj.with_name(f".{self.other_obj.name}.cmd")
        cmd.write_text("#SYMVER changed")
        with patch.object(soc.subprocess, "run") as run:
            self.expect_rejected("stage4b_other.o.cmd")
            run.assert_not_called()

    def test_reject_staging_from_fallback_haptics(self):
        path = self.dist / "qcom-hv-haptics.ko"
        path.write_bytes(b"fallback haptics bytes")
        self.staged[path] = path.read_bytes()
        with patch.object(soc.subprocess, "run") as run:
            self.expect_rejected("not the retained/staged Stage 4a output")
            run.assert_not_called()

    def test_relink_cli_fails_closed_without_pass2_provenance(self):
        self.state.unlink()
        argv = ["build_dodge_soc_612.py", "--relink-after-mca", "--dodge-qcom", str(self.dq),
                "--kbuild-out", str(self.kout), "--out-dir", str(self.dist), "--log-dir", str(self.logs),
                "--out-symvers", str(self.args.out_symvers), "--out-autoconf", str(self.args.out_autoconf)]
        with patch.object(sys, "argv", argv), patch.object(soc.subprocess, "run") as run:
            with self.assertRaises(FileNotFoundError):
                soc.main()
            run.assert_not_called()


class LateVersionsTest(unittest.TestCase):
    def test_requires_proved_provider_consumer_and_dependency(self):
        with tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"]) as work:
            root = Path(work)
            provider, consumer, symvers = (root / name for name in ("cnss_utils.ko", "btpower.ko", "Module.symvers"))
            symbol = "cnss_utils_fmd_status"
            elf(provider, exports={symbol: 123})
            symvers.write_text(row(symbol, "wlan/cnss_utils", 123))
            for versions, dependencies, error in (
                ({symbol: 123}, ("cnss_utils",), None),
                ({}, ("cnss_utils",), "consumer CRC"),
                ({symbol: 124}, ("cnss_utils",), "consumer CRC"),
                ({symbol: 123}, (), "modinfo dependency"),
            ):
                with self.subTest(versions=versions, dependencies=dependencies):
                    elf(consumer, (symbol,), versions | {"module_layout": 1}, dependencies)
                    if error is None:
                        check_edge(provider, consumer, symvers, (symbol,))
                    else:
                        with self.assertRaisesRegex(ValueError, error):
                            check_edge(provider, consumer, symvers, (symbol,))
            symvers.write_text(row(symbol, "wlan/cnss_utils", 124))
            with self.assertRaisesRegex(ValueError, "staged ELF"):
                check_edge(provider, consumer, symvers, (symbol,))


@unittest.skipUnless(os.environ.get("SOC_CI44_ARCHIVE"), "no offline #44 archive requested")
class Archived44Test(unittest.TestCase):
    def test_archive_fails_late_stage5_gate(self):
        archive = Path(os.environ["SOC_CI44_ARCHIVE"])
        oot, dcm = archive / "oot_modules", archive / "dcm_modules"
        with self.assertRaisesRegex(ValueError, "consumer CRC for cnss_utils_fmd_status"):
            check_edge(oot / "cnss_utils.ko", oot / "btpower.ko",
                       archive / "logs/stage5_oot_qcom_wlan_platform.symvers", ("cnss_utils_fmd_status",))
        with self.assertRaisesRegex(ValueError, "consumer CRC for millet_binder_switch"):
            check_edge(dcm / "millet_core.ko", dcm / "binder_gki.ko",
                       dcm / "logs/millet_core.symvers", ("millet_binder_switch", "millet_debug"))

    def test_archive_proves_exact_4_edges_and_mca_elf(self):
        archive = Path(os.environ["SOC_CI44_ARCHIVE"])
        gki = soc.read_symvers(archive / "boot/gki.Module.symvers")
        orig = soc.read_symvers(archive / "logs/stage4a_soc_all.symvers")
        mca = soc.read_symvers(archive / "logs/stage4_mca.symvers")
        self.assertFalse(mca.keys() & (gki.keys() | orig.keys()))
        provider = soc.ModuleElf(archive / "soc_modules" / soc.MCA_PROXY.name).exports()
        count = 0
        for ko, names in soc.MCA_CONSUMERS.items():
            undefined, versions, _ = soc.ModuleElf(archive / "soc_modules" / ko.name).consumer()
            self.assertEqual(undefined & mca.keys(), set(names))
            self.assertFalse(versions.keys() & set(names))
            for name in names:
                crc, owner, kind, namespace = mca[name]
                self.assertTrue(owner.endswith(f"/{soc.MCA_PROXY.with_suffix('')}"))
                self.assertEqual(provider[name], (crc, kind, namespace))
                count += 1
        self.assertEqual(count, 4)
        dist = archive / "soc_modules"
        stage4a = json.loads((dist / "stage4a_soc_manifest.json").read_text())
        stage4b = json.loads((dist / "soc_build_manifest.json").read_text())
        only_4a = {row["ko"] for row in stage4a["built"]} - {row["ko"] for row in stage4b["built"]}
        actual = {}
        for name in only_4a:
            imports = soc.ModuleElf(dist / name).consumer()[0] & mca.keys()
            if imports:
                actual[name] = imports
        self.assertEqual(actual, {ko.name: set(names) for ko, names in soc.MCA_CONSUMERS.items()})


if __name__ == "__main__":
    unittest.main()
