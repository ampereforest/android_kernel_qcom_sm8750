#!/usr/bin/env python3
"""
Apply Xiaomi 15 (dada) 6.12.120 overlays onto Dodge-CLO SM8750 trees:
  1. Convert dodge-sm8750-qcom/configs/{sun_perf.bzl,sun_perf_oplus.bzl} +
     Xiaomi dada hardware Kconfigs into a Kconfig fragment.
  2. Overlay .github/oot/dada_drivers/ into dodge-sm8750-qcom/ and wire
     Kconfig/Makefile entries (mca/*, mitee/*, mi_thermal_interface, mi_fp,
     hwid, hl7603, xiaomi-ir-spi, gpio-mi-t1, xiaomi_wifi_gpio).
  3. Merge Xiaomi LRA calibration sysfs attributes (lra_calibration,
     lra_calibration_check, mi_f0_ctrl, mi_vmax_ctrl, mi_f0_check) onto
     Dodge-CLO's 6.12 RichTap qcom-hv-haptics.c without breaking RichTap.
  4. Prepare Xiaomi OOT module overlays (mi_disp, touch-driver, cs35l43,
     st nfc/eSE, nxp nfc) with 6.12 API fixes (no_llseek->noop_llseek,
     strlcpy->strscpy, platform/i2c/spi .remove->void).
  5. Prepare Xiaomi dada devicetree overlay onto dodge-sm8750-qcom-devicetree.
"""
import argparse
import ast
import re
import shutil
from pathlib import Path


def parse_bzl_dict(bzl_path: Path) -> dict:
    txt = bzl_path.read_text(errors="replace")
    tree = ast.parse(txt)
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for k, v in zip(node.value.keys, node.value.values):
                if isinstance(k, ast.Constant) and isinstance(v, ast.Constant):
                    out[str(k.value)] = str(v.value)
    return out


def generate_soc_config_fragment(dodge_qcom: Path, out_frag: Path):
    cfg = {}
    for name in ("configs/sun_perf.bzl", "configs/sun_perf_oplus.bzl"):
        p = dodge_qcom / name
        if p.exists():
            cfg.update(parse_bzl_dict(p))

    # Xiaomi 15 (dada) SM8750 hardware Kconfig overrides (from ilertnost lineage-24.0-oss)
    dada_overrides = {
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
        "CONFIG_QCOM_WATCHDOG_BARK_TIME": "4500",
        "CONFIG_QCOM_WATCHDOG_PET_TIME": "2000",
        "CONFIG_QCOM_WATCHDOG_IPI_PING": "y",
        "CONFIG_QCOM_WATCHDOG_WAKEUP_ENABLE": "y",
        # Keep RichTap + WALT + thermal + GPU devfreq active
        "CONFIG_INPUT_QCOM_HV_HAPTICS": "m",
        "CONFIG_SCHED_WALT": "m",
    }
    cfg.update(dada_overrides)

    lines = ["# Auto-generated SM8750 (sun) + Xiaomi 15 (dada) 6.12.120 SoC config fragment"]
    for k, v in sorted(cfg.items()):
        if not k.startswith("CONFIG_"):
            continue
        if v == "n":
            lines.append(f"# {k} is not set")
        elif v in ("y", "m") or v.isdigit():
            lines.append(f"{k}={v}")
        else:
            lines.append(f'{k}="{v}"')
    out_frag.write_text("\n".join(lines) + "\n")
    print(f"[overlay] Generated {out_frag} ({len(cfg)} entries)")


def overlay_dada_drivers(dada_drivers: Path, dodge_qcom: Path):
    # Copy all files from dada_drivers into dodge_qcom
    copied = 0
    for src in dada_drivers.rglob("*"):
        if src.is_dir():
            continue
        rel = src.relative_to(dada_drivers)
        dst = dodge_qcom / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
    print(f"[overlay] Copied {copied} dada driver files into {dodge_qcom}")

    def append_once(path: Path, marker: str, snippet: str, before_endmenu: bool = False):
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(snippet + "\n")
            return
        t = path.read_text()
        if marker in t:
            return
        if before_endmenu and "endmenu" in t:
            idx = t.rfind("endmenu")
            t = t[:idx] + "\n" + snippet + "\n\n" + t[idx:]
        else:
            t = t.rstrip() + "\n\n" + snippet + "\n"
        path.write_text(t)

    # 1. drivers/misc/{Kconfig,Makefile}
    misc_kcfg = """
source "$(KCONFIG_EXT_PREFIX)drivers/misc/hwid/Kconfig"
source "$(KCONFIG_EXT_PREFIX)drivers/misc/mitee/Kconfig"

config HL7603_BOOST
\ttristate "HL7603 bypass boost converter"
\tdepends on I2C
\thelp
\t  Programs the output threshold of the HL7603 buck-boost converter.

config XIAOMI_WIFI_GPIO
\ttristate "Xiaomi WLAN SAR GPIO"
\tdepends on GPIOLIB && OF && NET && MI_HARDWARE_ID
\thelp
\t  Xiaomi WLAN SAR GPIO control driver.

config XIAOMI_IR_SPI
\ttristate "Xiaomi SPI IR LED character device"
\tdepends on SPI
\thelp
\t  Xiaomi SPI IR blaster character device driver.
"""
    append_once(dodge_qcom / "drivers/misc/Kconfig", "config HL7603_BOOST", misc_kcfg, before_endmenu=True)
    misc_mk = """
obj-$(CONFIG_MI_HARDWARE_ID) += hwid/
obj-$(CONFIG_HL7603_BOOST) += hl7603.o
obj-$(CONFIG_XIAOMI_IR_SPI) += ir-spi.o
ir-spi-y := xiaomi-ir-spi.o
obj-$(CONFIG_XIAOMI_WIFI_GPIO) += xiaomi_wifi_gpio.o
obj-$(CONFIG_MITEE) += mitee/
"""
    append_once(dodge_qcom / "drivers/misc/Makefile", "CONFIG_MI_HARDWARE_ID", misc_mk)

    # 2. drivers/thermal/qcom/{Kconfig,Makefile} + copy mi_thermal_interface.c alongside or keep in drivers/thermal/
    therm_kcfg = """
config MI_THERMAL_INTERFACE
\ttristate "Xiaomi thermal daemon interface"
\tdepends on CPU_FREQ && DRM && POWER_SUPPLY && QCOM_PANEL_EVENT_NOTIFIER
\thelp
\t  Xiaomi thermal_message and power_save sysfs interface for mi_thermald.

config MI_THERMAL_INTERFACE_MCA
\tbool "Forward thermal scene to MCA charging stack"
\tdepends on MI_THERMAL_INTERFACE
\tdepends on XM_POWER_SUPPLY=y || (XM_POWER_SUPPLY=m && MI_THERMAL_INTERFACE=m)
\thelp
\t  Pass sconfig and board temperature to Xiaomi MCA charging stack.
"""
    append_once(dodge_qcom / "drivers/thermal/qcom/Kconfig", "config MI_THERMAL_INTERFACE", therm_kcfg, before_endmenu=True)
    # Place mi_thermal_interface.c inside drivers/thermal/qcom/ too so drivers/Makefile's thermal/qcom/ picks it up cleanly
    mi_therm_src = dodge_qcom / "drivers/thermal/mi_thermal_interface.c"
    mi_therm_dst = dodge_qcom / "drivers/thermal/qcom/mi_thermal_interface.c"
    if mi_therm_src.exists():
        shutil.copy2(mi_therm_src, mi_therm_dst)
    append_once(dodge_qcom / "drivers/thermal/qcom/Makefile", "CONFIG_MI_THERMAL_INTERFACE", "obj-$(CONFIG_MI_THERMAL_INTERFACE) += mi_thermal_interface.o")

    # 3. drivers/gpio/{Kconfig,Makefile}
    gpio_kcfg = """
config GPIO_MI_T1
\ttristate "Xiaomi T1 RF control GPIOs"
\tdepends on OF && PROC_FS
\thelp
\t  Xiaomi T1 RF control GPIO driver.
"""
    append_once(dodge_qcom / "drivers/gpio/Kconfig", "config GPIO_MI_T1", gpio_kcfg, before_endmenu=True)
    append_once(dodge_qcom / "Kconfig.msm", "drivers/gpio/Kconfig", 'source "$(KCONFIG_EXT_PREFIX)drivers/gpio/Kconfig"', before_endmenu=True)
    append_once(dodge_qcom / "drivers/gpio/Makefile", "CONFIG_GPIO_MI_T1", "obj-$(CONFIG_GPIO_MI_T1) += gpio-mi-t1.o")

    # 4. drivers/input/fingerprint/mi_fp
    fp_kcfg = """
config INPUT_FINGERPRINT
\tbool "Fingerprint input drivers"
\tdefault y

source "$(KCONFIG_EXT_PREFIX)drivers/input/fingerprint/mi_fp/Kconfig"
"""
    append_once(dodge_qcom / "drivers/input/misc/Kconfig", "config INPUT_FINGERPRINT", fp_kcfg, before_endmenu=True)
    append_once(dodge_qcom / "drivers/input/fingerprint/Makefile", "CONFIG_FINGERPRINT_MI_FP", "obj-$(CONFIG_FINGERPRINT_MI_FP) += mi_fp/")
    append_once(dodge_qcom / "drivers/Makefile", "input/fingerprint/", "obj-y += input/fingerprint/")

    # 5. drivers/power/supply/mca
    mca_kcfg = 'source "$(KCONFIG_EXT_PREFIX)drivers/power/supply/mca/Kconfig"'
    append_once(dodge_qcom / "drivers/power/supply/Kconfig", "drivers/power/supply/mca/Kconfig", mca_kcfg, before_endmenu=True)
    append_once(dodge_qcom / "drivers/power/supply/Makefile", "CONFIG_XM_POWER_SUPPLY", "obj-$(CONFIG_XM_POWER_SUPPLY) += mca/")

    # Fix any relative source paths in mca/Kconfig to use $(KCONFIG_EXT_PREFIX) if needed
    mca_k = dodge_qcom / "drivers/power/supply/mca/Kconfig"
    if mca_k.exists():
        mt = mca_k.read_text()
        mt = re.sub(r'source\s+"drivers/', 'source "$(KCONFIG_EXT_PREFIX)drivers/', mt)
        mca_k.write_text(mt)

    # 6. Patch panel_event_notifier.h with Xiaomi thermal, fingerprint & HBM events
    pen_h = dodge_qcom / "include/linux/soc/qcom/panel_event_notifier.h"
    if pen_h.exists():
        pt = pen_h.read_text(errors="replace")
        for enum_item in ("PANEL_EVENT_NOTIFIER_CLIENT_THERMAL", "PANEL_EVENT_NOTIFIER_CLIENT_FINGERPRINT"):
            if enum_item not in pt:
                pt = pt.replace(
                    "\tPANEL_EVENT_NOTIFIER_CLIENT_MAX",
                    f"\t{enum_item},\n\tPANEL_EVENT_NOTIFIER_CLIENT_MAX",
                    1,
                )
        if "DRM_PANEL_EVENT_HBM_ON" not in pt:
            pt = pt.replace(
                "\tDRM_PANEL_EVENT_MAX",
                "\tDRM_PANEL_EVENT_HBM_ON,\n\tDRM_PANEL_EVENT_HBM_OFF,\n\tDRM_PANEL_EVENT_MAX",
                1,
            )
        pen_h.write_text(pt)

    # 7. Patch battery_charger.h so XM_POWER_SUPPLY (MCA) provides qti_battery_charger_* & hboost_*
    bc_h = dodge_qcom / "include/linux/soc/qcom/battery_charger.h"
    if bc_h.exists():
        bt = bc_h.read_text(errors="replace")
        if "CONFIG_XM_POWER_SUPPLY" not in bt:
            bt = bt.replace(
                "#if IS_ENABLED(CONFIG_QTI_BATTERY_CHARGER)",
                "#if IS_ENABLED(CONFIG_QTI_BATTERY_CHARGER) || IS_ENABLED(CONFIG_XM_POWER_SUPPLY)",
                1,
            )
            bc_h.write_text(bt)

    # 8. Downgrade benign Xiaomi dada UFS Hibern8 rx/tx_sym*_mux_clk dev_err spam to dev_dbg
    ufs_phy_c = dodge_qcom / "drivers/phy/qualcomm/phy-qcom-ufs.c"
    if ufs_phy_c.exists():
        ut = ufs_phy_c.read_text(errors="replace")
        ut_new = re.sub(
            r'dev_err_ratelimited\(dev,\s*"%s: fail (rx_sym[01]|tx_sym0)_mux_clk %d\\n"',
            r'dev_dbg(dev, "%s: fail \1_mux_clk %d\\n"',
            ut,
        )
        if ut_new != ut:
            ufs_phy_c.write_text(ut_new)
            print("[overlay] Silenced benign UFS H8 *_mux_clk dev_err_ratelimited spam in phy-qcom-ufs.c")

    # Ensure -mgeneral-regs-only across all added subdirs
    for mk in (dodge_qcom / "drivers/power/supply/mca/Kbuild",
               dodge_qcom / "drivers/misc/mitee/Makefile",
               dodge_qcom / "drivers/input/fingerprint/mi_fp/Makefile"):
        if mk.exists():
            t = mk.read_text()
            if "-mgeneral-regs-only" not in t:
                mk.write_text("ccflags-y += -mgeneral-regs-only\n" + t)
    print("[overlay] Wired dada Kconfig, QCOM header bridges & Makefile hooks into dodge-sm8750-qcom")


