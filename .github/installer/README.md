# Tarostream 6.12.119 TWRP Recovery Installer v4 & v8.0 (6.6.163) Restorer

Self-contained POSIX `sh` recovery installer (`twrp_update_binary.sh`) for **Xiaomi 15 (`dada` / `sm8750_thales`)** running **ColorOS 17 V6 Port MOD `v8.0`** (`ro.build.version.ota=PLZ110_11.C.17_1180_202611291330`).

Supports **both** an Interactive All-In-One v4 ZIP (powered by a universal static AArch64 `keycheck` ELF binary) **and** 5 Standalone Zero-Prompt Instant-Flash Variant ZIPs (`payload/preset.env`).

## Key Safety & Compatibility Features
- **Universal Static AArch64 `keycheck` (`EVIOCGBIT` + `poll()`):** Hardware-verified on Xiaomi 15 YuKongA SM8750 TWRP. Dynamically discovers all input nodes advertising `KEY_VOLUMEUP` (`115`) and `KEY_VOLUMEDOWN` (`114`), drains stale events with 120ms debounce, and exits cleanly (`42`=UP, `43`=DOWN, `1`=timeout/signal). Compiled statically with official Android NDK (zero shared library dependencies).
- **Zero-Prompt Standalone Variant ZIPs (`v8.0`):** Pre-configured single-purpose ZIPs bundling `payload/preset.env` flash immediately in TWRP / OrangeFox / `adb sideload` with **zero button presses required**:
  - `Kernel-6.12.119-tarostream-BakaSU-StockGPU-v8.0.zip` (`55.51 MiB`)
  - `Kernel-6.12.119-tarostream-BakaSU-UVOC_GPU-v8.0.zip` (`55.51 MiB`)
  - `Kernel-6.12.119-tarostream-KernelSU-StockGPU-v8.0.zip` (`55.50 MiB`)
  - `Kernel-6.12.119-tarostream-KernelSU-UVOC_GPU-v8.0.zip` (`55.50 MiB`)
  - `Restore-Kernel-6.6.163-v8.0-Original.zip` (`120.77 MiB`)
- **Preserves 100% of `v8.0` ROM Upgrades:** Surgical 3-slice EROFS updates on `vendor` (`52 KiB`) and `odm` (`40 KiB`) replace only `oplus_hans.ko` and `oplus_network_vnet.ko`, leaving `vendor/bin/hw/xmvibproxy` (v2), `cos17_thermal_once`, neutralized `thermalbreakboostconfig.xml`, 30 `odm/firmware/500..529_dada*_P_RTP.bin` haptics waveforms, `com.xiaomi.plugin.facealignpreview.so`, `libmorpho_Depurple.so`, and all `odm/etc/camera/*` configs 100% bit-identical.
- **Zero AOSP `updater` / High-FD Pipe Deadlocks:** Writes progress/UI strictly via `>> /proc/self/fd/$OUTFD` (safe for high pipe FDs `>= 10` on `dash`/`ash`/`mksh`), tracks `keycheck` via `CHILD_PID` + `wait` + `trap` cleanup, and sends an immediate `set_progress 0.02` handshake.
- **Zero `super` Partition Resizing:** `6.12.119` `system_dlkm` (`13.95 MiB <= 14.59 MiB` slot via `-zlz4hc,12 -C 65536 -Efragments,dedupe`) and `vendor_dlkm` (`29.52 MiB <= 84.38 MiB` slot) fit inside existing `v8.0` logical partitions.
- **Dual Root with 100% KMI Parity:** `BakaSU` (`35289`) & `KernelSU` (`32741`) share `18,295/18,295` identical GKI symbol CRCs (`0/592` `.ko` mismatches).
- **Full Bit-Exact `v8.0` (`6.6.163`) Restoration:** Restores all 6 partitions (`boot`, `vendor_boot`, `system_dlkm`, `vendor_dlkm`, `vendor`, `odm`) back to exact `v8.0` SHA-256 bit-for-bit.

## Interactive All-In-One Volume Key Flow
1. **Prompt 1:** `[VOL UP]` Install Kernel `6.12.119` | `[VOL DOWN]` Restore Original Kernel `6.6.163` (`v8.0`)
2. **If Install (`VOL UP`):**
   - **Prompt 2 (Root):** `[VOL UP]` BakaSU (`35289`) | `[VOL DOWN]` KernelSU (`32741`)
   - **Prompt 3 (GPU):** `[VOL UP]` Normal / Stock GPU | `[VOL DOWN]` Undervolt/OC GPU (`speed_bin=232` 1100 MHz TURBO)
3. **If Restore (`VOL DOWN`):**
   - **Prompt 2 (v8.0 GPU):** `[VOL UP]` v8.0 Stock GPU | `[VOL DOWN]` v8.0 Undervolt/OC GPU (default)
