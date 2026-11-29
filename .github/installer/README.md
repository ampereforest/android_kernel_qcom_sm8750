# Tarostream 6.12.119 Interactive TWRP Sideload Installer & v7.10 (6.6.163) Restorer

Self-contained POSIX `sh` recovery installer (`twrp_update_binary.sh`) for **Xiaomi 15 (`dada`)** running **ColorOS 17 V6 Port MOD `v7.10`**.

## Key Safety Features
- **Zero AOSP `updater` / `super` deadlocks:** Does not invoke `update_dynamic_partitions` or AOSP `updater`. Writes progress and messages strictly via `>> /proc/self/fd/$OUTFD` (safe for high pipe FDs `>= 10`) with immediate `set_progress 0.02` handshake and full `trap` cleanup.
- **Zero `super` partition resizing:** `6.12.119` `system_dlkm` (`13.95 MiB <= 14.59 MiB` slot via `-zlz4hc,12 -C 65536 -Efragments,dedupe`) and `vendor_dlkm` (`29.52 MiB <= 84.38 MiB` slot) fit inside existing `v7.10` logical partitions; `vendor` (`52 KiB`) and `odm` (`40 KiB`) use pre-verified surgical 3-slice EROFS updates.
- **Dual Root with 100% KMI Parity:** `BakaSU` (`35289`) & `KernelSU` (`32741`) share `18,295/18,295` identical GKI symbol CRCs (`0/592` `.ko` mismatches).
- **Full Bit-Exact `v7.10` (`6.6.163`) Restoration:** Restores all 6 partitions (`boot`, `vendor_boot`, `system_dlkm`, `vendor_dlkm`, `vendor`, `odm`) back to exact `v7.10` SHA-256 bit-for-bit.

## Interactive TWRP Volume Key Flow
1. **Prompt 1:** `[VOL UP]` Install Kernel `6.12.119` | `[VOL DOWN]` Restore Original Kernel `6.6.163` (`v7.10`)
2. **If Install (`VOL UP`):**
   - **Prompt 2 (Root):** `[VOL UP]` BakaSU (`35289`) | `[VOL DOWN]` KernelSU (`32741`)
   - **Prompt 3 (GPU):** `[VOL UP]` Normal / Stock GPU | `[VOL DOWN]` Undervolt/OC GPU (`speed_bin=232` 1100 MHz TURBO)
3. **If Restore (`VOL DOWN`):**
   - **Prompt 2 (v7.10 GPU):** `[VOL UP]` v7.10 Stock GPU | `[VOL DOWN]` v7.10 Undervolt/OC GPU (default)