def merge_xiaomi_haptics_attrs(dodge_qcom: Path):
    hap = dodge_qcom / "drivers/input/misc/qcom-hv-haptics.c"
    if not hap.exists():
        print("[overlay] WARN: qcom-hv-haptics.c not found in dodge_qcom")
        return
    t = hap.read_text(errors="replace")
    if "mi_f0_ctrl_show" in t:
        print("[overlay] qcom-hv-haptics.c already carries Xiaomi LRA attrs")
        return

    # 1. Add lra_calibrated field into struct haptics_hw_config
    cfg_anc = "\tbool\t\t\tmeasure_lra_impedance;"
    if cfg_anc in t:
        t = t.replace(cfg_anc, cfg_anc + "\n\tbool\t\t\tlra_calibrated;", 1)

    # 2. Inject Xiaomi LRA sysfs attrs right before hap_class_attrs[]
    mi_attrs_code = r"""
/* Xiaomi 15 (dada) LRA calibration & frequency/vmax sysfs attributes
 * Preserved alongside Dodge-CLO RichTap support for ColorOS 17 vibrator HALs. */
static ssize_t lra_calibration_store(const struct class *c,
		const struct class_attribute *attr, const char *buf, size_t count)
{
	struct haptics_chip *chip = container_of(c,
			struct haptics_chip, hap_class);
	u32 val;

	if (kstrtou32(buf, 0, &val))
		return -EINVAL;
	if (val)
		chip->config.lra_calibrated = true;
	return count;
}
static CLASS_ATTR_WO(lra_calibration);

static ssize_t lra_calibration_check_show(const struct class *c,
		const struct class_attribute *attr, char *buf)
{
	struct haptics_chip *chip = container_of(c,
			struct haptics_chip, hap_class);

	return scnprintf(buf, PAGE_SIZE, "%d\n", chip->config.lra_calibrated ? 1 : 0);
}
static CLASS_ATTR_RO(lra_calibration_check);

static ssize_t mi_custom_vmax_ctrl_store(const struct class *c,
		const struct class_attribute *attr, const char *buf, size_t count)
{
	struct haptics_chip *chip = container_of(c,
			struct haptics_chip, hap_class);
	u32 val;

	if (kstrtou32(buf, 0, &val))
		return -EINVAL;
	val = min_t(u32, val, 8200);
	chip->config.fifo_vmax_mv = val;
	if (chip->custom_effect)
		chip->custom_effect->vmax_mv = val;
	return count;
}

static ssize_t mi_custom_vmax_ctrl_show(const struct class *c,
		const struct class_attribute *attr, char *buf)
{
	struct haptics_chip *chip = container_of(c,
			struct haptics_chip, hap_class);

	return scnprintf(buf, PAGE_SIZE, "%u\n", chip->config.fifo_vmax_mv);
}
static CLASS_ATTR_RW(mi_custom_vmax_ctrl);

static ssize_t mi_f0_ctrl_store(const struct class *c,
		const struct class_attribute *attr, const char *buf, size_t count)
{
	struct haptics_chip *chip = container_of(c,
			struct haptics_chip, hap_class);
	u32 val;

	if (kstrtou32(buf, 0, &val) || !val)
		return -EINVAL;

	chip->config.cl_t_lra_us = USEC_PER_SEC * 10 / val;
	chip->config.t_lra_us = chip->config.cl_t_lra_us;
	chip->config.lra_calibrated = true;
	return count;
}

static ssize_t mi_f0_ctrl_show(const struct class *c,
		const struct class_attribute *attr, char *buf)
{
	struct haptics_chip *chip = container_of(c,
			struct haptics_chip, hap_class);
	u32 t_us = chip->config.cl_t_lra_us ? chip->config.cl_t_lra_us : chip->config.t_lra_us;

	if (!t_us)
		return scnprintf(buf, PAGE_SIZE, "0\n");
	return scnprintf(buf, PAGE_SIZE, "%u\n", (u32)(USEC_PER_SEC * 10 / t_us));
}
static CLASS_ATTR_RW(mi_f0_ctrl);

static ssize_t mi_vmax_ctrl_store(const struct class *c,
		const struct class_attribute *attr, const char *buf, size_t count)
{
	struct haptics_chip *chip = container_of(c,
			struct haptics_chip, hap_class);
	u32 val;

	if (kstrtou32(buf, 0, &val))
		return -EINVAL;
	if (val > chip->config.drv_wf_slew_rate_max_mv && chip->config.vmax_mv)
		val = min(val, chip->config.vmax_mv);
	chip->config.vmax_mv = val;
	return count;
}

static ssize_t mi_vmax_ctrl_show(const struct class *c,
		const struct class_attribute *attr, char *buf)
{
	struct haptics_chip *chip = container_of(c,
			struct haptics_chip, hap_class);

	return scnprintf(buf, PAGE_SIZE, "%u\n", chip->config.vmax_mv);
}
static CLASS_ATTR_RW(mi_vmax_ctrl);

static ssize_t mi_f0_check_show(const struct class *c,
		const struct class_attribute *attr, char *buf)
{
	struct haptics_chip *chip = container_of(c,
			struct haptics_chip, hap_class);
	u32 t_us = chip->config.cl_t_lra_us ? chip->config.cl_t_lra_us : chip->config.t_lra_us;

	return scnprintf(buf, PAGE_SIZE, "%u\n", t_us ? (u32)(USEC_PER_SEC * 10 / t_us) : 0);
}
static CLASS_ATTR_RO(mi_f0_check);
"""
    # Avoid referencing nonexistent drv_wf_slew_rate_max_mv and cap vmax_mv safely
    mi_attrs_code = mi_attrs_code.replace(
        "if (val > chip->config.drv_wf_slew_rate_max_mv && chip->config.vmax_mv)\n\t\tval = min(val, chip->config.vmax_mv);",
        "val = min_t(u32, val, 8200);"
    )

    # 2b. Fix Xiaomi 15 (dada) LRA hardware calibration & remove Dodge-CLO 9.5V / 80Hz / dev_err hazards:
    # (a) Read Xiaomi DT qcom,custom_vmax_mv (8200 mV) into fifo_vmax_mv instead of OnePlus 13 9500 mV default
    old_fifo_dt = (
        '\trc = of_property_read_u32(node, "qcom,fifo-vmax-mv", &config->fifo_vmax_mv);\n'
        '\tif (rc || config->fifo_vmax_mv >= MAX_VMAX_MV) {\n'
        '\t\tconfig->fifo_vmax_mv = DEFAULT_FIFO_VMAX;\n'
        '\t}'
    )
    new_fifo_dt = (
        '\trc = of_property_read_u32(node, "qcom,fifo-vmax-mv", &config->fifo_vmax_mv);\n'
        '\tif (rc)\n'
        '\t\trc = of_property_read_u32(node, "qcom,custom_vmax_mv", &config->fifo_vmax_mv);\n'
        '\tif (rc || config->fifo_vmax_mv >= MAX_VMAX_MV) {\n'
        '\t\tconfig->fifo_vmax_mv = 8200;\n'
        '\t}'
    )
    assert old_fifo_dt in t, "qcom,fifo-vmax-mv DT anchor not found in qcom-hv-haptics.c"
    t = t.replace(old_fifo_dt, new_fifo_dt, 1)

    # (b) Enforce Xiaomi 15 8200 mV hardware ceiling in fifo_vmax_store
    old_fifo_store = (
        '\tif (val) {\n'
        '\t\tchip->config.fifo_vmax_mv = val;\n'
        '\t\tchip->custom_effect->vmax_mv = val;\n'
        '\t}'
    )
    new_fifo_store = (
        '\tif (val) {\n'
        '\t\tval = min_t(int, val, 8200);\n'
        '\t\tchip->config.fifo_vmax_mv = val;\n'
        '\t\tif (chip->custom_effect)\n'
        '\t\t\tchip->custom_effect->vmax_mv = val;\n'
        '\t}'
    )
    if old_fifo_store in t:
        t = t.replace(old_fifo_store, new_fifo_store, 1)

    # (c) Always reset out-of-range SDAM cl_t_lra_us (80.5 Hz garbage!) back to DT t_lra_us (5882 us = 170 Hz)
    old_cl_guard = (
        '#ifndef OPLUS_FEATURE_CHG_BASIC\n'
        '\t\tconfig->cl_t_lra_us = config->t_lra_us;\n'
        '\t\tchip->config.rc_clk_cal_count = 0;\n'
        '#endif'
    )
    new_cl_guard = (
        '\t\tconfig->cl_t_lra_us = config->t_lra_us;\n'
        '\t\tchip->config.rc_clk_cal_count = 0;'
    )
    assert old_cl_guard in t, "CL_TLRA_ERROR_RANGE_PCT guard anchor not found in qcom-hv-haptics.c"
    t = t.replace(old_cl_guard, new_cl_guard, 1)

    # (d) Report calibrated or DT F0 cleanly in lra_frequency_hz_show without dev_err spam
    old_lra_freq = (
        '\tif (chip->cal_data.cl_t_lra_us != 0) {\n'
        '\t\tcl_f_lra = USEC_PER_SEC / chip->cal_data.cl_t_lra_us;\n'
        '\t} else {\n'
        '\t\tcl_f_lra = 0;\n'
        '\t}\n'
        '\tdev_err(chip->dev, "lra_frequency_hz read : %d,chip->cal_data.cl_t_lra_us:%d\\n",\n'
        '\t\t\t\tcl_f_lra, chip->cal_data.cl_t_lra_us);'
    )
    new_lra_freq = (
        '\tif (chip->cal_data.cl_t_lra_us != 0) {\n'
        '\t\tcl_f_lra = USEC_PER_SEC / chip->cal_data.cl_t_lra_us;\n'
        '\t} else if (chip->config.cl_t_lra_us != 0) {\n'
        '\t\tcl_f_lra = USEC_PER_SEC / chip->config.cl_t_lra_us;\n'
        '\t} else if (chip->config.t_lra_us != 0) {\n'
        '\t\tcl_f_lra = USEC_PER_SEC / chip->config.t_lra_us;\n'
        '\t} else {\n'
        '\t\tcl_f_lra = 0;\n'
        '\t}\n'
        '\tdev_dbg(chip->dev, "lra_frequency_hz read : %d,chip->cal_data.cl_t_lra_us:%d\\n",\n'
        '\t\t\t\tcl_f_lra, chip->cal_data.cl_t_lra_us);'
    )
    if old_lra_freq in t:
        t = t.replace(old_lra_freq, new_lra_freq, 1)

    # (e) Downgrade per-keystroke hot-path dev_err spam to dev_dbg (zero kmsg/logd churn)
    t = t.replace(
        'dev_err(chip->dev, "haptics_enable_play, 0xf209=0x%x\\n", val);',
        'dev_dbg(chip->dev, "haptics_enable_play, 0xf209=0x%x\\n", val);',
    )
    t = t.replace(
        'dev_err(chip->dev, "custom data %d length %d with play-rate %d Hz,magnitude=0x%x\\n",',
        'dev_dbg(chip->dev, "custom data %d length %d with play-rate %d Hz,magnitude=0x%x\\n",',
    )

    has_lra_cal = "lra_calibration_store" in t
    if has_lra_cal:
        # Remove our duplicate lra_calibration_store/CLASS_ATTR_WO(lra_calibration) since Dodge already defines it
        mi_attrs_code = re.sub(
            r"static ssize_t lra_calibration_store\(.*?static CLASS_ATTR_WO\(lra_calibration\);\n?",
            "",
            mi_attrs_code,
            flags=re.S,
        )

    arr_anc = "static struct attribute *hap_class_attrs[] = {"
    if arr_anc in t:
        t = t.replace(arr_anc, mi_attrs_code + "\n" + arr_anc, 1)
        idx = t.index(arr_anc)
        null_idx = t.index("\tNULL,", idx)
        add_entries = (
            ("" if has_lra_cal else "\t&class_attr_lra_calibration.attr,\n") +
            "\t&class_attr_lra_calibration_check.attr,\n"
            "\t&class_attr_mi_custom_vmax_ctrl.attr,\n"
            "\t&class_attr_mi_f0_ctrl.attr,\n"
            "\t&class_attr_mi_vmax_ctrl.attr,\n"
            "\t&class_attr_mi_f0_check.attr,\n"
        )
        t = t[:null_idx] + add_entries + t[null_idx:]
        hap.write_text(t)
        print(f"[overlay] Merged Xiaomi LRA attrs onto Dodge RichTap qcom-hv-haptics.c (has_lra_cal={has_lra_cal})")
    else:
        print("[overlay] WARN: hap_class_attrs[] anchor not found in qcom-hv-haptics.c")


def fix_612_apis_in_tree(root: Path):
    """Apply safe 6.6 -> 6.12 API conversions (strlcpy, no_llseek, class_create, __assign_str, .remove->void)."""
    counts = {"strlcpy": 0, "no_llseek": 0, "class_create": 0, "assign_str": 0, "remove_void": 0}
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix not in (".c", ".h"):
            continue
        txt = p.read_text(errors="replace")
        orig = txt
        txt, n = re.subn(r'\bstrlcpy\b', 'strscpy', txt); counts["strlcpy"] += n
        txt, n = re.subn(r'\bno_llseek\b', 'noop_llseek', txt); counts["no_llseek"] += n
        txt, n = re.subn(r'class_create\s*\(\s*THIS_MODULE\s*,\s*', 'class_create(', txt); counts["class_create"] += n
        txt, n = re.subn(r'__assign_str\s*\(\s*([^,]+?)\s*,\s*[^)]+?\)', r'__assign_str(\1)', txt); counts["assign_str"] += n

        targets = set()
        for m in re.finditer(r'struct\s+(platform_driver|i2c_driver|spi_driver)\s+\w+\s*=\s*\{(.*?)\n\};', txt, re.S):
            rm = re.search(r'\.remove\s*=\s*(?:__exit_p\s*\(\s*)?([A-Za-z_]\w*)', m.group(2))
            if rm:
                targets.add(rm.group(1))
        for fn in sorted(targets):
            pat = re.compile(r'(?m)^((?:static\s+)?(?:__exit\s+)?)int(\s+' + re.escape(fn) + r'\s*\([^;{]*\)\s*\{)')
            m = pat.search(txt)
            if not m:
                continue
            start_brace = m.end() - 1
            depth = 0; pos = start_brace
            in_str = in_chr = in_lc = in_bc = False
            while pos < len(txt):
                c = txt[pos]; nc = txt[pos+1] if pos+1 < len(txt) else ''
                if in_lc:
                    if c == '\n': in_lc = False
                elif in_bc:
                    if c == '*' and nc == '/': in_bc = False; pos += 1
                elif in_str:
                    if c == '\\': pos += 1
                    elif c == '"': in_str = False
                elif in_chr:
                    if c == '\\': pos += 1
                    elif c == "'": in_chr = False
                else:
                    if c == '/' and nc == '/': in_lc = True; pos += 1
                    elif c == '/' and nc == '*': in_bc = True; pos += 1
                    elif c == '"': in_str = True
                    elif c == "'": in_chr = True
                    elif c == '{': depth += 1
                    elif c == '}':
                        depth -= 1
                        if depth == 0: break
                pos += 1
            body = txt[start_brace:pos+1]
            new_body = re.sub(r'\breturn\s+[^;]+;', 'return;', body)
            new_hdr = m.group(1) + 'void' + m.group(2)[:-1]
            txt = txt[:m.start()] + new_hdr + new_body + txt[pos+1:]
            fpat = re.compile(r'(?m)^((?:static\s+)?(?:__exit\s+)?)int(\s+' + re.escape(fn) + r'\s*\([^;{]*\)\s*;)')
            txt = fpat.sub(r'\1void\2', txt)
            counts["remove_void"] += 1

        if txt != orig:
            p.write_text(txt)
    print(f"[overlay] 6.12 API fixes in {root.name}: {counts}")


