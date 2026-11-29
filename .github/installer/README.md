# Tarostream 6.12.119 TWRP Recovery Installer v3 & v7.10 (6.6.163) Restorer

Self-contained POSIX `sh` recovery installer (`twrp_update_binary.sh`) for **Xiaomi 15 (`dada` / `sm8750_thales`)** running **ColorOS 17 V6 Port MOD `v7.10`**.

Supports **both** an Interactive All-In-One ZIP (powered by a universal static AArch64 `keycheck` ELF binary) **and** 5 Standalone Zero-Prompt Instant-Flash Variant ZIPs (`payload/preset.env`).

## Key Safety & Compatibility Features
- **Universal Static AArch64 `keycheck` (`EVIOCGBIT` + `poll()`):** Replaces fragile `getevent` + BusyBox `timeout` polling (YuKongA's SM8750 TWRP `busybox` omits `getevent` and `odm.touch_report` shifts `/dev/input/event*` indices). Dynamically discovers all input nodes advertising `KEY_VOLUMEUP` (`115`) and `KEY_VOLUMEDOWN` (`114`), drains stale events with 120ms debounce, and exits cleanly (`42`=UP, `43`=DOWN, `1`=timeout/signal). Compiled statically with official Android NDK (zero shared library dependencies).
- **Zero-Prompt Standalone Variant ZIPs:** Pre-configured single-purpose ZIPs bundling `payload/preset.env` flash immediately in TWRP / OrangeFox / `adb sideload` with **zero button presses required**:
  - `Kernel-6.12.119-tarostream-BakaSU-StockGPU.zip` (`55.51 MiB`)
  - `Kernel-6.12.119-tarostream-BakaSU-UVOC_GPU.zip` (`55.51 MiB`)
  - `Kernel-6.12.119-tarostream-KernelSU-StockGPU.zip` (`55.50 MiB`)
  - `Kernel-6.12.119-tarostream-KernelSU-UVOC_GPU.zip` (`55.50 MiB`)
  - `Restore-Kernel-6.6.163-v7.10-Original.zip` (`120.77 MiB`)
- **Zero AOSP `updater` / High-FD Pipe Deadlocks:** Writes progress/UI strictly via `>> /proc/self/fd/$OUTFD` (safe for high pipe FDs `>= 10` on `dash`/`ash`/`mksh`), tracks `keycheck` via `CHILD_PID` + `wait` + `trap` cleanup, and sends an immediate `set_progress 0.02` handshake.
- **Zero `super` Partition Resizing:** `6.12.119` `system_dlkm` (`13.95 MiB <= 14.59 MiB` slot via `-zlz4hc,12 -C 65536 -Efragments,dedupe`) and `vendor_dlkm` (`29.52 MiB <= 84.38 MiB` slot) fit inside existing `v7.10` logical partitions; `vendor` (`52 KiB`) and `odm` (`40 KiB`) use pre-verified surgical 3-slice EROFS updates.
- **Dual Root with 100% KMI Parity:** `BakaSU` (`35289`) & `KernelSU` (`32741`) share `18,295/18,295` identical GKI symbol CRCs (`0/592` `.ko` mismatches).
- **Full Bit-Exact `v7.10` (`6.6.163`) Restoration:** Restores all 6 partitions (`boot`, `vendor_boot`, `system_dlkm`, `vendor_dlkm`, `vendor`, `odm`) back to exact `v7.10` SHA-256 bit-for-bit.

## Interactive All-In-One Volume Key Flow
1. **Prompt 1:** `[VOL UP]` Install Kernel `6.12.119` | `[VOL DOWN]` Restore Original Kernel `6.6.163` (`v7.10`)
2. **If Install (`VOL UP`):**
   - **Prompt 2 (Root):** `[VOL UP]` BakaSU (`35289`) | `[VOL DOWN]` KernelSU (`32741`)
   - **Prompt 3 (GPU):** `[VOL UP]` Normal / Stock GPU | `[VOL DOWN]` Undervolt/OC GPU (`speed_bin=232` 1100 MHz TURBO)
3. **If Restore (`VOL DOWN`):**
   - **Prompt 2 (v7.10 GPU):** `[VOL UP]` v7.10 Stock GPU | `[VOL DOWN]` v7.10 Undervolt/OC GPU (default)