def overlay_xiaomi_oot(xiaomi_mods: Path, dodge_mods: Path):
    # 1. Port Xiaomi 15 (dada) native display-drivers (with mi_disp + o3_42_0d_0a LTPO OLED) to Linux 6.12.120
    xm_disp = xiaomi_mods / "qcom/opensource/display-drivers"
    dg_disp = dodge_mods / "qcom/opensource/display-drivers"
    if xm_disp.exists():
        fix_612_apis_in_tree(xm_disp)
        # Copy Dodge 6.12 DP MST compatibility wrapper (adds dp_mst_add_payload_part2 for 6.8+)
        dg_mst = dg_disp / "msm/dp/dp_mst_drm.c"
        xm_mst = xm_disp / "msm/dp/dp_mst_drm.c"
        if dg_mst.exists() and xm_mst.exists():
            shutil.copy2(dg_mst, xm_mst)
        # Patch msm/msm_drv.c for 6.12 DRM APIs (keep 1-arg drm_fb_helper_restore_fbdev_mode_unlocked for AOSP 6.12.120)
        xm_drv = xm_disp / "msm/msm_drv.c"
        if xm_drv.exists():
            mt = xm_drv.read_text(errors="replace")
            mt = mt.replace(
                "static void msm_fb_output_poll_changed(struct drm_device *dev)",
                "static void __maybe_unused msm_fb_output_poll_changed(struct drm_device *dev)",
            )
            mt = mt.replace("\t.output_poll_changed = msm_fb_output_poll_changed,\n", "")
            if "FOP_UNSIGNED_OFFSET" not in mt:
                mt = mt.replace(
                    "\t.mmap               = msm_gem_mmap,\n};",
                    "\t.mmap               = msm_gem_mmap,\n\t.fop_flags          = FOP_UNSIGNED_OFFSET,\n};",
                )
            if "msm_postclose_last" not in mt:
                postclose_wrapper = (
                    "static void msm_postclose_last(struct drm_device *dev, struct drm_file *file)\n"
                    "{\n"
                    "\tmsm_postclose(dev, file);\n"
                    "\tif (atomic_read(&dev->open_count) == 1)\n"
                    "\t\tmsm_lastclose(dev);\n"
                    "}\n\n"
                    "static struct drm_driver msm_driver = {"
                )
                mt = mt.replace("static struct drm_driver msm_driver = {", postclose_wrapper, 1)
                mt = mt.replace(
                    "\t.postclose          = msm_postclose,\n\t.lastclose          = msm_lastclose,",
                    "\t.postclose          = msm_postclose_last,",
                )
            xm_drv.write_text(mt)
        # Patch msm/sde_io_util.c for 6.11+ 3-arg of_property_for_each_u32
        xm_iou = xm_disp / "msm/sde_io_util.c"
        if xm_iou.exists():
            it = xm_iou.read_text(errors="replace")
            it = it.replace("\tstruct property *prop;\n\tconst __be32 *cur;\n", "")
            it = re.sub(
                r'of_property_for_each_u32\s*\(\s*pdev->dev\.of_node\s*,\s*"qcom,pmic-arb-address"\s*,\s*prop\s*,\s*cur\s*,\s*val\s*\)',
                'of_property_for_each_u32(pdev->dev.of_node, "qcom,pmic-arb-address", val)',
                it,
            )
            xm_iou.write_text(it)
        # Ensure <linux/vmalloc.h> in every display-drivers .c file using vmalloc/vzalloc/vfree/vmap/vunmap
        vm_count = 0
        for cp in sorted(xm_disp.rglob("*.c")):
            vt = cp.read_text(errors="replace")
            if re.search(r"\b(v[zm]alloc|vfree|vmap|vunmap|vmalloc_user|vzalloc_node|VM_MAP)\b", vt) and "vmalloc.h" not in vt:
                m_inc = re.search(r"(?m)^#include\s+", vt)
                if m_inc:
                    vt = vt[:m_inc.start()] + "#include <linux/vmalloc.h>\n" + vt[m_inc.start():]
                else:
                    vt = "#include <linux/vmalloc.h>\n" + vt
                cp.write_text(vt)
                vm_count += 1
        print(f"[overlay] Added <linux/vmalloc.h> to {vm_count} display-drivers .c files")
        # Ensure <linux/io.h> in sde_cesta_hw.c and <linux/ktime.h> in sde_encoder.c
        for rel_inc, hdr in (("msm/sde_cesta_hw.c", "<linux/io.h>"), ("msm/sde/sde_encoder.c", "<linux/ktime.h>")):
            ip = xm_disp / rel_inc
            if ip.exists():
                it = ip.read_text(errors="replace")
                if hdr not in it:
                    ip.write_text(f"#include {hdr}\n" + it)
        # Update dsi_display.h prototype to match void dsi_display_dev_remove() on Linux 6.12
        dsi_disp_h = xm_disp / "msm/dsi/dsi_display.h"
        if dsi_disp_h.exists():
            dt = dsi_disp_h.read_text(errors="replace")
            dt = dt.replace(
                "int dsi_display_dev_remove(struct platform_device *pdev);",
                "void dsi_display_dev_remove(struct platform_device *pdev);",
            )
            dsi_disp_h.write_text(dt)
        # Remove LineageOS-specific has_ddic_auto_1hz 3-mode filter from msm/dsi/dsi_drm.c
        # so ALL 11 stock Xiaomi dada o3_42_0d_0a DT timing modes (with unique hskew) are
        # exposed to ColorOS HWC / overlay.so v6.2 / libNyako_hook_ltpofix.so v9 (120Hz & 60Hz LTPO).
        dsi_drm_c = xm_disp / "msm/dsi/dsi_drm.c"
        if dsi_drm_c.exists():
            drmt = dsi_drm_c.read_text(errors="replace")
            if "bool has_ddic_auto_1hz = false;" in drmt:
                repl_pairs = [
                    (
                        "#ifdef MI_DISPLAY_MODIFY\n\t{\n\t\tbool has_ddic_auto_1hz = false;",
                        "#if 0 /* Preserve all 11 stock dada o3_42_0d_0a DT modes for ColorOS HWC & LTPO */\n\t{\n\t\tbool has_ddic_auto_1hz = false;",
                    ),
                    (
                        "#ifdef MI_DISPLAY_MODIFY\n\t\tif (has_ddic_auto_1hz && is_ddic_auto_1hz && had_preferred_120 &&",
                        "#if 0 /* Preserve stock DT mode_idx==0 preferred mode */\n\t\tif (has_ddic_auto_1hz && is_ddic_auto_1hz && had_preferred_120 &&",
                    ),
                    (
                        "#ifdef MI_DISPLAY_MODIFY\n\t\tadded_count++;\n\t}\n\tif (has_ddic_auto_1hz && added_count > 0)",
                        "#if 0 /* Preserve full count of all 11 stock DT modes */\n\t\tadded_count++;\n\t}\n\tif (has_ddic_auto_1hz && added_count > 0)",
                    ),
                ]
                for old_s, new_s in repl_pairs:
                    if old_s not in drmt:
                        raise RuntimeError(f"Failed to match has_ddic_auto_1hz anchor in dsi_drm.c: {old_s!r}")
                    drmt = drmt.replace(old_s, new_s, 1)
                dsi_drm_c.write_text(drmt)
                print("[overlay] Restored all 11 stock dada o3_42_0d_0a DRM modes in msm/dsi/dsi_drm.c (removed LineageOS 3-mode filter)")
        # Patch msm-lease/msm_lease_drv.c FOP_UNSIGNED_OFFSET
        xm_lease = xm_disp / "msm-lease/msm_lease_drv.c"
        if xm_lease.exists():
            lt = xm_lease.read_text(errors="replace")
            if "FOP_UNSIGNED_OFFSET" not in lt:
                lt = lt.replace(
                    "\t.mmap               = msm_lease_mmap,\n};",
                    "\t.mmap               = msm_lease_mmap,\n\t.fop_flags          = FOP_UNSIGNED_OFFSET,\n};",
                )
                xm_lease.write_text(lt)
        # Patch msm/dp/dp_altmode.c for Dodge-CLO 8-arg dwc3_msm_set_dp_mode()
        xm_dp_alt = xm_disp / "msm/dp/dp_altmode.c"
        if xm_dp_alt.exists():
            at = xm_dp_alt.read_text(errors="replace")
            at = at.replace(
                "dwc3_msm_set_dp_mode(&usb_pdev->dev, altmode->connected, altmode->lanes);",
                "dwc3_msm_set_dp_mode(&usb_pdev->dev, altmode->connected, altmode->lanes, 0, 0, 0, 0, 0);",
            )
            xm_dp_alt.write_text(at)
        # Stub Xiaomi PMIC pwrkey-bark callback hook absent from stock GKI pm8941-pwrkey
        mi_panel = xm_disp / "msm/mi_disp/mi_dsi_panel.c"
        if mi_panel.exists():
            pt = mi_panel.read_text(errors="replace")
            pt = pt.replace(
                "extern void mi_display_pwrkey_callback_set(mi_display_pwrkey_callback);",
                "static inline void mi_display_pwrkey_callback_set(mi_display_pwrkey_callback cb) { (void)cb; }",
            )
            mi_panel.write_text(pt)
        # Relax -Werror in msm/Kbuild so benign 6.12 compiler warnings don't abort msm_drm.ko
        xm_kb = xm_disp / "msm/Kbuild"
        if xm_kb.exists():
            kt = xm_kb.read_text(errors="replace")
            kt = kt.replace("-Werror\\", "-Wno-error\\")
            xm_kb.write_text(kt)
        print("[overlay] Ported Xiaomi dada native display-drivers (with mi_disp) to Linux 6.12.120")

    # 1b. Port Xiaomi 15 (dada) native camera-kernel (qcom,csiphy-v2.3.0-o3, FeatureAutoEQ, Leica sem1217s OIS) to Linux 6.12.120
    xm_cam = xiaomi_mods / "qcom/opensource/camera-kernel"
    if xm_cam.exists():
        # Replace strlcpy / __assign_str / no_llseek / class_create and wrap all platform_driver & i3c_driver .remove -> void
        cam_counts = {"strlcpy": 0, "assign_str": 0, "remove_wrap": 0, "vmalloc": 0}
        for cp in sorted(xm_cam.rglob("*")):
            if not cp.is_file() or cp.suffix not in (".c", ".h"):
                continue
            txt = cp.read_text(errors="replace")
            orig = txt
            txt, n = re.subn(r'\bstrlcpy\b', 'strscpy', txt); cam_counts["strlcpy"] += n
            txt, n = re.subn(r'__assign_str\s*\(\s*([^,]+?)\s*,\s*[^)]+?\)', r'__assign_str(\1)', txt); cam_counts["assign_str"] += n
            if cp.suffix == ".c":
                if re.search(r"\b(v[zm]alloc|vfree|vmap|vunmap|vmalloc_user|vzalloc_node|VM_MAP)\b", txt) and "vmalloc.h" not in txt:
                    m_inc = re.search(r"(?m)^#include\s+", txt)
                    if m_inc:
                        txt = txt[:m_inc.start()] + "#include <linux/vmalloc.h>\n" + txt[m_inc.start():]
                    else:
                        txt = "#include <linux/vmalloc.h>\n" + txt
                    cam_counts["vmalloc"] += 1
                # Wrap struct platform_driver & struct i3c_driver .remove callbacks with 6.12 void trampolines
                # (safe for int, int32_t, and cross-TU .remove functions without touching headers!)
                def _wrap_remove(m):
                    drv_type = m.group(1)
                    drv_decl = m.group(0)
                    rm = re.search(r'(\.remove\s*=\s*)([A-Za-z_]\w*)', drv_decl)
                    if not rm:
                        return drv_decl
                    fn = rm.group(2)
                    if fn.endswith("_void"):
                        return drv_decl
                    arg_t = "struct platform_device *pdev" if drv_type == "platform_driver" else "struct i3c_device *pdev"
                    wfn = f"{fn}_void"
                    cam_counts["remove_wrap"] += 1
                    wrapper = f"static void {wfn}({arg_t})\n{{\n\t{fn}(pdev);\n}}\n\n"
                    return wrapper + drv_decl[:rm.start(2)] + wfn + drv_decl[rm.end(2):]
                txt = re.sub(
                    r'(?:static\s+)?struct\s+(platform_driver|i3c_driver)\s+\w+\s*=\s*\{.*?\n\};',
                    _wrap_remove,
                    txt,
                    flags=re.S,
                )
            if txt != orig:
                cp.write_text(txt)
        cam_soc_u = xm_cam / "drivers/cam_utils/cam_soc_util.c"
        if cam_soc_u.exists():
            st = cam_soc_u.read_text(errors="replace")
            if "gpio_free_array(gpio_tbl, size);" in st:
                st = st.replace(
                    "gpio_free_array(gpio_tbl, size);",
                    "for (i = 0; i < size; i++)\n\t\t\tgpio_free(gpio_tbl[i].gpio);",
                )
                cam_soc_u.write_text(st)
                print("[overlay] Replaced removed 6.12 gpio_free_array() in camera-kernel/drivers/cam_utils/cam_soc_util.c")
        print(f"[overlay] Ported Xiaomi dada native camera-kernel (qcom,csiphy-v2.3.0-o3 + sem1217s OIS) to Linux 6.12.120: {cam_counts}")

    # 2. Copy Xiaomi cs35l43 codec into dodge audio-kernel & fix audio-kernel infinite recursion (obj-y += ./)
    cs_src = xiaomi_mods / "qcom/opensource/audio-kernel/asoc/codecs/cs35l43"
    cs_dst = dodge_mods / "qcom/opensource/audio-kernel/asoc/codecs/cs35l43"
    if cs_src.exists():
        if cs_dst.exists():
            shutil.rmtree(cs_dst)
        shutil.copytree(cs_src, cs_dst)
        h_src = xiaomi_mods / "qcom/opensource/audio-kernel/include/asoc/cs35l43.h"
        h_dst = dodge_mods / "qcom/opensource/audio-kernel/include/asoc/cs35l43.h"
        if h_src.exists():
            h_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(h_src, h_dst)
        fix_612_apis_in_tree(cs_dst)
        # 6.12 cs_dsp & ASoC API fixes for Xiaomi cs35l43_dlkm
        wm_c = cs_dst / "wm_adsp.c"
        if wm_c.exists():
            wt = wm_c.read_text(errors="replace")
            wt = wt.replace("cs_dsp->fw_ver", "cs_dsp->wmfw_ver")
            wt = wt.replace("asoc_rtd_to_codec(", "snd_soc_rtd_to_codec(")
            if "MODULE_IMPORT_NS(FW_CS_DSP)" not in wt:
                wt += "\nMODULE_IMPORT_NS(FW_CS_DSP);\n"
            wm_c.write_text(wt)
            print("[overlay] Fixed 6.12 cs_dsp->wmfw_ver & snd_soc_rtd_to_codec in cs35l43/wm_adsp.c")

    # 2b. Bind Xiaomi 15 (dada) dual Cirrus Logic CS35L43 SmartPAs (0-0040 'B', 0-0042 'T')
    # to Secondary TDM RX (sec_tdm_rx_0) in machine_dlkm (msm_dailink.h) and expose
    # /sys/kernel/smartpa/smartpa_type = "none\n" in sun.c (matching Xiaomi dada stock).
    dl_h = dodge_mods / "qcom/opensource/audio-kernel/asoc/msm_dailink.h"
    if dl_h.exists():
        dt = dl_h.read_text(errors="replace")
        old_sec_tdm = (
            'SND_SOC_DAILINK_DEFS(sec_tdm_rx_0,\n'
            '\tDAILINK_COMP_ARRAY(COMP_CPU("snd-soc-dummy-dai")),\n'
            '\tDAILINK_COMP_ARRAY(COMP_CODEC("msm-stub-codec.1", "msm-stub-rx")),\n'
            '\tDAILINK_COMP_ARRAY(COMP_PLATFORM("snd-soc-dummy")));'
        )
        new_sec_tdm = (
            '/* Xiaomi 15 (dada): bind dual Cirrus Logic CS35L43 SmartPAs (B=0-0040, T=0-0042) */\n'
            'SND_SOC_DAILINK_DEFS(sec_tdm_rx_0,\n'
            '\tDAILINK_COMP_ARRAY(COMP_CPU("snd-soc-dummy-dai")),\n'
            '\tDAILINK_COMP_ARRAY(COMP_CODEC("cs35l43.0-0040", "cs35l43-rx-0040"),\n'
            '\t\t\t   COMP_CODEC("cs35l43.0-0042", "cs35l43-rx-0042")),\n'
            '\tDAILINK_COMP_ARRAY(COMP_PLATFORM("snd-soc-dummy")));'
        )
        if "cs35l43.0-0040" not in dt:
            if old_sec_tdm not in dt:
                raise RuntimeError("Failed to find sec_tdm_rx_0 stub definition in audio-kernel/asoc/msm_dailink.h")
            dt = dt.replace(old_sec_tdm, new_sec_tdm, 1)
            dl_h.write_text(dt)
            print("[overlay] Bound Xiaomi dada dual CS35L43 SmartPAs (0-0040, 0-0042) to sec_tdm_rx_0 in msm_dailink.h")

    sun_c = dodge_mods / "qcom/opensource/audio-kernel/asoc/sun.c"
    if sun_c.exists():
        st = sun_c.read_text(errors="replace")
        old_init = (
            'static int __init msm_asoc_machine_init(void)\n'
            '{\n'
            '\tsnd_card_sysfs_init();\n'
            '\treturn platform_driver_register(&sun_asoc_machine_driver);\n'
            '}\n'
            'module_init(msm_asoc_machine_init);\n'
            '\n'
            'static void __exit msm_asoc_machine_exit(void)\n'
            '{\n'
            '\tplatform_driver_unregister(&sun_asoc_machine_driver);\n'
            '}\n'
            'module_exit(msm_asoc_machine_exit);'
        )
        new_init = (
            '/* Xiaomi dada audio HAL reads /sys/kernel/smartpa/smartpa_type ("none" for CS35L43) */\n'
            'static struct kobject *smartpa_kobj;\n'
            '\n'
            'static ssize_t smartpa_type_show(struct kobject *kobj,\n'
            '\t\t\t\t struct kobj_attribute *attr, char *buf)\n'
            '{\n'
            '\treturn sysfs_emit(buf, "none\\n");\n'
            '}\n'
            '\n'
            'static struct kobj_attribute smartpa_type_attr = __ATTR_RO(smartpa_type);\n'
            '\n'
            'static int smartpa_sysfs_init(void)\n'
            '{\n'
            '\tint ret;\n'
            '\n'
            '\tsmartpa_kobj = kobject_create_and_add("smartpa", kernel_kobj);\n'
            '\tif (!smartpa_kobj)\n'
            '\t\treturn -ENOMEM;\n'
            '\n'
            '\tret = sysfs_create_file(smartpa_kobj, &smartpa_type_attr.attr);\n'
            '\tif (ret) {\n'
            '\t\tkobject_put(smartpa_kobj);\n'
            '\t\tsmartpa_kobj = NULL;\n'
            '\t}\n'
            '\treturn ret;\n'
            '}\n'
            '\n'
            'static void smartpa_sysfs_deinit(void)\n'
            '{\n'
            '\tkobject_put(smartpa_kobj);\n'
            '}\n'
            '\n'
            'static int __init msm_asoc_machine_init(void)\n'
            '{\n'
            '\tint ret;\n'
            '\n'
            '\tsnd_card_sysfs_init();\n'
            '\tret = smartpa_sysfs_init();\n'
            '\tif (ret)\n'
            '\t\tpr_err("%s: failed to create smartpa sysfs: %d\\n", __func__, ret);\n'
            '\tret = platform_driver_register(&sun_asoc_machine_driver);\n'
            '\tif (ret)\n'
            '\t\tsmartpa_sysfs_deinit();\n'
            '\treturn ret;\n'
            '}\n'
            'module_init(msm_asoc_machine_init);\n'
            '\n'
            'static void __exit msm_asoc_machine_exit(void)\n'
            '{\n'
            '\tplatform_driver_unregister(&sun_asoc_machine_driver);\n'
            '\tsmartpa_sysfs_deinit();\n'
            '}\n'
            'module_exit(msm_asoc_machine_exit);'
        )
        if "smartpa_sysfs_init" not in st:
            if old_init not in st:
                raise RuntimeError("Failed to find msm_asoc_machine_init in audio-kernel/asoc/sun.c")
            st = st.replace(old_init, new_init, 1)
            sun_c.write_text(st)
            print("[overlay] Added /sys/kernel/smartpa/smartpa_type sysfs node to audio-kernel/asoc/sun.c")

    codecs_kb = dodge_mods / "qcom/opensource/audio-kernel/asoc/codecs/Kbuild"
    if codecs_kb.exists():
        ck = codecs_kb.read_text(errors="replace")
        ck_new = re.sub(r'(?m)^\s*obj-y\s*\+=\s*\./\s*$', '# removed infinite-recursion obj-y += ./', ck)
        if ck_new != ck:
            codecs_kb.write_text(ck_new)
            print("[overlay] Removed infinite-recursion 'obj-y += ./' from audio-kernel/asoc/codecs/Kbuild")

    audio_kb = dodge_mods / "qcom/opensource/audio-kernel/Kbuild"
    if audio_kb.exists():
        ak = audio_kb.read_text(errors="replace")
        # Drop OnePlus-only oplus/ PA subdir on Xiaomi dada (cs35l43 built as standalone target so core 37 audio .kos never fail)
        ak = ak.replace("obj-y += oplus/", "# obj-y += oplus/ (disabled on Xiaomi dada)")
        audio_kb.write_text(ak)
        print("[overlay] Updated audio-kernel/Kbuild for Xiaomi dada (no OnePlus oplus/ PA loop; cs35l43 built standalone)")

    # 3. Fix $(srctree)/$(src) path doubling in dataipa & datarmnet Kbuilds
    for rel_kb in ("qcom/opensource/dataipa/drivers/platform/msm/Kbuild",
                   "qcom/opensource/dataipa/drivers/platform/msm/Makefile",
                   "qcom/opensource/dataipa/drivers/platform/msm/ipa/Kbuild",
                   "qcom/opensource/dataipa/drivers/platform/msm/ipa/ipa_v3/Kbuild",
                   "qcom/opensource/dataipa/drivers/platform/msm/ipa/ipa_clients/Kbuild",
                   "qcom/opensource/datarmnet/core/Kbuild"):
        kbp = dodge_mods / rel_kb
        if kbp.exists():
            kt = kbp.read_text(errors="replace")
            if "$(srctree)/$(src)" in kt:
                kbp.write_text(kt.replace("$(srctree)/$(src)", "$(src)"))
                print(f"[overlay] Fixed $(srctree)/$(src) -> $(src) in {rel_kb}")

    # 3b. Fix missing <linux/of.h> in graphics-kernel/governor_msm_adreno_tz.c
    kgsl_gov = dodge_mods / "qcom/opensource/graphics-kernel/governor_msm_adreno_tz.c"
    if kgsl_gov.exists():
        gt = kgsl_gov.read_text(errors="replace")
        if "<linux/of.h>" not in gt:
            kgsl_gov.write_text("#include <linux/of.h>\n" + gt)
            print("[overlay] Added <linux/of.h> to graphics-kernel/governor_msm_adreno_tz.c")

    # 3c. Fix AOSP 6.12.120 1-arg drm_fb_helper_restore_fbdev_mode_unlocked in display-drivers/msm/msm_drv.c
    msm_drv = dodge_mods / "qcom/opensource/display-drivers/msm/msm_drv.c"
    if msm_drv.exists():
        mt = msm_drv.read_text(errors="replace")
        if "LINUX_VERSION_CODE >= KERNEL_VERSION(6, 12, 112)" in mt:
            mt = mt.replace(
                "#if (LINUX_VERSION_CODE >= KERNEL_VERSION(6, 12, 112))",
                "#if 0 /* AOSP android16-6.12-lts 6.12.120 keeps 1-arg drm_fb_helper_restore_fbdev_mode_unlocked */",
            )
            msm_drv.write_text(mt)
            print("[overlay] Fixed 1-arg drm_fb_helper_restore_fbdev_mode_unlocked in display-drivers/msm/msm_drv.c")

    # 3d. Strip OnePlus-only OPLUS_FEATURE_* hooks from display-drivers, audio-kernel, and wlan/platform on Xiaomi dada
    disp_conf = dodge_mods / "qcom/opensource/display-drivers/config/gki_sundisp.conf"
    if disp_conf.exists():
        lines = []
        for l in disp_conf.read_text(errors="replace").splitlines():
            if any(k in l for k in ("OPLUS_FEATURE_", "OPLUS_TRACKPOINT_REPORT")):
                lines.append("# disabled on dada: " + l)
            else:
                lines.append(l)
        disp_conf.write_text("\n".join(lines) + "\n")
        print("[overlay] Disabled OnePlus OPLUS_FEATURE_* exports in display-drivers/config/gki_sundisp.conf")

    disp_h = dodge_mods / "qcom/opensource/display-drivers/config/gki_sundispconf.h"
    if disp_h.exists():
        lines = []
        for l in disp_h.read_text(errors="replace").splitlines():
            if re.match(r"^\s*#define\s+(OPLUS_FEATURE_|OPLUS_TRACKPOINT_REPORT)", l):
                lines.append("// disabled on dada: " + l)
            else:
                lines.append(l)
        disp_h.write_text("\n".join(lines) + "\n")
        print("[overlay] Disabled OnePlus OPLUS_FEATURE_* macros in display-drivers/config/gki_sundispconf.h")

    audio_h = dodge_mods / "qcom/opensource/audio-kernel/config/sunautoconf.h"
    if audio_h.exists():
        lines = []
        for l in audio_h.read_text(errors="replace").splitlines():
            if re.match(r"^\s*#define\s+(CONFIG_AUDIO_EXTEND_DRV|CONFIG_SND_SOC_OPLUS_PA_MANAGER)\b", l):
                lines.append("// disabled on dada: " + l)
            else:
                lines.append(l)
        audio_h.write_text("\n".join(lines) + "\n")
        print("[overlay] Disabled OnePlus audio PA manager/extend_drv in audio-kernel/config/sunautoconf.h")

    wlan_kb = dodge_mods / "qcom/opensource/wlan/platform/Kbuild"
    if wlan_kb.exists():
        wt = wlan_kb.read_text(errors="replace")
        wt = wt.replace("KBUILD_CPPFLAGS += -DOPLUS_FEATURE_WIFI_BDF", "# disabled on dada: OPLUS_FEATURE_WIFI_BDF")
        wt = wt.replace("KBUILD_CPPFLAGS += -DOPLUS_FEATURE_WIFI_MAC", "# disabled on dada: OPLUS_FEATURE_WIFI_MAC")
        wlan_kb.write_text(wt)
        print("[overlay] Disabled OnePlus OPLUS_FEATURE_WIFI_{BDF,MAC} in wlan/platform/Kbuild")

    cnss2_mk = dodge_mods / "qcom/opensource/wlan/platform/cnss2/Makefile"
    if cnss2_mk.exists():
        cm = cnss2_mk.read_text(errors="replace")
        cm = cm.replace("cnss2-y += oplus_wifi.o", "# disabled on dada: cnss2-y += oplus_wifi.o")
        cnss2_mk.write_text(cm)
        print("[overlay] Removed OnePlus oplus_wifi.o from wlan/platform/cnss2/Makefile")

    # Also ensure icnss2/cnss2 don't call OnePlus get_boot_mode/get_project when OPLUS_FEATURE_WIFI_MAC is off
    for rel_wlan in ("qcom/opensource/wlan/platform/cnss2/main.c", "qcom/opensource/wlan/platform/icnss2/main.c"):
        wp = dodge_mods / rel_wlan
        if wp.exists():
            t = wp.read_text(errors="replace")
            orig_t = t
            t = re.sub(r"\(\s*get_boot_mode\(\)\s*!=\s*MSM_BOOT_MODE__WLAN\s*\)\s*&&", "1 &&", t)
            if t != orig_t:
                wp.write_text(t)
                print(f"[overlay] Replaced get_boot_mode() check in {rel_wlan}")

    # Restore standard QCOM wlan/qca_cld/peach_v2/WCNSS_qcom_cfg.ini path on Xiaomi dada (not OPLUS_BUG_STABILITY)
    wlan_misc_h = dodge_mods / "qcom/opensource/wlan/qcacld-3.0/core/hdd/inc/wlan_hdd_misc.h"
    if wlan_misc_h.exists():
        wt = wlan_misc_h.read_text(errors="replace")
        if "#ifndef OPLUS_BUG_STABILITY" in wt:
            wt = wt.replace("#ifndef OPLUS_BUG_STABILITY", "#if 1 /* Xiaomi dada uses standard wlan/qca_cld/<prefix>/WCNSS_qcom_cfg.ini */")
            wlan_misc_h.write_text(wt)
            print("[overlay] Restored standard QCOM WLAN_INI_FILE path in qcacld-3.0/core/hdd/inc/wlan_hdd_misc.h")

    # 4. Fix 6.12 APIs in Xiaomi standalone OOT modules (touch-driver, st, nxp)
    for sub in ("xiaomi/touch-driver", "st/opensource", "nxp/opensource"):
        p = xiaomi_mods / sub
        if p.exists():
            fix_612_apis_in_tree(p)

    # 4b. Targeted 6.12 fixes for xiaomi_touch & synaptics_tcm2
    xt_core = xiaomi_mods / "xiaomi/touch-driver/xiaomi/xiaomi_touch_core.c"
    if xt_core.exists():
        t = xt_core.read_text(errors="replace")
        t = t.replace("netlink_cfg.cb_mutex = NULL;", "/* cb_mutex removed in 6.12 */")
        xt_core.write_text(t)

    syna_spi = xiaomi_mods / "xiaomi/touch-driver/o2/syna_tcm2_platform_spi.c"
    if syna_spi.exists():
        t = syna_spi.read_text(errors="replace")
        t = t.replace("->master", "->controller").replace("SPI_MASTER_HALF_DUPLEX", "SPI_CONTROLLER_HALF_DUPLEX")
        syna_spi.write_text(t)

    syna_xm = xiaomi_mods / "xiaomi/touch-driver/o2/syna_xiaomi_driver.c"
    if syna_xm.exists():
        t = syna_xm.read_text(errors="replace")
        # Always prepend <linux/vmalloc.h> and <linux/spi/spi.h> unconditionally
        # (upstream file only includes spi.h inside #if defined(TOUCH_PLATFORM_XRING)!)
        hdrs = "#include <linux/vmalloc.h>\n#include <linux/spi/spi.h>\n"
        if not t.startswith(hdrs):
            t = hdrs + t
        syna_xm.write_text(t)


def overlay_dada_dts(xiaomi_dts: Path, dodge_dts: Path):
    q_src = xiaomi_dts / "qcom"
    q_dst = dodge_dts / "qcom"
    copied = 0
    for src in q_src.rglob("*"):
        if src.is_dir():
            continue
        rel = src.relative_to(q_src)
        dst = q_dst / rel
        # Copy all dada/xiaomi/o3-42-0d-0a files (overwrite) AND any missing .dtsi/.h includes
        is_dada = any(tok in str(rel) for tok in ("dada", "xiaomi", "o3-42-0d-0a", "o3_42_0d_0a"))
        if is_dada or (src.suffix in (".dtsi", ".h") and not dst.exists()):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied += 1
    print(f"[overlay] Copied {copied} Xiaomi dada DTS/DTSI files into {q_dst}")


def patch_eva_debugfs_names(dodge_mods: Path):
    """Use a non-address ID; %pK renders as zero in restricted contexts."""
    src = dodge_mods / "qcom/opensource/eva-kernel/msm/eva/msm_cvp_debug.c"
    text = src.read_text()
    edits = (
        ("#include <linux/debugfs.h>\n",
         "#include <linux/atomic.h>\n#include <linux/debugfs.h>\n"),
        ("struct dentry *msm_cvp_debugfs_init_inst(struct msm_cvp_inst *inst,\n",
         "static atomic64_t cvp_debugfs_inst_seq = ATOMIC64_INIT(0);\n\n"
         "struct dentry *msm_cvp_debugfs_init_inst(struct msm_cvp_inst *inst,\n"),
        ('\tsnprintf(debugfs_name, MAX_DEBUGFS_NAME, "inst_%pK", inst);\n',
         '\t/* Never use a redacted pointer as a directory key. */\n'
         '\tsnprintf(debugfs_name, sizeof(debugfs_name), "inst_%016llx",\n'
         '\t\t (unsigned long long)atomic64_inc_return(&cvp_debugfs_inst_seq));\n'),
    )
    for old, new in edits:
        if text.count(old) != 1:
            raise RuntimeError(f"EVA debugfs source drift in {src}: {old!r}")
        text = text.replace(old, new, 1)
    src.write_text(text)
    print("[overlay] EVA debugfs uses monotonic, non-address instance IDs")


def patch_soc_zram_cma(dodge_qcom: Path):
    """Match the GKI swap-write allocation flags, without altering reclaim globally."""
    src = dodge_qcom / "drivers/block/zram/zram_drv.c"
    text = src.read_text()
    for old in (
        "handle = zs_malloc(zram->mem_pool, comp_len,\n"
        "\t\t\t\t__GFP_KSWAPD_RECLAIM |\n"
        "\t\t\t\t__GFP_NOWARN |\n"
        "\t\t\t\t__GFP_HIGHMEM |\n"
        "\t\t\t\t__GFP_MOVABLE);",
        "handle = zs_malloc(zram->mem_pool, comp_len,\n"
        "\t\t\t\tGFP_NOIO | __GFP_HIGHMEM |\n"
        "\t\t\t\t__GFP_MOVABLE);",
    ):
        if text.count(old) != 1:
            raise RuntimeError(f"SoC zram write allocation source drift in {src}")
        text = text.replace(old, old.removesuffix(");") + " | __GFP_CMA);", 1)
    src.write_text(text)
    print("[overlay] SoC zram swap-write attempts match GKI CMA eligibility")

    # Strip __GFP_CMA before SLUB allocations in OOT zsmalloc.c (matching GKI mm/zsmalloc.c)
    zs_src = dodge_qcom / "mm/zsmalloc.c"
    if zs_src.exists():
        zst = zs_src.read_text(errors="replace")
        zs_edits = (
            (
                "static unsigned long cache_alloc_handle(struct zs_pool *pool, gfp_t gfp)\n"
                "{\n"
                "\treturn (unsigned long)kmem_cache_alloc(pool->handle_cachep,\n"
                "\t\t\tgfp & ~(__GFP_HIGHMEM|__GFP_MOVABLE));\n"
                "}",
                "static unsigned long cache_alloc_handle(struct zs_pool *pool, gfp_t gfp)\n"
                "{\n"
                "\treturn (unsigned long)kmem_cache_alloc(pool->handle_cachep,\n"
                "\t\t\tgfp & ~(__GFP_HIGHMEM|__GFP_MOVABLE|__GFP_CMA));\n"
                "}",
            ),
            (
                "static struct zspage *cache_alloc_zspage(struct zs_pool *pool, gfp_t flags)\n"
                "{\n"
                "\treturn kmem_cache_zalloc(pool->zspage_cachep,\n"
                "\t\t\tflags & ~(__GFP_HIGHMEM|__GFP_MOVABLE));\n"
                "}",
                "static struct zspage *cache_alloc_zspage(struct zs_pool *pool, gfp_t flags)\n"
                "{\n"
                "\treturn kmem_cache_zalloc(pool->zspage_cachep,\n"
                "\t\t\tflags & ~(__GFP_HIGHMEM|__GFP_MOVABLE|__GFP_CMA));\n"
                "}",
            ),
        )
        for old, new in zs_edits:
            if zst.count(old) != 1:
                raise RuntimeError(f"SoC zsmalloc.c source drift in {zs_src}: {old!r}")
            zst = zst.replace(old, new, 1)
        zs_src.write_text(zst)
        print("[overlay] SoC zsmalloc.c strips __GFP_CMA before SLUB handle/zspage allocs")


def patch_eva_rcu_fget(dodge_mods: Path):
    """Acquire file refcount before reading f_mode and bound RCU retry loop in msm_cvp_fget()."""
    src = dodge_mods / "qcom/opensource/eva-kernel/msm/eva/msm_cvp_buf.c"
    text = src.read_text(errors="replace")
    old = (
        "\trcu_read_lock();\n"
        "loop:\n"
        "#if (LINUX_VERSION_CODE < KERNEL_VERSION(5, 13, 0))\n"
        "\tfile = fcheck_files(files, fd);\n"
        "#else\n"
        "\tfile = files_lookup_fd_raw(files, fd);\n"
        "#endif\n"
        "\tif (file) {\n"
        "\t\t/* File object ref couldn't be taken.\n"
        "\t\t * dup2() atomicity guarantee is the reason\n"
        "\t\t * we loop to catch the new file (or NULL pointer)\n"
        "\t\t */\n"
        "\t\tif (file->f_mode & mask)\n"
        "\t\t\tfile = NULL;\n"
        "\t\telse if (!atomic_long_inc_not_zero(&file->f_count))\n"
        "\t\t\tgoto loop;\n"
        "\t}\n"
        "\trcu_read_unlock();\n"
    )
    new = (
        "\tunsigned int retries = 0;\n\n"
        "\trcu_read_lock();\n"
        "loop:\n"
        "#if (LINUX_VERSION_CODE < KERNEL_VERSION(5, 13, 0))\n"
        "\tfile = fcheck_files(files, fd);\n"
        "#else\n"
        "\tfile = files_lookup_fd_raw(files, fd);\n"
        "#endif\n"
        "\tif (file) {\n"
        "\t\t/* Acquire f_count before dereferencing SLAB_TYPESAFE_BY_RCU file->f_mode. */\n"
        "\t\tif (!atomic_long_inc_not_zero(&file->f_count)) {\n"
        "\t\t\tif (++retries < 1024)\n"
        "\t\t\t\tgoto loop;\n"
        "\t\t\tfile = NULL;\n"
        "\t\t}\n"
        "\t}\n"
        "\trcu_read_unlock();\n"
        "\tif (file && (file->f_mode & mask)) {\n"
        "\t\tfput(file);\n"
        "\t\tfile = NULL;\n"
        "\t}\n"
    )
    if text.count(old) != 1:
        raise RuntimeError(f"EVA msm_cvp_buf.c source drift in {src}")
    text = text.replace(old, new, 1)
    src.write_text(text)
    print("[overlay] Hardened EVA msm_cvp_fget() RCU refcount order & bounded retry loop")


def patch_camera_icp_recovery(xiaomi_mods: Path):
    """Guard ICP FW coredump on SAFEPIL TZ carveout & add plaintext md_kmsg fault/recovery breadcrumbs."""
    cam = xiaomi_mods / "qcom/opensource/camera-kernel"
    if not cam.exists():
        return

    # 1. cam_icp_v2_core.c: gate 8MB MEMREMAP_WC coredump on !rc & opt-in param; log pas_shutdown + WDT bite
    v2_c = cam / "drivers/cam_icp/icp_hw/icp_proc/icp_v2_hw/cam_icp_v2_core.c"
    t = v2_c.read_text(errors="replace")
    v2_edits = (
        (
            "#include <linux/devcoredump.h>\n",
            "#include <linux/devcoredump.h>\n#include <linux/moduleparam.h>\n",
        ),
        (
            "static const struct hfi_ops hfi_icp_v2_ops = {\n",
            "static bool icp_fw_coredump;\n"
            "module_param(icp_fw_coredump, bool, 0644);\n"
            "MODULE_PARM_DESC(icp_fw_coredump, \"Enable 8MB MEMREMAP_WC ICP FW devcoredump on recovery (default 0)\");\n\n"
            "static const struct hfi_ops hfi_icp_v2_ops = {\n",
        ),
        (
            "\tif (core_info->use_sec_pil) {\n"
            "\t\trc = qcom_scm_pas_shutdown(soc_priv->fw_pas_id);\n"
            "\t\tif (fw_dump)\n"
            "\t\t\tcam_icp_v2_fw_coredump(icp_v2_info->soc_info.pdev);\n"
            "\t} else {\n",
            "\tif (core_info->use_sec_pil) {\n"
            "\t\tpr_emerg(\"CAM_ICP_REC: pas_shutdown enter pas_id=%u fw_dump=%d\\n\",\n"
            "\t\t\t soc_priv->fw_pas_id, fw_dump);\n"
            "\t\trc = qcom_scm_pas_shutdown(soc_priv->fw_pas_id);\n"
            "\t\tpr_emerg(\"CAM_ICP_REC: pas_shutdown exit pas_id=%u rc=%d\\n\",\n"
            "\t\t\t soc_priv->fw_pas_id, rc);\n"
            "\t\tif (fw_dump && icp_fw_coredump && !rc)\n"
            "\t\t\tcam_icp_v2_fw_coredump(icp_v2_info->soc_info.pdev);\n"
            "\t\telse if (fw_dump && rc)\n"
            "\t\t\tCAM_ERR(CAM_ICP,\n"
            "\t\t\t\t\"Skipping ICP FW coredump: pas_shutdown failed rc=%d\", rc);\n"
            "\t} else {\n",
        ),
        (
            "\t\tCAM_ERR_RATE_LIMIT(CAM_ICP, \"Fatal: Watchdog Bite from ICP\");\n"
            "\t\trecover = true;\n",
            "\t\tpr_emerg(\"CAM_ICP_REC: icp%u WDT bite irq status=0x%x\\n\",\n"
            "\t\t\t icp_v2_info->soc_info.index, status);\n"
            "\t\tCAM_ERR_RATE_LIMIT(CAM_ICP, \"Fatal: Watchdog Bite from ICP\");\n"
            "\t\trecover = true;\n",
        ),
    )
    for old, new in v2_edits:
        if t.count(old) != 1:
            raise RuntimeError(f"cam_icp_v2_core.c source drift: {old!r}")
        t = t.replace(old, new, 1)
    v2_c.write_text(t)

    # 2. cam_cpastop_hw.c: emit pr_emerg on rare hardware CAMNOC error so default printk=4 captures it
    cpas_c = cam / "drivers/cam_cpas/cpas_top/cam_cpastop_hw.c"
    ct = cpas_c.read_text(errors="replace")
    cpas_old = "\tCAM_ERR(CAM_CPAS, \"%s\", log_buffer);\n"
    cpas_new = (
        "\tpr_emerg(\"CAM_NOC_ERR: %s %s errlog0=0x%x errlog1=0x%x errlog2=0x%x\\n\",\n"
        "\t\t camnoc_slave_err_code[err_code_index],\n"
        "\t\t camnoc_info[camnoc_idx]->camnoc_name,\n"
        "\t\t slave_err->errlog0_low.value,\n"
        "\t\t slave_err->errlog1_low.value,\n"
        "\t\t slave_err->errlog2_low.value);\n"
        "\tCAM_ERR(CAM_CPAS, \"%s\", log_buffer);\n"
    )
    if ct.count(cpas_old) != 1:
        raise RuntimeError("cam_cpastop_hw.c source drift in cam_cpastop_handle_errlogger")
    cpas_c.write_text(ct.replace(cpas_old, cpas_new, 1))

    # 3. cam_icp_hw_mgr.c: emit concise pr_emerg breadcrumbs on rare recovery path ONLY
    mgr_c = cam / "drivers/cam_icp/icp_hw/icp_hw_mgr/cam_icp_hw_mgr.c"
    mt = mgr_c.read_text(errors="replace")
    mgr_edits = (
        (
            "\tatomic_set(&hw_mgr->recovery, 1);\n"
            "\tcam_icp_mgr_dev_get_gdsc_control(hw_mgr);\n",
            "\tatomic_set(&hw_mgr->recovery, 1);\n"
            "\tpr_emerg(\"CAM_ICP_REC: [%s] trigger_recovery enter\\n\", hw_mgr->hw_mgr_name);\n"
            "\tcam_icp_mgr_dev_get_gdsc_control(hw_mgr);\n",
        ),
        (
            "\t/* Shutdown processor */\n"
            "\tif (hw_mgr->icp_booted)\n"
            "\t\tcam_icp_mgr_proc_shutdown(hw_mgr, use_proxy_boot_up, !hw_mgr->hfi_init_done);\n\n"
            "\t/* power on all cores */\n"
            "\trc = cam_icp_mgr_init_all_cores(hw_mgr);\n",
            "\t/* Shutdown processor */\n"
            "\tif (hw_mgr->icp_booted) {\n"
            "\t\tcam_icp_mgr_proc_shutdown(hw_mgr, use_proxy_boot_up, !hw_mgr->hfi_init_done);\n"
            "\t\tpr_emerg(\"CAM_ICP_REC: [%s] proc_shutdown done\\n\", hw_mgr->hw_mgr_name);\n"
            "\t}\n\n"
            "\t/* power on all cores */\n"
            "\trc = cam_icp_mgr_init_all_cores(hw_mgr);\n"
            "\tpr_emerg(\"CAM_ICP_REC: [%s] init_all_cores done rc=%d\\n\", hw_mgr->hw_mgr_name, rc);\n",
        ),
        (
            "\t/* reload and reset ICP */\n"
            "\trc = cam_icp_mgr_proc_boot(hw_mgr, use_proxy_boot_up);\n",
            "\t/* reload and reset ICP */\n"
            "\trc = cam_icp_mgr_proc_boot(hw_mgr, use_proxy_boot_up);\n"
            "\tpr_emerg(\"CAM_ICP_REC: [%s] proc_boot done rc=%d\\n\", hw_mgr->hw_mgr_name, rc);\n",
        ),
        (
            "\tCAM_INFO(CAM_ICP, \"[%s] FW download done successfully\",\n"
            "\t\thw_mgr->hw_mgr_name);\n",
            "\tpr_emerg(\"CAM_ICP_REC: [%s] restart_icp success\\n\", hw_mgr->hw_mgr_name);\n"
            "\tCAM_INFO(CAM_ICP, \"[%s] FW download done successfully\",\n"
            "\t\thw_mgr->hw_mgr_name);\n",
        ),
        (
            "\thw_mgr->dev_pc_flag = of_property_read_bool(np, \"ipe_bps_pc_en\");\n"
            "\thw_mgr->icp_pc_flag = of_property_read_bool(np, \"icp_pc_en\");\n",
            "\thw_mgr->dev_pc_flag = of_property_read_bool(np, \"ipe_bps_pc_en\");\n"
            "\thw_mgr->icp_pc_flag = of_property_read_bool(np, \"icp_pc_en\");\n"
            "\t/* Default OFE interframe PC off on icp1 while active (still 0 mW on close & debugfs-writable)\n"
            "\t * to eliminate OFE pwr_status(5):pwr_ctrl(0) / CAMNOC_NRT 0x114/0x61/0x0 race windows.\n"
            "\t * Keep icp_pc_flag stock (true) so cam_icp_mgr_hw_open() power-collapses icp1 cleanly at idle! */\n"
            "\tif (hw_mgr->hw_cap_mask & BIT(CAM_ICP_DEV_OFE))\n"
            "\t\thw_mgr->dev_pc_flag = false;\n",
        ),
    )
    for old, new in mgr_edits:
        if mt.count(old) != 1:
            raise RuntimeError(f"cam_icp_hw_mgr.c source drift: {old!r}")
        mt = mt.replace(old, new, 1)
    mgr_c.write_text(mt)

    # 4. cam_icp_soc_common.c: report actual applied hardware clock rate to ICP FW via HFI
    #    and skip redundant HFI freq notifications when ICP already runs at the exact same rate.
    soc_c = cam / "drivers/cam_icp/icp_hw/icp_proc/icp_common/cam_icp_soc_common.c"
    st = soc_c.read_text(errors="replace")
    soc_old = (
        "\trc = cam_soc_util_set_src_clk_rate(soc_info, CAM_CLK_SW_CLIENT_IDX, clk_rate, 0);\n"
        "\tif (rc)\n"
        "\t\treturn rc;\n\n"
        "\thfi_send_freq_info(hfi_handle, clk_rate);\n"
    )
    soc_new = (
        "\t{\n"
        "\t\tunsigned long prev_rate = soc_info->applied_src_clk_rates.sw_client;\n\n"
        "\t\trc = cam_soc_util_set_src_clk_rate(soc_info, CAM_CLK_SW_CLIENT_IDX, clk_rate, 0);\n"
        "\t\tif (rc)\n"
        "\t\t\treturn rc;\n\n"
        "\t\tif (soc_info->applied_src_clk_rates.sw_client)\n"
        "\t\t\tclk_rate = soc_info->applied_src_clk_rates.sw_client;\n\n"
        "\t\tif (!prev_rate || prev_rate != (unsigned long)clk_rate)\n"
        "\t\t\thfi_send_freq_info(hfi_handle, clk_rate);\n"
        "\t}\n"
    )
    if st.count(soc_old) != 1:
        raise RuntimeError("cam_icp_soc_common.c source drift in cam_icp_soc_update_clk_rate")
    soc_c.write_text(st.replace(soc_old, soc_new, 1))

    # 5. cam_soc_util.c: default qcom,icp0/1 clk_level_override_high to SVSL1/NOMINAL (600 MHz,
    #    debugfs-writable, matches v9.3 105/105 PASS clk_lvl_control proof), skip redundant dynamic
    #    MMRM/CCF set_rate when already at exact rate, and clear cached rate on clock disable.
    util_c = cam / "drivers/cam_utils/cam_soc_util.c"
    ut = util_c.read_text(errors="replace")
    util_edits = (
        (
            "\tif (strcmp(\"true\", clk_control_debugfs) == 0)\n"
            "\t\tsoc_info->clk_control_enable = true;\n",
            "\tif (strcmp(\"true\", clk_control_debugfs) == 0)\n"
            "\t\tsoc_info->clk_control_enable = true;\n\n"
            "\tif (soc_info->dev_name && strstr(soc_info->dev_name, \"qcom,icp\")) {\n"
            "\t\tif (soc_info->clk_level_valid[CAM_SVSL1_VOTE])\n"
            "\t\t\tsoc_info->clk_level_override_high = CAM_SVSL1_VOTE;\n"
            "\t\telse if (soc_info->clk_level_valid[CAM_NOMINAL_VOTE])\n"
            "\t\t\tsoc_info->clk_level_override_high = CAM_NOMINAL_VOTE;\n"
            "\t}\n",
        ),
        (
            "\trc = cam_soc_util_set_clk_rate(soc_info, clk,\n"
            "\t\tsoc_info->clk_name[src_clk_idx], clk_rate_high,\n"
            "\t\tCAM_IS_BIT_SET(soc_info->shared_clk_mask, src_clk_idx),\n"
            "\t\ttrue, soc_info->clk_id[src_clk_idx],\n"
            "\t\t&soc_info->applied_src_clk_rates.sw_client);\n",
            "\tif (soc_info->dev_name && strstr(soc_info->dev_name, \"qcom,icp\") &&\n"
            "\t\tsoc_info->applied_src_clk_rates.sw_client &&\n"
            "\t\t(soc_info->applied_src_clk_rates.sw_client == clk_rate_high))\n"
            "\t\tgoto end;\n\n"
            "\trc = cam_soc_util_set_clk_rate(soc_info, clk,\n"
            "\t\tsoc_info->clk_name[src_clk_idx], clk_rate_high,\n"
            "\t\tCAM_IS_BIT_SET(soc_info->shared_clk_mask, src_clk_idx),\n"
            "\t\ttrue, soc_info->clk_id[src_clk_idx],\n"
            "\t\t&soc_info->applied_src_clk_rates.sw_client);\n",
        ),
        (
            "\t\tif (disable_clocks)\n"
            "\t\t\tcam_soc_util_clk_disable_default(soc_info, cesta_client_idx);\n",
            "\t\tif (disable_clocks) {\n"
            "\t\t\tcam_soc_util_clk_disable_default(soc_info, cesta_client_idx);\n"
            "\t\t\tsoc_info->applied_src_clk_rates.sw_client = 0;\n"
            "\t\t}\n",
        ),
    )
    for old, new in util_edits:
        if ut.count(old) != 1:
            raise RuntimeError(f"cam_soc_util.c source drift: {old!r}")
        ut = ut.replace(old, new, 1)
    util_c.write_text(ut)

    # 6. cam_cpas_hw.c: active-only (0.000 mW idle!) protection against v9.5 state_synced=1 races:
    #    - Hold cpu_latency_qos (default 200 us, keeping WFI while blocking cluster-pd0/1/2 apps-pc
    #      RPMh SLEEP-TCS flush mid-lens-switch) strictly while streamon_clients > 0.
    #    - Floor active HLOS interconnect IB (default 400 MB/s) whenever ab > 0 (covers
    #      qnm_camnoc_nrt_icp_sf ab=80000 ib=0 and qnm_camnoc_sf ib=0); idle (0,0) untouched.
    #    - Floor active cam_ahb vote (default CAM_SVS_VOTE=4) whenever level > CAM_SUSPEND_VOTE;
    #      idle suspend vote (0) untouched. All 3 knobs are runtime-tunable module_params.
    cpas_hw_c = cam / "drivers/cam_cpas/cam_cpas_hw.c"
    ct = cpas_hw_c.read_text(errors="replace")
    cpas_hw_edits = (
        (
            "#include <linux/pm_opp.h>\n",
            "#include <linux/pm_opp.h>\n#include <linux/pm_qos.h>\n",
        ),
        (
            "static uint cam_min_camnoc_ib_bw;\n"
            "module_param(cam_min_camnoc_ib_bw, uint, 0644);\n",
            "static uint cam_min_camnoc_ib_bw;\n"
            "module_param(cam_min_camnoc_ib_bw, uint, 0644);\n\n"
            "static int cam_active_cpu_qos_us = 200;\n"
            "module_param(cam_active_cpu_qos_us, int, 0644);\n"
            "MODULE_PARM_DESC(cam_active_cpu_qos_us, \"CPU latency QoS (us) held only while CPAS active (-1=off)\");\n\n"
            "static uint cam_min_active_hlos_ib_mbps = 400;\n"
            "module_param(cam_min_active_hlos_ib_mbps, uint, 0644);\n"
            "MODULE_PARM_DESC(cam_min_active_hlos_ib_mbps, \"Active-only HLOS IB floor (MB/s) when ab>0 (0=off)\");\n\n"
            "static uint cam_min_active_ahb_level = CAM_SVS_VOTE;\n"
            "module_param(cam_min_active_ahb_level, uint, 0644);\n"
            "MODULE_PARM_DESC(cam_min_active_ahb_level, \"Active-only cam_ahb floor level when >0 (0=off)\");\n\n"
            "static struct pm_qos_request cam_cpas_cpu_qos;\n"
            "static bool cam_cpas_cpu_qos_init;\n\n"
            "static void cam_cpas_set_active_cpu_qos(bool active)\n"
            "{\n"
            "\tif (active) {\n"
            "\t\tif (!cam_cpas_cpu_qos_init) {\n"
            "\t\t\tcpu_latency_qos_add_request(&cam_cpas_cpu_qos, PM_QOS_DEFAULT_VALUE);\n"
            "\t\t\tcam_cpas_cpu_qos_init = true;\n"
            "\t\t}\n"
            "\t\tif (cam_active_cpu_qos_us >= 0)\n"
            "\t\t\tcpu_latency_qos_update_request(&cam_cpas_cpu_qos, cam_active_cpu_qos_us);\n"
            "\t} else if (cam_cpas_cpu_qos_init) {\n"
            "\t\tcpu_latency_qos_update_request(&cam_cpas_cpu_qos, PM_QOS_DEFAULT_VALUE);\n"
            "\t}\n"
            "}\n",
        ),
        (
            "\tif (level == bus_client->curr_vote_level)\n"
            "\t\tgoto end;\n",
            "\tif ((cam_min_active_ahb_level > CAM_SUSPEND_VOTE) &&\n"
            "\t\t(level > CAM_SUSPEND_VOTE) &&\n"
            "\t\t(level < cam_min_active_ahb_level) &&\n"
            "\t\t(bus_client->common_data.num_usecases > 1)) {\n"
            "\t\tunsigned int max_lvl = bus_client->common_data.num_usecases - 1;\n\n"
            "\t\tlevel = (cam_min_active_ahb_level < max_lvl) ?\n"
            "\t\t\tcam_min_active_ahb_level : max_lvl;\n"
            "\t}\n\n"
            "\tif (level == bus_client->curr_vote_level)\n"
            "\t\tgoto end;\n",
        ),
        (
            "\t\tif ((curr_vote->hlos_vote.ib > 0) &&\n"
            "\t\t\t(curr_vote->hlos_vote.ib < CAM_CPAS_AXI_MIN_MNOC_IB_BW))\n"
            "\t\t\tcurr_vote->hlos_vote.ib = CAM_CPAS_AXI_MIN_MNOC_IB_BW;\n"
            "\t}\n",
            "\t\tif ((curr_vote->hlos_vote.ib > 0) &&\n"
            "\t\t\t(curr_vote->hlos_vote.ib < CAM_CPAS_AXI_MIN_MNOC_IB_BW))\n"
            "\t\t\tcurr_vote->hlos_vote.ib = CAM_CPAS_AXI_MIN_MNOC_IB_BW;\n"
            "\t}\n\n"
            "\tif ((cam_min_active_hlos_ib_mbps > 0) && (curr_vote->hlos_vote.ab > 0)) {\n"
            "\t\tuint64_t active_ib = (uint64_t)cam_min_active_hlos_ib_mbps * 1000000ULL;\n\n"
            "\t\tif (curr_vote->hlos_vote.ib < active_ib)\n"
            "\t\t\tcurr_vote->hlos_vote.ib = active_ib;\n"
            "\t}\n",
        ),
        (
            "\t\trc = cam_cpas_util_apply_default_axi_vote(cpas_hw, true);\n"
            "\t\tif (rc)\n"
            "\t\t\tgoto remove_ahb_vote;\n",
            "\t\tcam_cpas_set_active_cpu_qos(true);\n\n"
            "\t\trc = cam_cpas_util_apply_default_axi_vote(cpas_hw, true);\n"
            "\t\tif (rc)\n"
            "\t\t\tgoto remove_ahb_vote;\n",
        ),
        (
            "remove_ahb_vote:\n"
            "\tremove_ahb.type = CAM_VOTE_ABSOLUTE;\n",
            "remove_ahb_vote:\n"
            "\tif (cpas_core->streamon_clients == 0)\n"
            "\t\tcam_cpas_set_active_cpu_qos(false);\n"
            "\tremove_ahb.type = CAM_VOTE_ABSOLUTE;\n",
        ),
        (
            "\t\tcpas_hw->hw_state = CAM_HW_STATE_POWER_DOWN;\n"
            "\t}\n\n"
            "\tahb_vote.type = CAM_VOTE_ABSOLUTE;\n",
            "\t\tcpas_hw->hw_state = CAM_HW_STATE_POWER_DOWN;\n"
            "\t\tcam_cpas_set_active_cpu_qos(false);\n"
            "\t}\n\n"
            "\tahb_vote.type = CAM_VOTE_ABSOLUTE;\n",
        ),
        (
            "\tif (rc)\n"
            "\t\tgoto done;\n\n"
            "done:\n"
            "\tmutex_unlock(&cpas_core->client_mutex[client_indx]);\n",
            "\tif (rc)\n"
            "\t\tgoto done;\n\n"
            "done:\n"
            "\tif (cpas_core->streamon_clients == 0)\n"
            "\t\tcam_cpas_set_active_cpu_qos(false);\n"
            "\tmutex_unlock(&cpas_core->client_mutex[client_indx]);\n",
        ),
        (
            "\tcam_cpas_remove_sysfs(cpas_hw);\n"
            "\tcam_cpas_util_axi_cleanup(cpas_core, &cpas_hw->soc_info);\n",
            "\tif (cam_cpas_cpu_qos_init) {\n"
            "\t\tcpu_latency_qos_remove_request(&cam_cpas_cpu_qos);\n"
            "\t\tcam_cpas_cpu_qos_init = false;\n"
            "\t}\n"
            "\tcam_cpas_remove_sysfs(cpas_hw);\n"
            "\tcam_cpas_util_axi_cleanup(cpas_core, &cpas_hw->soc_info);\n",
        ),
    )
    for old, new in cpas_hw_edits:
        if ct.count(old) != 1:
            raise RuntimeError(f"cam_cpas_hw.c source drift: {old!r}")
        ct = ct.replace(old, new, 1)
    cpas_hw_c.write_text(ct)
    print("[overlay] Guarded camera-kernel ICP recovery, HFI parity, ICP override & active-only CPAS QoS/ICC/AHB floors")


def patch_qcom_wdt_diag(dodge_qcom: Path):
    """Add runtime-tunable bark/pet module params and plaintext md_kmsg CPU/stack dump on WDT bark."""
    wdt_c = dodge_qcom / "drivers/soc/qcom/qcom_wdt_core.c"
    if wdt_c.exists():
        text = wdt_c.read_text(errors="replace")
        hdr_anchor = "#include <linux/kmsg_dump.h>\n"
        hdr_add = (
            "#include <linux/kmsg_dump.h>\n"
            "#include <linux/sched/signal.h>\n"
            "#include <linux/sched/debug.h>\n"
            "#include <linux/sched/task_stack.h>\n"
            "#include <linux/uaccess.h>\n"
            "#include <linux/stacktrace.h>\n"
            "#include <asm/compiler.h>\n"
        )
        param_anchor = "static struct msm_watchdog_data *wdog_data;\n"
        param_add = (
            "static struct msm_watchdog_data *wdog_data;\n\n"
            "static unsigned int bark_time_ms = QCOM_WATCHDOG_BARK_TIME;\n"
            "module_param(bark_time_ms, uint, 0444);\n"
            "static unsigned int pet_time_ms = QCOM_WATCHDOG_PET_TIME;\n"
            "module_param(pet_time_ms, uint, 0444);\n\n"
            "static bool qcom_wdt_walk_cb(void *arg, unsigned long where)\n"
            "{\n"
            "\tint *cnt = arg;\n"
            "\tif (*cnt >= 12)\n"
            "\t\treturn false;\n"
            "\tpr_emerg(\"  [ctx#%02d] %pSb\\n\", (*cnt)++, (void *)where);\n"
            "\treturn true;\n"
            "}\n\n"
            "static void qcom_wdt_scan_live_fp(struct task_struct *t)\n"
            "{\n"
            "\tunsigned long base = (unsigned long)task_stack_page(t);\n"
            "\tunsigned long end, p, cur, prev_fp, lr, best_fp = 0;\n"
            "\tint best_depth = 0, depth, idx;\n\n"
            "\tif (!base || (base & 0xfffUL))\n"
            "\t\treturn;\n"
            "\tend = base + THREAD_SIZE;\n"
            "\tfor (p = base; p + 16 <= end; p += 16) {\n"
            "\t\tcur = p;\n"
            "\t\tdepth = 0;\n"
            "\t\twhile (cur >= base && cur + 16 <= end && (cur & 0xfUL) == 0 && depth < 24) {\n"
            "\t\t\tprev_fp = 0;\n"
            "\t\t\tlr = 0;\n"
            "\t\t\tif (get_kernel_nofault(prev_fp, (unsigned long *)cur) ||\n"
            "\t\t\t    get_kernel_nofault(lr, (unsigned long *)(cur + 8)))\n"
            "\t\t\t\tbreak;\n"
            "\t\t\tlr = ptrauth_strip_kernel_insn_pac(lr);\n"
            "\t\t\tif ((long)lr >= 0 || (lr & 3UL) || lr == ~0UL)\n"
            "\t\t\t\tbreak;\n"
            "\t\t\tif (prev_fp == 0) {\n"
            "\t\t\t\tdepth++;\n"
            "\t\t\t\tbreak;\n"
            "\t\t\t}\n"
            "\t\t\tif (prev_fp <= cur || prev_fp >= end || (prev_fp & 0xfUL))\n"
            "\t\t\t\tbreak;\n"
            "\t\t\tdepth++;\n"
            "\t\t\tcur = prev_fp;\n"
            "\t\t}\n"
            "\t\tif (depth > best_depth) {\n"
            "\t\t\tbest_depth = depth;\n"
            "\t\t\tbest_fp = p;\n"
            "\t\t}\n"
            "\t}\n"
            "\tif (best_fp && best_depth >= 2) {\n"
            "\t\tcur = best_fp;\n"
            "\t\tidx = 0;\n"
            "\t\tpr_emerg(\"WDT_LIVE_FP cpu=%d pid=%d comm=%s depth=%d stack=%px:\\n\",\n"
            "\t\t\t task_cpu(t), t->pid, t->comm, best_depth, (void *)base);\n"
            "\t\twhile (cur >= base && cur + 16 <= end && (cur & 0xfUL) == 0 && idx < 20) {\n"
            "\t\t\tprev_fp = 0;\n"
            "\t\t\tlr = 0;\n"
            "\t\t\tif (get_kernel_nofault(prev_fp, (unsigned long *)cur) ||\n"
            "\t\t\t    get_kernel_nofault(lr, (unsigned long *)(cur + 8)))\n"
            "\t\t\t\tbreak;\n"
            "\t\t\tlr = ptrauth_strip_kernel_insn_pac(lr);\n"
            "\t\t\tpr_emerg(\"  [fp#%02d] %pSb (0x%lx)\\n\", idx++, (void *)lr, lr);\n"
            "\t\t\tif (!prev_fp || prev_fp <= cur || prev_fp >= end || (prev_fp & 0xfUL))\n"
            "\t\t\t\tbreak;\n"
            "\t\t\tcur = prev_fp;\n"
            "\t\t}\n"
            "\t}\n"
            "}\n\n"
            "static void qcom_wdt_dump_kmsg_diag(struct msm_watchdog_data *wdog_dd)\n"
            "{\n"
            "\tint cpu, scanned = 0, runq_shown = 0;\n"
            "\tstruct task_struct *g, *t;\n\n"
            "\tpr_emerg(\"WDT_BARK: bark_cpu=%d bark_ms=%u pet_ms=%u last_pet=%llu thread_start=%llu timer_fired=%llu now=%llu\\n\",\n"
            "\t\t raw_smp_processor_id(), wdog_dd->bark_time, wdog_dd->pet_time,\n"
            "\t\t wdog_dd->last_pet, wdog_dd->thread_start, wdog_dd->timer_fired, sched_clock());\n"
            "\tfor_each_cpu(cpu, cpu_present_mask) {\n"
            "\t\tpr_emerg(\"WDT_CPU%d: online=%d idle_pc=%d alive=%d ping_start=%llu ping_end=%llu\\n\",\n"
            "\t\t\t cpu, cpu_online(cpu), wdog_dd->cpu_idle_pc_state[cpu],\n"
            "\t\t\t cpumask_test_cpu(cpu, &wdog_dd->alive_mask),\n"
            "\t\t\t wdog_dd->ping_start[cpu], wdog_dd->ping_end[cpu]);\n"
            "\t}\n"
            "\tif (wdog_dd->watchdog_task) {\n"
            "\t\tint cnt = 0;\n"
            "\t\tstruct task_struct *wt = wdog_dd->watchdog_task;\n"
            "\t\tpr_emerg(\"WDT_KTHREAD: cpu=%d on_cpu=%d pid=%d state=0x%x\\n\",\n"
            "\t\t\t task_cpu(wt), READ_ONCE(wt->on_cpu), wt->pid, READ_ONCE(wt->__state));\n"
            "\t\tqcom_wdt_scan_live_fp(wt);\n"
            "\t\tif (wt != current)\n"
            "\t\t\tarch_stack_walk(qcom_wdt_walk_cb, &cnt, wt, NULL);\n"
            "\t}\n"
            "\tfor_each_process_thread(g, t) {\n"
            "\t\tif (++scanned > 16384)\n"
            "\t\t\tbreak;\n"
            "\t\tif (READ_ONCE(t->on_cpu)) {\n"
            "\t\t\tint cnt = 0;\n"
            "\t\t\tpr_emerg(\"WDT_ONCPU: cpu=%d pid=%d comm=%s state=0x%x stack=%px\\n\",\n"
            "\t\t\t\t task_cpu(t), t->pid, t->comm, READ_ONCE(t->__state), task_stack_page(t));\n"
            "\t\t\tif (t != current) {\n"
            "\t\t\t\tqcom_wdt_scan_live_fp(t);\n"
            "\t\t\t\tarch_stack_walk(qcom_wdt_walk_cb, &cnt, t, NULL);\n"
            "\t\t\t}\n"
            "\t\t} else if (READ_ONCE(t->__state) == 0 && runq_shown < 16) {\n"
            "\t\t\trunq_shown++;\n"
            "\t\t\tpr_emerg(\"WDT_RUNQ: cpu=%d pid=%d comm=%s\\n\",\n"
            "\t\t\t\t task_cpu(t), t->pid, t->comm);\n"
            "\t\t}\n"
            "\t}\n"
            "\tdump_stack();\n"
            "}\n"
        )
        bark_anchor = "\tmd_dump_process();\n\tqcom_wdt_trigger_bite();\n"
        bark_add = "\tqcom_wdt_dump_kmsg_diag(wdog_dd);\n\tmd_dump_process();\n\tqcom_wdt_trigger_bite();\n"
        init_anchor = '\tdev_info(wdog_dd->dev, "QCOM Apps Watchdog Initialized\\n");\n'
        init_add = (
            '\tdev_info(wdog_dd->dev, "QCOM Apps Watchdog Initialized (bark=%u ms, pet=%u ms, ipi_ping=%d)\\n",\n'
            '\t\t wdog_dd->bark_time, wdog_dd->pet_time, wdog_dd->do_ipi_ping);\n'
        )
        pdata_anchor = "\tpdata->bark_time = QCOM_WATCHDOG_BARK_TIME;\n\tpdata->pet_time = QCOM_WATCHDOG_PET_TIME;\n"
        pdata_add = (
            "\tpdata->bark_time = bark_time_ms ? bark_time_ms : QCOM_WATCHDOG_BARK_TIME;\n"
            "\tpdata->pet_time = pet_time_ms ? pet_time_ms : QCOM_WATCHDOG_PET_TIME;\n"
        )
        for old, new in (
            (hdr_anchor, hdr_add),
            (param_anchor, param_add),
            (bark_anchor, bark_add),
            (init_anchor, init_add),
            (pdata_anchor, pdata_add),
        ):
            if text.count(old) != 1:
                raise RuntimeError(f"qcom_wdt_core.c source drift: {old!r}")
            text = text.replace(old, new, 1)
        wdt_c.write_text(text)
        print("[overlay] Patched qcom_wdt_core.c with tunable bark/pet params & plaintext md_kmsg bark dump")

    gh_c = dodge_qcom / "drivers/soc/qcom/gh_virt_wdt.c"
    if gh_c.exists():
        gt = gh_c.read_text(errors="replace")
        old_en = (
            "\tres = gh_wdt_call(VIRT_WDT_CONTROL, 3, 0, 0);\n"
            "\thret = res.a0;\n"
            "\tret = gh_remap_error(hret);\n"
            "\tif (hret) {\n"
            "\t\tdev_err(wdog_dd->dev, \"failed enabling vWDOG, hret = %d ret = %d\\n\",\n"
            "\t\t\thret, ret);\n"
            "\t}\n"
        )
        new_en = (
            "\tres = gh_wdt_call(VIRT_WDT_STATUS, 0, 0, 0);\n"
            "\tif (!res.a0 && (res.a1 & 1)) {\n"
            "\t\tdev_info(wdog_dd->dev, \"vWDOG already enabled by HYP (ctl=%lu elapsed=%lu), adopting\\n\",\n"
            "\t\t\t res.a1, res.a2);\n"
            "\t\treturn 0;\n"
            "\t}\n"
            "\tres = gh_wdt_call(VIRT_WDT_CONTROL, 3, 0, 0);\n"
            "\thret = res.a0;\n"
            "\tret = gh_remap_error(hret);\n"
            "\tif (hret) {\n"
            "\t\tdev_err(wdog_dd->dev, \"failed enabling vWDOG, hret = %d ret = %d\\n\",\n"
            "\t\t\thret, ret);\n"
            "\t}\n"
        )
        if gt.count(old_en) != 1:
            raise RuntimeError("gh_virt_wdt.c source drift in gh_enable_wdt")
        gt = gt.replace(old_en, new_en, 1)
        gh_c.write_text(gt)
        print("[overlay] Patched gh_virt_wdt.c to adopt pre-enabled HYP vWDOG cleanly")


def patch_sm8750_soc_stability(dodge_qcom: Path, dodge_mods: Path):
    """Restore Xiaomi 15 (dada) 6.6.163 hardware-register, clock, GDSC, RPMh, SCM & Synx parity."""

    def apply_edits(path: Path, edits: tuple[tuple[str, str], ...], label: str):
        text = path.read_text(errors="replace")
        for old, new in edits:
            cnt = text.count(old)
            if cnt != 1:
                raise RuntimeError(f"{label} source drift in {path} (count={cnt}): {old!r}")
            text = text.replace(old, new, 1)
        path.write_text(text)
        print(f"[overlay] {label}")

    # 1. evacc-sun.c: restore MVS0C_CFG3 (0x8040) & MVS0_CFG3 (0x8074) 0x1f<<21 delay-accu + mem redundancy
    apply_edits(
        dodge_qcom / "drivers/clk/qcom/evacc-sun.c",
        (
            (
                "static int eva_cc_sun_probe(struct platform_device *pdev)\n"
                "{\n"
                "\tstruct regmap *regmap;\n",
                "static int eva_cc_sun_probe(struct platform_device *pdev)\n"
                "{\n"
                "\tunsigned int dly_accu_mask = 0x1f << 21;\n"
                "\tstruct regmap *regmap;\n",
            ),
            (
                "\tclk_taycan_elu_pll_configure(&eva_cc_pll0, regmap, &eva_cc_pll0_config);\n\n"
                "\tret = eva_cc_sun_fixup(pdev, regmap);\n",
                "\tclk_taycan_elu_pll_configure(&eva_cc_pll0, regmap, &eva_cc_pll0_config);\n\n"
                "\t/*\n"
                "\t * Maximize ctl data download delay and enable memory redundancy:\n"
                "\t * MVS0C_CFG3 (0x8040) and MVS0_CFG3 (0x8074)\n"
                "\t */\n"
                "\tregmap_update_bits(regmap, 0x8040, dly_accu_mask, dly_accu_mask);\n"
                "\tregmap_update_bits(regmap, 0x8074, dly_accu_mask, dly_accu_mask);\n\n"
                "\tret = eva_cc_sun_fixup(pdev, regmap);\n",
            ),
        ),
        "Restored evacc-sun.c MVS0C_CFG3/MVS0_CFG3 0x1f<<21 delay-accu & mem redundancy",
    )

    # 2. videocc-sun.c: restore full 0x1f<<21 mask (bit 25 memory redundancy)
    apply_edits(
        dodge_qcom / "drivers/clk/qcom/videocc-sun.c",
        (
            (
                "\tunsigned int dly_accu_mask = 0xf << 21;\n",
                "\tunsigned int dly_accu_mask = 0x1f << 21;\n",
            ),
        ),
        "Restored videocc-sun.c dly_accu_mask 0x1f<<21 (bit 25 mem redundancy)",
    )

    # 3. clk-rcg2.c: match Xiaomi 6.6 enable_safe_config (!clk_hw_is_prepared) on all 27 camcc-sun RCGs
    apply_edits(
        dodge_qcom / "drivers/clk/qcom/clk-rcg2.c",
        (
            (
                "\tif (rcg->enable_safe_config && (!rcg->is_enabled\n"
                "\t    || !clk_hw_is_enabled(hw)) && !src) {\n",
                "\tif (rcg->enable_safe_config && (!clk_hw_is_prepared(hw)\n"
                "\t    || !clk_hw_is_enabled(hw)) && !src) {\n",
            ),
            (
                "\tif (rcg->enable_safe_config && !rcg->is_enabled) {\n"
                "\t\trcg->current_freq = rate;\n"
                "\t\treturn 0;\n"
                "\t}\n",
                "\tif (rcg->enable_safe_config && !clk_hw_is_prepared(hw)) {\n"
                "\t\trcg->current_freq = rate;\n"
                "\t\treturn 0;\n"
                "\t}\n",
            ),
        ),
        "Restored clk-rcg2.c enable_safe_config !clk_hw_is_prepared(hw) parity",
    )

    # 4. gdsc-regulator.c & gdsc.c: restore RETAIN_FF_ENABLE before HW_CTRL & on already-enabled probe
    apply_edits(
        dodge_qcom / "drivers/clk/qcom/gdsc-regulator.c",
        (
            (
                "\tsc->is_gdsc_enabled = !(regval & mask);\n\n"
                "\treturn 0;\n"
                "}\n\n"
                "static int gdsc_is_enabled(struct regulator_dev *rdev)\n",
                "\tsc->is_gdsc_enabled = !(regval & mask);\n\n"
                "\tif (sc->is_gdsc_enabled && sc->retain_ff_enable)\n"
                "\t\tregmap_update_bits(sc->regmap, REG_OFFSET,\n"
                "\t\t\tRETAIN_FF_ENABLE_MASK, RETAIN_FF_ENABLE_MASK);\n\n"
                "\treturn 0;\n"
                "}\n\n"
                "static int gdsc_is_enabled(struct regulator_dev *rdev)\n",
            ),
        ),
        "Restored gdsc-regulator.c RETAIN_FF_ENABLE on already-enabled GDSC probe",
    )

    apply_edits(
        dodge_qcom / "drivers/clk/qcom/gdsc.c",
        (
            (
                "\t/* Turn on HW trigger mode if supported */\n"
                "\tif (sc->flags & HW_CTRL) {\n"
                "\t\tret = gdsc_hwctrl(sc, true);\n"
                "\t\tif (ret)\n"
                "\t\t\treturn ret;\n"
                "\t\t/*\n"
                "\t\t * Wait for the GDSC to go through a power down and\n"
                "\t\t * up cycle.  In case a firmware ends up polling status\n"
                "\t\t * bits for the gdsc, it might read an 'on' status before\n"
                "\t\t * the GDSC can finish the power cycle.\n"
                "\t\t * We wait 1us before returning to ensure the firmware\n"
                "\t\t * can't immediately poll the status bits.\n"
                "\t\t */\n"
                "\t\tudelay(1);\n"
                "\t}\n\n"
                "\tif (sc->flags & RETAIN_FF_ENABLE)\n"
                "\t\tgdsc_retain_ff_on(sc);\n",
                "\tif (sc->flags & RETAIN_FF_ENABLE)\n"
                "\t\tgdsc_retain_ff_on(sc);\n\n"
                "\t/* Turn on HW trigger mode if supported */\n"
                "\tif (sc->flags & HW_CTRL) {\n"
                "\t\tret = gdsc_hwctrl(sc, true);\n"
                "\t\tif (ret)\n"
                "\t\t\treturn ret;\n"
                "\t\tudelay(1);\n"
                "\t}\n",
            ),
            (
                "\t\t/* Turn on HW trigger mode if supported */\n"
                "\t\tif (sc->flags & HW_CTRL) {\n"
                "\t\t\tret = gdsc_hwctrl(sc, true);\n"
                "\t\t\tif (ret < 0)\n"
                "\t\t\t\tgoto err_disable_supply;\n"
                "\t\t}\n\n"
                "\t\t/*\n"
                "\t\t * Make sure the retain bit is set if the GDSC is already on,\n"
                "\t\t * otherwise we end up turning off the GDSC and destroying all\n"
                "\t\t * the register contents that we thought we were saving.\n"
                "\t\t */\n"
                "\t\tif (sc->flags & RETAIN_FF_ENABLE)\n"
                "\t\t\tgdsc_retain_ff_on(sc);\n",
                "\t\t/*\n"
                "\t\t * Make sure the retain bit is set before HW_CTRL is enabled,\n"
                "\t\t * otherwise HW collapse destroys register contents.\n"
                "\t\t */\n"
                "\t\tif (sc->flags & RETAIN_FF_ENABLE)\n"
                "\t\t\tgdsc_retain_ff_on(sc);\n\n"
                "\t\t/* Turn on HW trigger mode if supported */\n"
                "\t\tif (sc->flags & HW_CTRL) {\n"
                "\t\t\tret = gdsc_hwctrl(sc, true);\n"
                "\t\t\tif (ret < 0)\n"
                "\t\t\t\tgoto err_disable_supply;\n"
                "\t\t}\n",
            ),
        ),
        "Restored gdsc.c RETAIN_FF_ENABLE ordering before HW_CTRL",
    )

    # 5. rpmh-rsc.c: restore VREG_ADDR (addr & ~0xF) in-flight VREG collision check
    apply_edits(
        dodge_qcom / "drivers/soc/qcom/rpmh-rsc.c",
        (
            (
                "#define ACCL_TYPE(addr)\t\t\t((addr >> 16) & 0xF)\n",
                "#define ACCL_TYPE(addr)\t\t\t((addr >> 16) & 0xF)\n"
                "#define VREG_ADDR(addr)\t\t\t((addr) & ~0xFU)\n"
                "#define HW_ACCL_VREG\t\t\t0x4\n",
            ),
            (
                "\t\tfor_each_set_bit(j, &curr_enabled, tcs->ncpt) {\n"
                "\t\t\taddr = read_tcs_cmd(drv, drv->regs[RSC_DRV_CMD_ADDR], i, j);\n"
                "\t\t\tfor (k = 0; k < msg->num_cmds; k++) {\n"
                "\t\t\t\tif (cmd_db_match_resource_addr(msg->cmds[k].addr, addr))\n"
                "\t\t\t\t\treturn -EBUSY;\n"
                "\t\t\t}\n"
                "\t\t}\n",
                "\t\tfor_each_set_bit(j, &curr_enabled, tcs->ncpt) {\n"
                "\t\t\taddr = read_tcs_cmd(drv, drv->regs[RSC_DRV_CMD_ADDR], i, j);\n"
                "\t\t\tfor (k = 0; k < msg->num_cmds; k++) {\n"
                "\t\t\t\tif (ACCL_TYPE(msg->cmds[k].addr) == HW_ACCL_VREG &&\n"
                "\t\t\t\t    VREG_ADDR(addr) == VREG_ADDR(msg->cmds[k].addr))\n"
                "\t\t\t\t\treturn -EBUSY;\n"
                "\t\t\t\tif (cmd_db_match_resource_addr(msg->cmds[k].addr, addr))\n"
                "\t\t\t\t\treturn -EBUSY;\n"
                "\t\t\t}\n"
                "\t\t}\n",
            ),
        ),
        "Restored rpmh-rsc.c VREG_ADDR in-flight VREG serialization check",
    )

    # 6. rpmh-regulator.c: restore Xiaomi 6.6 pmic5-ldo framework_mode map (RET->STANDBY, LPM->IDLE, HPM->FAST)
    apply_edits(
        dodge_qcom / "drivers/regulator/rpmh-regulator.c",
        (
            (
                "static const struct rpmh_regulator_mode\n"
                "rpmh_regulator_mode_map_pmic5_ldo[RPMH_REGULATOR_MODE_COUNT] = {\n"
                "\t[RPMH_REGULATOR_MODE_PASS] = {\n"
                "\t\t.pmic_mode = RPMH_REGULATOR_MODE_PMIC5_LDO_BYPASS,\n"
                "\t\t.framework_mode = REGULATOR_MODE_STANDBY,\n"
                "\t},\n"
                "\t[RPMH_REGULATOR_MODE_RET] = {\n"
                "\t\t.pmic_mode = RPMH_REGULATOR_MODE_PMIC5_LDO_RM,\n"
                "\t\t.framework_mode = REGULATOR_MODE_IDLE,\n"
                "\t},\n"
                "\t[RPMH_REGULATOR_MODE_LPM] = {\n"
                "\t\t.pmic_mode = RPMH_REGULATOR_MODE_PMIC5_LDO_LPM,\n"
                "\t\t.framework_mode = REGULATOR_MODE_NORMAL,\n"
                "\t},\n"
                "\t[RPMH_REGULATOR_MODE_HPM] = {\n"
                "\t\t.pmic_mode = RPMH_REGULATOR_MODE_PMIC5_LDO_HPM,\n"
                "\t\t.framework_mode = REGULATOR_MODE_FAST,\n"
                "\t},\n"
                "};\n",
                "static const struct rpmh_regulator_mode\n"
                "rpmh_regulator_mode_map_pmic5_ldo[RPMH_REGULATOR_MODE_COUNT] = {\n"
                "\t[RPMH_REGULATOR_MODE_RET] = {\n"
                "\t\t.pmic_mode = RPMH_REGULATOR_MODE_PMIC5_LDO_RM,\n"
                "\t\t.framework_mode = REGULATOR_MODE_STANDBY,\n"
                "\t},\n"
                "\t[RPMH_REGULATOR_MODE_LPM] = {\n"
                "\t\t.pmic_mode = RPMH_REGULATOR_MODE_PMIC5_LDO_LPM,\n"
                "\t\t.framework_mode = REGULATOR_MODE_IDLE,\n"
                "\t},\n"
                "\t[RPMH_REGULATOR_MODE_HPM] = {\n"
                "\t\t.pmic_mode = RPMH_REGULATOR_MODE_PMIC5_LDO_HPM,\n"
                "\t\t.framework_mode = REGULATOR_MODE_FAST,\n"
                "\t},\n"
                "};\n",
            ),
        ),
        "Restored rpmh-regulator.c pmic5-ldo framework_mode map (Xiaomi 6.6 parity: RET->STANDBY, LPM->IDLE, HPM->FAST)",
    )

    # 7. qcom_scm-smc.c & qcom_scm.c: fix unguarded TASK_KILLABLE premature TZ WAITQ_RESUME & enlarge tzmem pool
    apply_edits(
        dodge_qcom / "drivers/firmware/qcom/qcom_scm-smc.c",
        (
            (
                "\t\t\tif (res->a0 == QCOM_SCM_WAITQ_SLEEP) {\n"
                "\t\t\t\ttrace_scm_waitq_sleep(wq_ctx, smc_call_ctx);\n"
                "\t\t\t\twait_for_completion_state(wq, TASK_IDLE | TASK_FREEZABLE\n"
                "\t\t\t\t\t\t\t| TASK_KILLABLE);\n"
                "\t\t\t\ttrace_scm_waitq_resume(smc_call_ctx);\n",
                "\t\t\tif (res->a0 == QCOM_SCM_WAITQ_SLEEP) {\n"
                "\t\t\t\ttrace_scm_waitq_sleep(wq_ctx, smc_call_ctx);\n"
                "\t\t\t\t/* Never wake prematurely on SIGKILL and issue out-of-order WAITQ_RESUME to TZ. */\n"
                "\t\t\t\twait_for_completion(wq);\n"
                "\t\t\t\ttrace_scm_waitq_resume(smc_call_ctx);\n",
            ),
        ),
        "Fixed qcom_scm-smc.c unguarded TASK_KILLABLE wait_for_completion in QCOM_SCM_WAITQ_SLEEP",
    )

    apply_edits(
        dodge_qcom / "drivers/firmware/qcom/qcom_scm.c",
        (
            (
                "\telse\n"
                "\t\tpool_config.initial_size = SZ_512K;\n",
                "\telse\n"
                "\t\tpool_config.initial_size = SZ_2M;\n",
            ),
        ),
        "Raised qcom_scm.c static tzmem pool SZ_512K -> SZ_2M to avoid runtime fallback",
    )

    # 8. synx.c: restore Xiaomi 6.6 num_objs bounds check, fence NULL init & copy_to_user error release
    apply_edits(
        dodge_mods / "qcom/opensource/synx-kernel/msm/synx/synx.c",
        (
            (
                "\tif (copy_from_user(&arr_info,\n"
                "\t\t\tu64_to_user_ptr(k_ioctl->ioctl_ptr),\n"
                "\t\t\tk_ioctl->size))\n"
                "\t\treturn -EFAULT;\n\n"
                "\tarr = kcalloc(arr_info.num_objs,\n",
                "\tif (copy_from_user(&arr_info,\n"
                "\t\t\tu64_to_user_ptr(k_ioctl->ioctl_ptr),\n"
                "\t\t\tk_ioctl->size))\n"
                "\t\treturn -EFAULT;\n\n"
                "\tif (arr_info.num_objs == 0 || arr_info.num_objs >= SYNX_MAX_OBJS) {\n"
                "\t\tdprintk(SYNX_ERR, \"invalid num_objs %u\\n\", arr_info.num_objs);\n"
                "\t\treturn -SYNX_INVALID;\n"
                "\t}\n\n"
                "\tarr = kcalloc(arr_info.num_objs,\n",
            ),
            (
                "\t\tparams.indv.flags = arr[idx].flags;\n\n"
                "\t\tif (arr[idx].flags & SYNX_IMPORT_DMA_FENCE)\n",
                "\t\tparams.indv.flags = arr[idx].flags;\n"
                "\t\tparams.indv.fence = NULL;\n\n"
                "\t\tif (arr[idx].flags & SYNX_IMPORT_DMA_FENCE)\n",
            ),
            (
                "\t\tif (copy_to_user(u64_to_user_ptr(arr_info.list),\n"
                "\t\t\tarr,\n"
                "\t\t\tsizeof(*arr) * arr_info.num_objs)) {\n"
                "\t\t\trc = -EFAULT;\n"
                "\t\t\tgoto fail;\n"
                "\t\t}\n",
                "\t\tif (copy_to_user(u64_to_user_ptr(arr_info.list),\n"
                "\t\t\tarr,\n"
                "\t\t\tsizeof(*arr) * arr_info.num_objs)) {\n"
                "\t\t\trc = -EFAULT;\n"
                "\t\t\twhile (idx > 0)\n"
                "\t\t\t\tsynx_release(session,\n"
                "\t\t\t\t\tarr[--idx].new_synx_obj);\n"
                "\t\t\tgoto fail;\n"
                "\t\t}\n",
            ),
        ),
        "Restored synx.c num_objs bounds check, fence NULL init & copy_to_user error release",
    )

    # 9. qcom-iommu-util.h / qcom-iommu-util.c / arm-smmu.c:
    #    Restore Xiaomi 6.6 qcom,iommu-dma-addr-pool reserved-region generation so
    #    ipa_smmu_uc / ipa_smmu_ap stay strictly within [0x20000000, 0x40000000)
    #    instead of allocating 36-bit IOVAs (0xf_ffffe000) that (u32)cmd.phys_base
    #    in ipa3_uc_setup_event_ring truncates to unmapped 0x00000000ffffe000 ->
    #    arm-smmu CB#8 translation fault -> kernel BUG at arm-smmu.c:1021 on Wi-Fi connect.
    apply_edits(
        dodge_qcom / "include/linux/qcom-iommu-util.h",
        (
            (
                "struct device_node *qcom_iommu_group_parse_phandle(struct device *dev);\n"
                "int qcom_iommu_get_fast_iova_range(struct device *dev,\n",
                "struct device_node *qcom_iommu_group_parse_phandle(struct device *dev);\n"
                "int qcom_iommu_generate_dma_regions(struct device *dev,\n"
                "\t\t\t\t    struct list_head *head);\n"
                "void qcom_iommu_generate_resv_regions(struct device *dev,\n"
                "\t\t\t\t      struct list_head *list);\n"
                "int qcom_iommu_get_fast_iova_range(struct device *dev,\n",
            ),
        ),
        "Restored qcom_iommu_generate_{dma,resv}_regions declarations in qcom-iommu-util.h",
    )

    apply_edits(
        dodge_qcom / "drivers/iommu/qcom-iommu-util.c",
        (
            (
                "\treturn 0;\n"
                "}\n\n"
                "void qcom_iommu_get_resv_regions(struct device *dev, struct list_head *list)\n",
                "\treturn 0;\n"
                "}\n\n"
                "static bool check_overlap(struct iommu_resv_region *region, u64 start, u64 end)\n"
                "{\n"
                "\tu64 region_end = region->start + region->length - 1;\n\n"
                "\treturn end >= region->start && start <= region_end;\n"
                "}\n\n"
                "static int insert_range(const __be32 *p, int naddr, int nsize, void *arg)\n"
                "{\n"
                "\tstruct list_head *head = arg;\n"
                "\tstruct iommu_resv_region *region, *new;\n"
                "\tu64 start = of_read_number(p, naddr);\n"
                "\tu64 end = start + of_read_number(p + naddr, nsize) - 1;\n\n"
                "\tlist_for_each_entry(region, head, list) {\n"
                "\t\tif (check_overlap(region, start, end))\n"
                "\t\t\treturn -EINVAL;\n\n"
                "\t\tif (start < region->start)\n"
                "\t\t\tbreak;\n"
                "\t}\n\n"
                "\tnew = iommu_alloc_resv_region(start, end - start + 1,\n"
                "\t\t\t\t\t0, IOMMU_RESV_RESERVED, GFP_KERNEL);\n"
                "\tif (!new)\n"
                "\t\treturn -ENOMEM;\n"
                "\tlist_add_tail(&new->list, &region->list);\n"
                "\treturn 0;\n"
                "}\n\n"
                "int qcom_iommu_generate_dma_regions(struct device *dev,\n"
                "\t\tstruct list_head *head)\n"
                "{\n"
                "\tstruct qcom_iommu_range_prop_cb_data insert_range_cb_data = {\n"
                "\t\t.range_prop_entry_cb_fn = insert_range,\n"
                "\t\t.arg = head,\n"
                "\t};\n\n"
                "\treturn of_property_walk_each_entry(dev, \"qcom,iommu-dma-addr-pool\",\n"
                "\t\t\t\t\t   &insert_range_cb_data);\n"
                "}\n"
                "EXPORT_SYMBOL(qcom_iommu_generate_dma_regions);\n\n"
                "static int invert_regions(struct list_head *head, struct list_head *inverted)\n"
                "{\n"
                "\tstruct iommu_resv_region *prev, *curr, *new;\n"
                "\tphys_addr_t rsv_start;\n"
                "\tsize_t rsv_size;\n"
                "\tint ret = 0;\n\n"
                "\tif (list_empty(head))\n"
                "\t\treturn -EINVAL;\n\n"
                "\tprev = NULL;\n"
                "\tlist_for_each_entry(curr, head, list) {\n"
                "\t\tif (!prev)\n"
                "\t\t\tgoto next;\n\n"
                "\t\trsv_start = prev->start + prev->length;\n"
                "\t\trsv_size = curr->start - rsv_start;\n"
                "\t\tif (!rsv_size)\n"
                "\t\t\tgoto next;\n\n"
                "\t\tnew = iommu_alloc_resv_region(rsv_start, rsv_size,\n"
                "\t\t\t\t\t\t0, IOMMU_RESV_RESERVED, GFP_KERNEL);\n"
                "\t\tif (!new) {\n"
                "\t\t\tret = -ENOMEM;\n"
                "\t\t\tgoto out_err;\n"
                "\t\t}\n"
                "\t\tlist_add_tail(&new->list, inverted);\n"
                "next:\n"
                "\t\tprev = curr;\n"
                "\t}\n\n"
                "\tcurr = list_first_entry(head, struct iommu_resv_region, list);\n"
                "\trsv_start = 0;\n"
                "\trsv_size = curr->start;\n"
                "\tif (rsv_size) {\n"
                "\t\tnew = iommu_alloc_resv_region(rsv_start, rsv_size,\n"
                "\t\t\t\t\t\t0, IOMMU_RESV_RESERVED, GFP_KERNEL);\n"
                "\t\tif (!new) {\n"
                "\t\t\tret = -ENOMEM;\n"
                "\t\t\tgoto out_err;\n"
                "\t\t}\n"
                "\t\tlist_add(&new->list, inverted);\n"
                "\t}\n\n"
                "\trsv_start = prev->start + prev->length;\n"
                "\trsv_size = -rsv_start;\n\n"
                "\tif (rsv_size && (U64_MAX - prev->start > prev->length)) {\n"
                "\t\tnew = iommu_alloc_resv_region(rsv_start, rsv_size,\n"
                "\t\t\t\t\t\t0, IOMMU_RESV_RESERVED, GFP_KERNEL);\n"
                "\t\tif (!new) {\n"
                "\t\t\tret = -ENOMEM;\n"
                "\t\t\tgoto out_err;\n"
                "\t\t}\n"
                "\t\tlist_add_tail(&new->list, inverted);\n"
                "\t}\n\n"
                "\treturn 0;\n\n"
                "out_err:\n"
                "\tlist_for_each_entry_safe(curr, prev, inverted, list)\n"
                "\t\tkfree(curr);\n"
                "\treturn ret;\n"
                "}\n\n"
                "void qcom_iommu_generate_resv_regions(struct device *dev,\n"
                "\t\t\t\t      struct list_head *head)\n"
                "{\n"
                "\tstruct iommu_resv_region *region;\n"
                "\tLIST_HEAD(dma_regions);\n"
                "\tLIST_HEAD(resv_regions);\n"
                "\tint ret;\n\n"
                "\tret = qcom_iommu_generate_dma_regions(dev, &dma_regions);\n"
                "\tif (ret)\n"
                "\t\treturn;\n\n"
                "\tret = invert_regions(&dma_regions, &resv_regions);\n"
                "\tiommu_put_resv_regions(dev, &dma_regions);\n"
                "\tif (ret)\n"
                "\t\treturn;\n\n"
                "\tlist_for_each_entry(region, &resv_regions, list) {\n"
                "\t\tdev_dbg(dev, \"Reserved region %llx-%llx\\n\",\n"
                "\t\t\t(u64)region->start,\n"
                "\t\t\t(u64)(region->start + region->length - 1));\n"
                "\t}\n\n"
                "\tlist_splice(&resv_regions, head);\n"
                "}\n"
                "EXPORT_SYMBOL(qcom_iommu_generate_resv_regions);\n\n"
                "void qcom_iommu_get_resv_regions(struct device *dev, struct list_head *list)\n",
            ),
            (
                "\t/*\n"
                "\t * Legacy property - should be removed post kernel version 6.6.\n"
                "\t */\n"
                "\tif (of_property_present(np, \"qcom,iommu-dma-addr-pool\")) {\n"
                "\t\tWARN(1, \"qcom,iommu-dma-addr-pool is deprecated. Switch to using iommu-addresses.\");\n"
                "\t\treturn -EINVAL;\n"
                "\t}\n\n"
                "\tret = get_iova_range_from_iommu_addresses(dev, &dma_range,\n"
                "\t\t\t\t\t\t  fastmap_max_iova);\n"
                "\tif (ret && ret != -ENODEV) {\n"
                "\t\tdev_err(dev, \"Parsing iommu-addresses into set failed with %d\\n\", ret);\n"
                "\t\treturn ret;\n"
                "\t} else if (ret) {\n"
                "\t\tdma_range.base = 0;\n"
                "\t\tdma_range.end = fastmap_max_iova;\n"
                "\t}\n",
                "\t/*\n"
                "\t * Support Xiaomi 6.6 DT qcom,iommu-dma-addr-pool alongside iommu-addresses.\n"
                "\t */\n"
                "\tret = of_property_walk_each_entry(dev, \"qcom,iommu-dma-addr-pool\",\n"
                "\t\t\t\t\t  &get_addr_range_cb_data);\n"
                "\tif (ret && ret != -ENODEV) {\n"
                "\t\tdev_err(dev, \"Parsing qcom,iommu-dma-addr-pool failed\\n\");\n"
                "\t\treturn ret;\n"
                "\t}\n"
                "\tif (ret) {\n"
                "\t\tret = get_iova_range_from_iommu_addresses(dev, &dma_range,\n"
                "\t\t\t\t\t\t\t  fastmap_max_iova);\n"
                "\t\tif (ret && ret != -ENODEV) {\n"
                "\t\t\tdev_err(dev, \"Parsing iommu-addresses into set failed with %d\\n\", ret);\n"
                "\t\t\treturn ret;\n"
                "\t\t} else if (ret) {\n"
                "\t\t\tdma_range.base = 0;\n"
                "\t\t\tdma_range.end = fastmap_max_iova;\n"
                "\t\t}\n"
                "\t}\n",
            ),
        ),
        "Restored qcom-iommu-util.c qcom,iommu-dma-addr-pool reserved-region & fastmap support",
    )

    apply_edits(
        dodge_qcom / "drivers/iommu/arm/arm-smmu/arm-smmu.c",
        (
            (
                "static void arm_smmu_get_resv_regions(struct device *dev,\n"
                "\t\t\t\t      struct list_head *head)\n"
                "{\n"
                "\tstruct iommu_resv_region *region;\n"
                "\tstruct device_node *np;\n"
                "\tint prot = IOMMU_WRITE | IOMMU_NOEXEC | IOMMU_MMIO;\n\n"
                "\tif (dev->of_node) {\n"
                "\t\tnp = of_parse_phandle(dev->of_node, \"qcom,iommu-group\", 0);\n"
                "\t\tif (!np)\n"
                "\t\t\tnp = dev->of_node;\n\n"
                "\t\tif (of_property_present(np, \"qcom,iommu-dma-addr-pool\"))\n"
                "\t\t\tWARN(1, \"%s: qcom,iommu-dma-addr-pool is deprecated. Switch to using iommu-addresses.\",\n"
                "\t\t\t\tdev_name(dev));\n"
                "\t}\n\n"
                "\tregion = iommu_alloc_resv_region(MSI_IOVA_BASE, MSI_IOVA_LENGTH,\n"
                "\t\t\t\t\t prot, IOMMU_RESV_SW_MSI, GFP_KERNEL);\n"
                "\tif (!region)\n"
                "\t\treturn;\n\n"
                "\tlist_add_tail(&region->list, head);\n\n"
                "\tiommu_dma_get_resv_regions(dev, head);\n"
                "}\n",
                "static void arm_smmu_get_resv_regions(struct device *dev,\n"
                "\t\t\t\t      struct list_head *head)\n"
                "{\n"
                "\tstruct iommu_resv_region *region;\n"
                "\tint prot = IOMMU_WRITE | IOMMU_NOEXEC | IOMMU_MMIO;\n\n"
                "\tregion = iommu_alloc_resv_region(MSI_IOVA_BASE, MSI_IOVA_LENGTH,\n"
                "\t\t\t\t\t prot, IOMMU_RESV_SW_MSI, GFP_KERNEL);\n"
                "\tif (!region)\n"
                "\t\treturn;\n\n"
                "\tlist_add_tail(&region->list, head);\n\n"
                "\tiommu_dma_get_resv_regions(dev, head);\n\n"
                "\tqcom_iommu_generate_resv_regions(dev, head);\n"
                "}\n",
            ),
        ),
        "Restored arm-smmu.c qcom_iommu_generate_resv_regions() call for Xiaomi 6.6 IPA SMMU DT",
    )

    # 10. Harden CAMNOC_NRT / ICP0 / ICP1 / OFE / IPE / AHB / JPEG clocks in camcc-sun.c (0 mW idle):
    #     - Add ENABLE_IN_PREPARE to cam_cc_pll1 (IPE, was 29 us IRQ-off cold-boot), cam_cc_pll2
    #       (OFE, was 21 us IRQ-off cold-boot), and cam_cc_pll6 (was 25 us IRQ-off cold-boot);
    #       all still power down to PLL_RESET_N=0 in clk_unprepare on camera close.
    #       (pll3/4/5 use HW CRM ops and are left untouched.)
    #     - Pin shared ftbl_cam_cc_icp_0_clk_src (both icp_0 and icp_1) to stock single static
    #       600 MHz (P_CAM_CC_PLL0_OUT_MAIN / 2, VDD_LOW_L1) matching clk_lvl_control=6 (105/105 PASS).
    #     - Remove PLL6 cross-PLL entries from slow_ahb (static 80 MHz PLL0_EVEN), fast_ahb
    #       (300/400 MHz PLL0), and cre/jpeg (200/400/600 MHz PLL0) so active camera paths never
    #       cross-switch PLL0<->PLL6 or stall ICP1/OFE AHB/AXI. (camnoc_rt_axi HW CRM vcd=8 untouched.)
    apply_edits(
        dodge_qcom / "drivers/clk/qcom/camcc-sun.c",
        (
            (
                "static struct clk_alpha_pll cam_cc_pll1 = {\n"
                "\t.offset = 0x1000,\n"
                "\t.vco_table = taycan_elu_vco,\n"
                "\t.num_vco = ARRAY_SIZE(taycan_elu_vco),\n"
                "\t.regs = clk_alpha_pll_regs[CLK_ALPHA_PLL_TYPE_TAYCAN_ELU],\n"
                "\t.flags = DISABLE_TO_OFF,\n"
                "\t.clkr = {\n",
                "static struct clk_alpha_pll cam_cc_pll1 = {\n"
                "\t.offset = 0x1000,\n"
                "\t.vco_table = taycan_elu_vco,\n"
                "\t.num_vco = ARRAY_SIZE(taycan_elu_vco),\n"
                "\t.regs = clk_alpha_pll_regs[CLK_ALPHA_PLL_TYPE_TAYCAN_ELU],\n"
                "\t.flags = ENABLE_IN_PREPARE | DISABLE_TO_OFF,\n"
                "\t.clkr = {\n",
            ),
            (
                "static struct clk_alpha_pll cam_cc_pll2 = {\n"
                "\t.offset = 0x2000,\n"
                "\t.vco_table = taycan_elu_vco,\n"
                "\t.num_vco = ARRAY_SIZE(taycan_elu_vco),\n"
                "\t.regs = clk_alpha_pll_regs[CLK_ALPHA_PLL_TYPE_TAYCAN_ELU],\n"
                "\t.flags = DISABLE_TO_OFF,\n"
                "\t.clkr = {\n",
                "static struct clk_alpha_pll cam_cc_pll2 = {\n"
                "\t.offset = 0x2000,\n"
                "\t.vco_table = taycan_elu_vco,\n"
                "\t.num_vco = ARRAY_SIZE(taycan_elu_vco),\n"
                "\t.regs = clk_alpha_pll_regs[CLK_ALPHA_PLL_TYPE_TAYCAN_ELU],\n"
                "\t.flags = ENABLE_IN_PREPARE | DISABLE_TO_OFF,\n"
                "\t.clkr = {\n",
            ),
            (
                "static struct clk_alpha_pll cam_cc_pll6 = {\n"
                "\t.offset = 0x6000,\n"
                "\t.vco_table = taycan_elu_vco,\n"
                "\t.num_vco = ARRAY_SIZE(taycan_elu_vco),\n"
                "\t.regs = clk_alpha_pll_regs[CLK_ALPHA_PLL_TYPE_TAYCAN_ELU],\n"
                "\t.flags = DISABLE_TO_OFF,\n"
                "\t.clkr = {\n",
                "static struct clk_alpha_pll cam_cc_pll6 = {\n"
                "\t.offset = 0x6000,\n"
                "\t.vco_table = taycan_elu_vco,\n"
                "\t.num_vco = ARRAY_SIZE(taycan_elu_vco),\n"
                "\t.regs = clk_alpha_pll_regs[CLK_ALPHA_PLL_TYPE_TAYCAN_ELU],\n"
                "\t.flags = ENABLE_IN_PREPARE | DISABLE_TO_OFF,\n"
                "\t.clkr = {\n",
            ),
            (
                "static const struct freq_tbl ftbl_cam_cc_cre_clk_src[] = {\n"
                "\tF(137142857, P_CAM_CC_PLL6_OUT_EVEN, 3.5, 0, 0),\n"
                "\tF(200000000, P_CAM_CC_PLL0_OUT_ODD, 2, 0, 0),\n"
                "\tF(400000000, P_CAM_CC_PLL0_OUT_ODD, 1, 0, 0),\n"
                "\tF(480000000, P_CAM_CC_PLL6_OUT_EVEN, 1, 0, 0),\n"
                "\tF(600000000, P_CAM_CC_PLL0_OUT_EVEN, 1, 0, 0),\n"
                "\t{ }\n"
                "};\n",
                "static const struct freq_tbl ftbl_cam_cc_cre_clk_src[] = {\n"
                "\tF(200000000, P_CAM_CC_PLL0_OUT_ODD, 2, 0, 0),\n"
                "\tF(400000000, P_CAM_CC_PLL0_OUT_ODD, 1, 0, 0),\n"
                "\tF(600000000, P_CAM_CC_PLL0_OUT_EVEN, 1, 0, 0),\n"
                "\t{ }\n"
                "};\n",
            ),
            (
                "static const struct freq_tbl ftbl_cam_cc_fast_ahb_clk_src[] = {\n"
                "\tF(213333333, P_CAM_CC_PLL6_OUT_ODD, 1.5, 0, 0),\n"
                "\tF(300000000, P_CAM_CC_PLL0_OUT_EVEN, 2, 0, 0),\n"
                "\tF(400000000, P_CAM_CC_PLL0_OUT_MAIN, 3, 0, 0),\n"
                "\t{ }\n"
                "};\n",
                "static const struct freq_tbl ftbl_cam_cc_fast_ahb_clk_src[] = {\n"
                "\tF(300000000, P_CAM_CC_PLL0_OUT_EVEN, 2, 0, 0),\n"
                "\tF(400000000, P_CAM_CC_PLL0_OUT_MAIN, 3, 0, 0),\n"
                "\t{ }\n"
                "};\n",
            ),
            (
                "static const struct freq_tbl ftbl_cam_cc_icp_0_clk_src[] = {\n"
                "\tF(300000000, P_CAM_CC_PLL0_OUT_EVEN, 2, 0, 0),\n"
                "\tF(400000000, P_CAM_CC_PLL0_OUT_ODD, 1, 0, 0),\n"
                "\tF(480000000, P_CAM_CC_PLL6_OUT_EVEN, 1, 0, 0),\n"
                "\tF(600000000, P_CAM_CC_PLL0_OUT_MAIN, 2, 0, 0),\n"
                "\t{ }\n"
                "};\n",
                "static const struct freq_tbl ftbl_cam_cc_icp_0_clk_src[] = {\n"
                "\tF(600000000, P_CAM_CC_PLL0_OUT_MAIN, 2, 0, 0),\n"
                "\t{ }\n"
                "};\n",
            ),
            (
                "static const struct freq_tbl ftbl_cam_cc_slow_ahb_clk_src[] = {\n"
                "\tF(56470588, P_CAM_CC_PLL6_OUT_EVEN, 8.5, 0, 0),\n"
                "\tF(80000000, P_CAM_CC_PLL0_OUT_EVEN, 7.5, 0, 0),\n"
                "\t{ }\n"
                "};\n",
                "static const struct freq_tbl ftbl_cam_cc_slow_ahb_clk_src[] = {\n"
                "\tF(80000000, P_CAM_CC_PLL0_OUT_EVEN, 7.5, 0, 0),\n"
                "\t{ }\n"
                "};\n",
            ),
        ),
        "Hardened camcc-sun: ENABLE_IN_PREPARE on pll1/2/6, static 600M PLL0_MAIN/2 on icp0/1, PLL0-only AHB/CRE/JPEG",
    )

    # 11. Expose qrtr_wakeup_ms as a runtime-tunable module_param (default 200 ms via
    #     CONFIG_QRTR_WAKEUP_MS in build_dodge_soc_612.py, down from 1000 ms) so Screen-OFF
    #     QMI/modem/DSP packets no longer chain 1s wakelock holds and abort suspend.
    apply_edits(
        dodge_qcom / "net/qrtr/af_qrtr.c",
        (
            (
                "#include <linux/module.h>\n",
                "#include <linux/module.h>\n#include <linux/moduleparam.h>\n",
            ),
            (
                "static unsigned int qrtr_wakeup_ms = CONFIG_QRTR_WAKEUP_MS;\n",
                "static unsigned int qrtr_wakeup_ms = CONFIG_QRTR_WAKEUP_MS;\n"
                "module_param(qrtr_wakeup_ms, uint, 0644);\n"
                "MODULE_PARM_DESC(qrtr_wakeup_ms, \"QRTR RX wakeup source hold duration in ms\");\n",
            ),
        ),
        "Exposed qrtr_wakeup_ms module_param in net/qrtr/af_qrtr.c",
    )


HEAP_POOL_TRIM = r"""/* DMA heap pools: how much stays cached per large page size, 0 turns this part off.
 * Above the heap's own low mark (40 MiB), so that its refill thread stays asleep.
 */
static unsigned int heap_idle_keep_mb = 64;
module_param(heap_idle_keep_mb, uint, 0644);
MODULE_PARM_DESC(heap_idle_keep_mb, "MiB kept per large page size in the system DMA heap by the idle trim (0 = no trim)");

static unsigned long heap_idle_trimmed_pages;
module_param(heap_idle_trimmed_pages, ulong, 0444);
MODULE_PARM_DESC(heap_idle_trimmed_pages, "Pages released from the system DMA heap since boot");

/* Same layout as struct dynamic_page_pool and struct qcom_system_heap in qcom_dma_heaps.ko */
struct heap_page_pool {
	int high_count;
	int low_count;
	atomic_t count;
	struct list_head high_items;
	struct list_head low_items;
	ktime_t last_low_watermark_ktime;
	struct task_struct *refill_worker;
	spinlock_t lock;
	gfp_t gfp_mask;
	unsigned int order;
	struct list_head list;
	int vmid;
	void *prerelease_callback;
};

struct heap_private {
	int uncached;
	struct heap_page_pool **pool_list;
};

static const unsigned int heap_pool_orders[] = { 9, 4, 0 };

static bool heap_pool_known(struct heap_page_pool *pool, unsigned int order)
{
	unsigned long flags;
	bool known;

	BUILD_BUG_ON(sizeof(struct heap_page_pool) != 0x70);

	spin_lock_irqsave(&pool->lock, flags);
	known = pool->order == order && !pool->vmid && !pool->prerelease_callback &&
		pool->high_count >= 0 && pool->low_count >= 0 &&
		atomic_read(&pool->count) == pool->high_count + pool->low_count &&
		list_empty(&pool->high_items) == !pool->high_count &&
		list_empty(&pool->low_items) == !pool->low_count;
	spin_unlock_irqrestore(&pool->lock, flags);
	return known;
}

static struct page *heap_pool_take_page(struct heap_page_pool *pool, unsigned int keep)
{
	struct page *page = NULL;
	unsigned long flags;

	spin_lock_irqsave(&pool->lock, flags);
	if (atomic_read(&pool->count) > keep) {
		if (pool->high_count) {
			page = list_first_entry(&pool->high_items, struct page, lru);
			pool->high_count--;
		} else {
			page = list_first_entry(&pool->low_items, struct page, lru);
			pool->low_count--;
		}
		atomic_dec(&pool->count);
		list_del(&page->lru);
		mod_node_page_state(page_pgdat(page), NR_KERNEL_MISC_RECLAIMABLE,
				-(1 << pool->order));
	}
	spin_unlock_irqrestore(&pool->lock, flags);
	return page;
}

static void heap_pools_idle_trim(void)
{
	unsigned int keep_mb = READ_ONCE(heap_idle_keep_mb);
	struct heap_private *priv;
	struct dma_heap *heap;
	int i;

	if (!keep_mb)
		return;

	heap = dma_heap_find("qcom,system");
	if (!heap)
		return;

	priv = dma_heap_get_drvdata(heap);
	for (i = 0; i < ARRAY_SIZE(heap_pool_orders); i++) {
		if (!heap_pool_known(priv->pool_list[i], heap_pool_orders[i])) {
			pr_warn_once("kgsl: unknown DMA heap pool layout, idle trim is off\n");
			WRITE_ONCE(heap_idle_keep_mb, 0);
			goto out;
		}
	}

	for (i = 0; i < ARRAY_SIZE(heap_pool_orders); i++) {
		unsigned int order = heap_pool_orders[i];
		unsigned int keep = order ? keep_mb << (20 - PAGE_SHIFT - order) : 0;
		struct page *page;

		/* The GPU woke up: leave the rest of the pages for the next buffers */
		while (READ_ONCE(kgsl_gpu_idle) &&
				(page = heap_pool_take_page(priv->pool_list[i], keep))) {
			__free_pages(page, order);
			heap_idle_trimmed_pages += 1UL << order;
			cond_resched();
		}
	}
out:
	dma_heap_put(heap);
}

"""


def patch_kgsl_idle_pool_trim(dodge_mods: Path):
    """Hand KGSL's cached pages back to the system once the GPU has been in SLUMBER for a while.

    The pools have no upper limit on SM8750 and the shrinker never goes below 'mempool-reserved'
    (100 MiB), so an idle or screen-off phone keeps 100-290 MiB that nobody uses. One deferrable work
    item is armed by the SLUMBER transition and cancelled by the ACTIVE transition: no polling, and
    no work at all while the GPU is rendering. Pools fill again from freed buffers.

    The same work item trims the page pools of the "qcom,system" DMA-BUF heap (about 400 MiB after the
    camera or a video, no upper limit either). qcom_dma_heaps.ko is loaded from vendor_boot, so it is
    reached through the DMA heap API; its pool layout is checked at run time before a page is touched.
    """
    gfx = dodge_mods / "qcom/opensource/graphics-kernel"

    def edit(name, *pairs):
        src = gfx / name
        text = src.read_text()
        for old, new in pairs:
            if text.count(old) != 1:
                raise RuntimeError(f"KGSL idle trim source drift in {src}: {old!r}")
            text = text.replace(old, new, 1)
        src.write_text(text)

    edit(
        "kgsl_pool.h",
        (
            "static inline void kgsl_exit_page_pools(void) { }\n",
            "static inline void kgsl_exit_page_pools(void) { }\n"
            "static inline void kgsl_pool_gpu_idle(bool idle) { }\n",
        ),
        (
            "void kgsl_exit_page_pools(void);\n",
            "void kgsl_exit_page_pools(void);\n\n"
            "/**\n"
            " * kgsl_pool_gpu_idle - Tell the pools that the GPU entered or left SLUMBER\n"
            " * @idle: True on SLUMBER, false when the GPU becomes active\n"
            " */\n"
            "void kgsl_pool_gpu_idle(bool idle);\n",
        ),
    )
    edit(
        "kgsl_pool.c",
        ("#include <linux/mempool.h>\n", "#include <linux/dma-heap.h>\n#include <linux/mempool.h>\n#include <linux/moduleparam.h>\n"),
        ("#include <linux/version.h>\n", "#include <linux/version.h>\n#include <linux/workqueue.h>\n"),
        (
            "/* Functions for the shrinker */\n",
            "/* Idle trim: how long the GPU must stay in SLUMBER first, 0 turns the trim off */\n"
            "static unsigned int pool_idle_trim_ms = 10000;\n"
            "module_param(pool_idle_trim_ms, uint, 0644);\n"
            "MODULE_PARM_DESC(pool_idle_trim_ms, \"GPU SLUMBER time in ms before cached pages are released (0 = never)\");\n"
            "\n"
            "/* Share of the reserved pages that stays cached, so that the next frames find pages at once */\n"
            "static unsigned int pool_idle_keep_pct = 50;\n"
            "module_param(pool_idle_keep_pct, uint, 0644);\n"
            "MODULE_PARM_DESC(pool_idle_keep_pct, \"Percentage of the reserved pages kept by the idle trim\");\n"
            "\n"
            "static unsigned long pool_idle_trimmed_pages;\n"
            "module_param(pool_idle_trimmed_pages, ulong, 0444);\n"
            "MODULE_PARM_DESC(pool_idle_trimmed_pages, \"Pages released by the idle trim since boot\");\n"
            "\n"
            "static bool kgsl_gpu_idle;\n"
            "\n"
            + HEAP_POOL_TRIM +
            "static void kgsl_pool_idle_trim(struct work_struct *work)\n"
            "{\n"
            "\tunsigned int pct = min(READ_ONCE(pool_idle_keep_pct), 100U);\n"
            "\tint i;\n"
            "\n"
            "\tfor (i = kgsl_num_pools - 1; i >= 0; i--) {\n"
            "\t\tstruct kgsl_page_pool *pool = &kgsl_pools[i];\n"
            "\t\tunsigned int keep = pool->reserved_pages * pct / 100;\n"
            "\n"
            "\t\t/* The GPU woke up: leave the rest of the pages for it */\n"
            "\t\twhile (READ_ONCE(kgsl_gpu_idle) &&\n"
            "\t\t\t\tREAD_ONCE(pool->page_count) > keep) {\n"
            "\t\t\tstruct page *page = _kgsl_pool_get_page(pool);\n"
            "\n"
            "\t\t\tif (!page)\n"
            "\t\t\t\tbreak;\n"
            "\t\t\t__free_pages(page, pool->pool_order);\n"
            "\t\t\ttrace_kgsl_pool_free_page(pool->pool_order);\n"
            "\t\t\tpool_idle_trimmed_pages += 1UL << pool->pool_order;\n"
            "\t\t\tcond_resched();\n"
            "\t\t}\n"
            "\t}\n"
            "\n"
            "\theap_pools_idle_trim();\n"
            "}\n"
            "\n"
            "/* Deferrable: never wakes a sleeping CPU just to release pages */\n"
            "static DECLARE_DEFERRABLE_WORK(kgsl_pool_idle_work, kgsl_pool_idle_trim);\n"
            "\n"
            "void kgsl_pool_gpu_idle(bool idle)\n"
            "{\n"
            "\tunsigned int delay = READ_ONCE(pool_idle_trim_ms);\n"
            "\n"
            "\tWRITE_ONCE(kgsl_gpu_idle, idle);\n"
            "\tif (idle && delay && kgsl_num_pools)\n"
            "\t\tmod_delayed_work(system_unbound_wq, &kgsl_pool_idle_work,\n"
            "\t\t\t\tmsecs_to_jiffies(delay));\n"
            "\telse\n"
            "\t\tcancel_delayed_work(&kgsl_pool_idle_work);\n"
            "}\n"
            "\n"
            "/* Functions for the shrinker */\n",
        ),
        (
            "\t/* Release all pages in pools, if any.*/\n",
            "\tWRITE_ONCE(kgsl_gpu_idle, false);\n"
            "\tcancel_delayed_work_sync(&kgsl_pool_idle_work);\n\n"
            "\t/* Release all pages in pools, if any.*/\n",
        ),
    )
    edit(
        "kgsl_pwrctrl.c",
        ('#include "kgsl_device.h"\n', '#include "kgsl_device.h"\n#include "kgsl_pool.h"\n'),
        (
            "\tdevice->state = state;\n\tdevice->requested_state = KGSL_STATE_NONE;\n",
            "\tdevice->state = state;\n\tdevice->requested_state = KGSL_STATE_NONE;\n\n"
            "\tif (state == KGSL_STATE_SLUMBER || state == KGSL_STATE_SUSPEND)\n"
            "\t\tkgsl_pool_gpu_idle(true);\n"
            "\telse if (state == KGSL_STATE_ACTIVE)\n"
            "\t\tkgsl_pool_gpu_idle(false);\n",
        ),
    )
    print("[overlay] KGSL and system DMA heap page pools release cached pages after 10 s of GPU SLUMBER")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dada-drivers", type=Path, required=True)
    ap.add_argument("--dodge-qcom", type=Path, required=True)
    ap.add_argument("--dodge-mods", type=Path, required=True)
    ap.add_argument("--xiaomi-mods", type=Path, required=True)
    ap.add_argument("--dodge-dts", type=Path, required=True)
    ap.add_argument("--xiaomi-dts", type=Path, required=True)
    ap.add_argument("--out-soc-fragment", type=Path, required=True)
    args = ap.parse_args()

    generate_soc_config_fragment(args.dodge_qcom, args.out_soc_fragment)
    overlay_dada_drivers(args.dada_drivers, args.dodge_qcom)
    patch_soc_zram_cma(args.dodge_qcom)
    merge_xiaomi_haptics_attrs(args.dodge_qcom)
    # Provide missing <soc/qcom/qcom_sdei.h> inline stub so qcom_wdt_core.ko (and gh_virt_wdt.ko) compile cleanly
    sdei_h = args.dodge_qcom / "include/soc/qcom/qcom_sdei.h"
    if not sdei_h.exists():
        sdei_h.parent.mkdir(parents=True, exist_ok=True)
        sdei_h.write_text(
            "#ifndef __QCOM_SDEI_H__\n"
            "#define __QCOM_SDEI_H__\n"
            "static inline void qcom_sdei_shared_reset(void) {}\n"
            "#endif\n"
        )
        print(f"[overlay] Added inline stub {sdei_h} for qcom_wdt_core.ko")
    patch_qcom_wdt_diag(args.dodge_qcom)
    patch_sm8750_soc_stability(args.dodge_qcom, args.dodge_mods)
    overlay_xiaomi_oot(args.xiaomi_mods, args.dodge_mods)
    patch_camera_icp_recovery(args.xiaomi_mods)
    patch_eva_debugfs_names(args.dodge_mods)
    patch_eva_rcu_fget(args.dodge_mods)
    patch_kgsl_idle_pool_trim(args.dodge_mods)
    overlay_dada_dts(args.xiaomi_dts, args.dodge_dts)


if __name__ == "__main__":
    main()
