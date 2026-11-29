#!/sbin/sh
# Tarostream Linux Kernel 6.12.119 Recovery Installer & 6.6.163 (v8.0) Restorer (v4)
# Target: Xiaomi 15 (dada / SM8750) ColorOS 17 V6 Port MOD v8.0 (PLZ110_11.C.17_1180_202611291330)
#
# Supports BOTH:
#   1. Interactive All-In-One Mode (universal static AArch64 `keycheck` via EVIOCGBIT + poll())
#   2. Zero-Prompt Standalone Variant Mode (when `payload/preset.env` is bundled in ZIP)
#
# Safety guarantees:
#   - Zero AOSP updater / dynamic_partitions_op_list deadlocks.
#   - Zero super partition resizes (system_dlkm <= 14.59 MiB, vendor_dlkm <= 84.38 MiB,
#     surgical 3-slice EROFS updates on v8.0 vendor 52 KiB & odm 40 KiB).
#   - Preserves 100% of v8.0 additions (xmvibproxy v2, 30 dada RTP waveforms, camera plugins/configs).
#   - High-FD safe ($OUTFD written strictly via >> /proc/self/fd/$OUTFD).
#   - Immediate set_progress 0.02 handshake + clean trap cleanup killing CHILD_PID.

set -u

API_VER="${1:-3}"
OUTFD="${2:-1}"
ZIPFILE="${3:-}"

export PATH="/system/bin:/sbin:/vendor/bin:/usr/sbin:/usr/bin:/bin:${PATH:-}"

WORKDIR="${TARO_TEST_WORKDIR:-/tmp/taro612_inst_$$}"
CHILD_PID=""

ui_print() {
  if [ -n "$OUTFD" ] && [ -e "/proc/self/fd/$OUTFD" ]; then
    printf 'ui_print %s\nui_print\n' "$1" >> "/proc/self/fd/$OUTFD" 2>/dev/null || true
  else
    printf '%s\n' "$1"
  fi
}

set_progress() {
  if [ -n "$OUTFD" ] && [ -e "/proc/self/fd/$OUTFD" ]; then
    printf 'set_progress %s\n' "$1" >> "/proc/self/fd/$OUTFD" 2>/dev/null || true
  fi
}

cleanup() {
  if [ -n "${CHILD_PID:-}" ]; then
    kill "$CHILD_PID" 2>/dev/null || true
    wait "$CHILD_PID" 2>/dev/null || true
    CHILD_PID=""
  fi
  rm -rf "$WORKDIR" 2>/dev/null || true
  sync 2>/dev/null || true
}

abort() {
  ui_print " "
  ui_print "! ERROR: $1"
  ui_print "! Aborting cleanly (no hung sideload pipes)."
  cleanup
  exit 1
}

trap 'cleanup' EXIT INT TERM HUP

# Immediate handshake so TWRP leaves 0% right away
set_progress 0.02

[ -n "$ZIPFILE" ] && [ -f "$ZIPFILE" ] || abort "Invalid ZIPFILE path: '$ZIPFILE'"
mkdir -p "$WORKDIR" || abort "Cannot create work directory $WORKDIR"

# Extract installer metadata (checksums, surgical slices, optional preset.env & keycheck)
unzip -oq "$ZIPFILE" "payload/checksums.env" "payload/vendor_slices.txt" "payload/odm_slices.txt" -d "$WORKDIR" \
  || abort "Failed to extract installer metadata from ZIP"
# shellcheck disable=SC1090
. "$WORKDIR/payload/checksums.env"

PRESET_MODE=""
PRESET_ROOT=""
PRESET_GPU=""
PRESET_LABEL=""
if unzip -oq "$ZIPFILE" "payload/preset.env" -d "$WORKDIR" 2>/dev/null && [ -f "$WORKDIR/payload/preset.env" ]; then
  # shellcheck disable=SC1090
  . "$WORKDIR/payload/preset.env"
fi

KEYCHECK_BIN=""
if [ -z "$PRESET_MODE" ]; then
  if [ -n "${TARO_TEST_KEYCHECK:-}" ] && [ -x "${TARO_TEST_KEYCHECK}" ]; then
    KEYCHECK_BIN="$TARO_TEST_KEYCHECK"
  elif unzip -oq "$ZIPFILE" "payload/bin/keycheck" -d "$WORKDIR" 2>/dev/null && [ -f "$WORKDIR/payload/bin/keycheck" ]; then
    chmod 0755 "$WORKDIR/payload/bin/keycheck" 2>/dev/null || true
    KEYCHECK_BIN="$WORKDIR/payload/bin/keycheck"
  fi
fi

# Verify target device (bypassed cleanly only in host simulation via TARO_TEST_ROOT)
check_device() {
  if [ -n "${TARO_TEST_ROOT:-}" ]; then
    SLOT="_a"
    return 0
  fi
  DEV1="$(getprop ro.product.device 2>/dev/null || true)"
  DEV2="$(getprop ro.build.product 2>/dev/null || true)"
  DEV3="$(getprop ro.product.vendor.device 2>/dev/null || true)"
  DEV4="$(getprop ro.product.odm.device 2>/dev/null || true)"
  DEV5="$(getprop ro.boot.hardware.sku 2>/dev/null || true)"
  case "$DEV1|$DEV2|$DEV3|$DEV4|$DEV5" in
    *dada*|*PLZ110*|*OP64DDL1*|*sm8750_thales*) ;;
    *) abort "Unsupported device ($DEV1 / $DEV2 / $DEV4 / $DEV5). Expected Xiaomi 15 (dada)." ;;
  esac

  SLOT="$(getprop ro.boot.slot_suffix 2>/dev/null || true)"
  if [ -z "$SLOT" ] && [ -r /proc/cmdline ]; then
    SLOT="$(sed -n 's/.*androidboot\.slot_suffix=\([^ ]*\).*/\1/p' /proc/cmdline)"
  fi
  if [ -z "$SLOT" ]; then
    S="$(getprop ro.boot.slot 2>/dev/null || true)"
    [ -n "$S" ] && SLOT="_$S"
  fi
  [ -z "$SLOT" ] && SLOT="_a"
}

# Universal static AArch64 keycheck volume key selector
# - Dynamically scans /dev/input/event0..31 via EVIOCGBIT(0) & EVIOCGBIT(EV_KEY)
# - Completely immune to event renumbering & BusyBox/Toybox getevent incompatibilities
# - Never uses high-FD `exec N>&-` (breaks dash/ash/mksh when OUTFD >= 10!); instead
#   tracks CHILD_PID with trap cleanup so Cancel kills keycheck cleanly & closes OUTFD.
CHOSEN=""
TEST_KEY_QUEUE="${TARO_TEST_KEYS:-}"
KEYCHECK_PROBED="0"

probe_keycheck() {
  [ -n "$TEST_KEY_QUEUE" ] && return 0
  [ "$KEYCHECK_PROBED" = "1" ] && return 0
  KEYCHECK_PROBED="1"
  if [ -n "$KEYCHECK_BIN" ] && [ -x "$KEYCHECK_BIN" ]; then
    PROBE_OUT="$("$KEYCHECK_BIN" --probe </dev/null 2>&1 || true)"
    if [ -n "$PROBE_OUT" ]; then
      printf '%s\n' "$PROBE_OUT" | while IFS= read -r ln; do
        [ -n "$ln" ] && ui_print "  $ln"
      done
    fi
  fi
}

choose_vol() {
  TIMEOUT_SEC="${1:-15}"
  DEFAULT_VAL="${2:-UP}"
  CHOSEN="$DEFAULT_VAL"

  # Host automated test harness queue (never set on real device)
  if [ -n "$TEST_KEY_QUEUE" ]; then
    CHOSEN="$(printf '%s' "$TEST_KEY_QUEUE" | awk '{print $1}')"
    TEST_KEY_QUEUE="$(printf '%s' "$TEST_KEY_QUEUE" | awk '{$1=""; sub(/^[ \t]+/, ""); print}')"
    ui_print "  [SIM KEY] -> VOL $CHOSEN"
    return 0
  fi

  if [ -n "$KEYCHECK_BIN" ] && [ -x "$KEYCHECK_BIN" ]; then
    TIMEOUT_MS=$((TIMEOUT_SEC * 1000))
    RC=0
    "$KEYCHECK_BIN" "$TIMEOUT_MS" </dev/null >/dev/null 2>"$WORKDIR/kc.err" &
    CHILD_PID=$!
    wait "$CHILD_PID" || RC=$?
    CHILD_PID=""
    if [ "$RC" -eq 42 ]; then
      CHOSEN="UP"
      return 0
    elif [ "$RC" -eq 43 ]; then
      CHOSEN="DOWN"
      return 0
    else
      if grep -q "no volume-key" "$WORKDIR/kc.err" 2>/dev/null; then
        ui_print "  (No volume-key hardware exposed by recovery -> defaulting to VOL $DEFAULT_VAL)"
      elif [ "$RC" -eq 1 ]; then
        ui_print "  (Timeout after ${TIMEOUT_SEC}s -> defaulting to VOL $DEFAULT_VAL)"
      else
        ui_print "  (keycheck rc=$RC -> defaulting to VOL $DEFAULT_VAL)"
      fi
      CHOSEN="$DEFAULT_VAL"
      return 0
    fi
  fi

  ui_print "  (keycheck unavailable -> defaulting to VOL $DEFAULT_VAL)"
  CHOSEN="$DEFAULT_VAL"
  return 0
}

resolve_block() {
  PNAME="$1"
  IS_LOGICAL="$2"

  if [ -n "${TARO_TEST_ROOT:-}" ]; then
    CAND="${TARO_TEST_ROOT}/${PNAME}.img"
    [ -f "$CAND" ] || abort "Simulated block device missing: $CAND"
    printf '%s' "$CAND"
    return 0
  fi

  if [ "$IS_LOGICAL" = "1" ]; then
    for CAND in \
      "/dev/block/mapper/${PNAME}${SLOT}" \
      "/dev/block/mapper/${PNAME}" \
      "/dev/block/by-name/${PNAME}${SLOT}" \
      "/dev/block/bootdevice/by-name/${PNAME}${SLOT}"; do
      if [ -b "$CAND" ]; then
        printf '%s' "$CAND"
        return 0
      fi
    done
    if command -v dmctl >/dev/null 2>&1; then
      dmctl create "${PNAME}${SLOT}" >/dev/null 2>&1 || true
    fi
    if [ -b "/dev/block/mapper/${PNAME}${SLOT}" ]; then
      printf '%s' "/dev/block/mapper/${PNAME}${SLOT}"
      return 0
    fi
    abort "Logical partition '${PNAME}${SLOT}' not found under /dev/block/mapper/"
  else
    for CAND in \
      "/dev/block/bootdevice/by-name/${PNAME}${SLOT}" \
      "/dev/block/by-name/${PNAME}${SLOT}" \
      "/dev/block/bootdevice/by-name/${PNAME}" \
      "/dev/block/by-name/${PNAME}"; do
      if [ -b "$CAND" ]; then
        printf '%s' "$CAND"
        return 0
      fi
    done
    abort "Block partition '${PNAME}${SLOT}' not found under /dev/block/by-name/"
  fi
}

prepare_rw_partition() {
  PNAME="$1"
  DEV="$2"
  if [ -n "${TARO_TEST_ROOT:-}" ]; then
    return 0
  fi
  for MP in "/$PNAME" "/mnt/$PNAME" "/vendor/$PNAME"; do
    umount -lf "$MP" >/dev/null 2>&1 || true
  done
  umount -lf "$DEV" >/dev/null 2>&1 || true
  if command -v blockdev >/dev/null 2>&1; then
    blockdev --setrw "$DEV" >/dev/null 2>&1 || true
  fi
}

get_dev_size() {
  DEV="$1"
  if [ -n "${TARO_TEST_ROOT:-}" ]; then
    wc -c < "$DEV" | tr -d ' '
    return 0
  fi
  if command -v blockdev >/dev/null 2>&1; then
    blockdev --getsize64 "$DEV" 2>/dev/null || echo 0
  else
    echo 0
  fi
}

sha256_of_stdin() {
  sha256sum | awk '{print $1}'
}

flash_full_partition() {
  LABEL="$1"
  DEV="$2"
  ZIP_ENTRY="$3"
  EXPECT_BYTES="$4"
  EXPECT_SHA="$5"

  DEV_SZ="$(get_dev_size "$DEV")"
  if [ "$DEV_SZ" -gt 0 ] && [ "$EXPECT_BYTES" -gt "$DEV_SZ" ]; then
    abort "$LABEL payload ($EXPECT_BYTES B) exceeds partition size ($DEV_SZ B)!"
  fi

  BLKS=$((EXPECT_BYTES / 4096))
  ui_print "- Flashing $LABEL ($((EXPECT_BYTES / 1048576)) MiB)..."
  unzip -p "$ZIPFILE" "$ZIP_ENTRY" | dd of="$DEV" bs=4096 conv=notrunc 2>/dev/null \
    || abort "Write failed while flashing $LABEL to $DEV"
  sync 2>/dev/null || true

  GOT_SHA="$(dd if="$DEV" bs=4096 count="$BLKS" 2>/dev/null | sha256_of_stdin)"
  if [ "$GOT_SHA" != "$EXPECT_SHA" ]; then
    abort "SHA-256 readback mismatch on $LABEL (got=$GOT_SHA want=$EXPECT_SHA)"
  fi
  ui_print "  [OK] $LABEL verified (${GOT_SHA%????????????????????????????????????????????????}...)"
}

apply_surgical_slices() {
  LABEL="$1"
  DEV="$2"
  SLICE_FILE="$3"
  MODE="$4"  # "612" or "v80"

  ui_print "- Verifying $LABEL baseline blocks before patching..."
  while IFS=' ' read -r BLK_OFF BLK_CNT SHA_V80 SHA_612 ENT_V80 ENT_612; do
    [ -z "$BLK_OFF" ] && continue
    case "$BLK_OFF" in \#*) continue ;; esac
    CUR_SHA="$(dd if="$DEV" bs=4096 skip="$BLK_OFF" count="$BLK_CNT" 2>/dev/null | sha256_of_stdin)"
    if [ "$CUR_SHA" != "$SHA_V80" ] && [ "$CUR_SHA" != "$SHA_612" ]; then
      abort "$LABEL block $BLK_OFF ($BLK_CNT blks) matches neither v8.0 nor 6.12.119! Refusing to patch unknown ROM."
    fi
  done < "$SLICE_FILE"

  ui_print "- Patching $LABEL ($MODE surgical EROFS slices)..."
  while IFS=' ' read -r BLK_OFF BLK_CNT SHA_V80 SHA_612 ENT_V80 ENT_612; do
    [ -z "$BLK_OFF" ] && continue
    case "$BLK_OFF" in \#*) continue ;; esac
    if [ "$MODE" = "612" ]; then
      TGT_SHA="$SHA_612"
      TGT_ENT="$ENT_612"
    else
      TGT_SHA="$SHA_V80"
      TGT_ENT="$ENT_V80"
    fi
    unzip -p "$ZIPFILE" "$TGT_ENT" | dd of="$DEV" bs=4096 seek="$BLK_OFF" count="$BLK_CNT" conv=notrunc 2>/dev/null \
      || abort "Slice write failed on $LABEL @ blk $BLK_OFF"
    sync 2>/dev/null || true
    GOT_SHA="$(dd if="$DEV" bs=4096 skip="$BLK_OFF" count="$BLK_CNT" 2>/dev/null | sha256_of_stdin)"
    if [ "$GOT_SHA" != "$TGT_SHA" ]; then
      abort "Slice readback SHA-256 mismatch on $LABEL @ blk $BLK_OFF (got=$GOT_SHA want=$TGT_SHA)"
    fi
  done < "$SLICE_FILE"
  ui_print "  [OK] $LABEL $MODE slices bit-exact verified!"
}

# ==============================================================================
# MAIN FLOW (ZERO-PROMPT STANDALONE OR INTERACTIVE KEYCHECK)
# ==============================================================================
check_device
set_progress 0.05

ui_print "========================================"
ui_print " Tarostream Kernel 6.12.119 Installer v4"
ui_print " Xiaomi 15 (dada) | ColorOS 17 V6 v8.0"
ui_print " Active Slot: ${SLOT}"
ui_print "========================================"

if [ -n "$PRESET_MODE" ]; then
  # Zero-prompt standalone variant ZIP mode (instant flash, no button presses needed!)
  MODE="$PRESET_MODE"
  ROOT_CHOICE="$PRESET_ROOT"
  GPU_CHOICE="$PRESET_GPU"
  ui_print " Mode: Zero-Prompt Standalone (${PRESET_LABEL})"
  set_progress 0.15
else
  # Interactive All-In-One Mode using static AArch64 keycheck
  probe_keycheck
  ui_print " "
  ui_print " [VOL UP]   Install Kernel 6.12.119"
  ui_print " [VOL DOWN] Restore Original Kernel 6.6.163 (v8.0)"
  ui_print " Press Volume Up or Volume Down (15s timeout -> Install)..."

  choose_vol 15 UP
  ACTION="$CHOSEN"
  set_progress 0.10

  if [ "$ACTION" = "UP" ]; then
    MODE="612"
    ui_print "=> Selected: Install Kernel 6.12.119-4k-tarostream"
    ui_print " "
    ui_print " Select Root Implementation:"
    ui_print " [VOL UP]   BakaSU (tarostream default, v4.2.0-rc3 / 35289)"
    ui_print " [VOL DOWN] KernelSU (v3.3.1-61 / 32741)"
    ui_print " Press Volume Up or Volume Down (15s timeout -> BakaSU)..."

    choose_vol 15 UP
    if [ "$CHOSEN" = "UP" ]; then
      ROOT_CHOICE="bakasu"
      ui_print "=> Selected Root: BakaSU (35289)"
    else
      ROOT_CHOICE="kernelsu"
      ui_print "=> Selected Root: KernelSU (32741)"
    fi
    set_progress 0.15

    ui_print " "
    ui_print " Select GPU Profile for 6.12.119:"
    ui_print " [VOL UP]   Normal / Stock GPU (vendor_boot_stock)"
    ui_print " [VOL DOWN] Undervolt/OC GPU (vendor_boot_uvoc, 1100MHz)"
    ui_print " Press Volume Up or Volume Down (15s timeout -> UVOC GPU)..."

    choose_vol 15 DOWN
    if [ "$CHOSEN" = "UP" ]; then
      GPU_CHOICE="stock"
      ui_print "=> Selected GPU: Normal / Stock OPP"
    else
      GPU_CHOICE="uvoc"
      ui_print "=> Selected GPU: Undervolt/OC (speed_bin=232 1100MHz TURBO)"
    fi
  else
    MODE="v80"
    ROOT_CHOICE="v80-orig"
    ui_print "=> Selected: Restore Original Kernel 6.6.163 (v8.0)"
    ui_print " "
    ui_print " Select v8.0 GPU Profile to Restore:"
    ui_print " [VOL UP]   Stock GPU (v8.0 vendor_boot_stock)"
    ui_print " [VOL DOWN] Undervolt/OC GPU (v8.0 vendor_boot_uvoc) [Default]"
    ui_print " Press Volume Up or Volume Down (15s timeout -> v8.0 UVOC)..."

    choose_vol 15 DOWN
    if [ "$CHOSEN" = "UP" ]; then
      GPU_CHOICE="stock"
      ui_print "=> Restoring v8.0 Stock GPU (vendor_boot_stock)"
    else
      GPU_CHOICE="uvoc"
      ui_print "=> Restoring v8.0 Undervolt/OC GPU (vendor_boot_uvoc)"
    fi
  fi
fi

# Map selected (MODE, ROOT_CHOICE, GPU_CHOICE) to exact ZIP entries & verified SHA-256s
if [ "$MODE" = "612" ]; then
  if [ "$ROOT_CHOICE" = "bakasu" ]; then
    BOOT_ENTRY="payload/612/boot_bakasu.img"
    BOOT_BYTES="$SHA_612_BOOT_BAKASU_BYTES"
    BOOT_SHA="$SHA_612_BOOT_BAKASU"
  else
    BOOT_ENTRY="payload/612/boot_ksu.img"
    BOOT_BYTES="$SHA_612_BOOT_KSU_BYTES"
    BOOT_SHA="$SHA_612_BOOT_KSU"
  fi
  if [ "$GPU_CHOICE" = "stock" ]; then
    VBOOT_ENTRY="payload/612/vendor_boot_stock.img"
    VBOOT_BYTES="$SHA_612_VBOOT_STOCK_BYTES"
    VBOOT_SHA="$SHA_612_VBOOT_STOCK"
  else
    VBOOT_ENTRY="payload/612/vendor_boot_uvoc.img"
    VBOOT_BYTES="$SHA_612_VBOOT_UVOC_BYTES"
    VBOOT_SHA="$SHA_612_VBOOT_UVOC"
  fi
  SYSDLKM_ENTRY="payload/612/system_dlkm.img"
  SYSDLKM_BYTES="$SHA_612_SYSDLKM_BYTES"
  SYSDLKM_SHA="$SHA_612_SYSDLKM"
  VDLKM_ENTRY="payload/612/vendor_dlkm.img"
  VDLKM_BYTES="$SHA_612_VDLKM_BYTES"
  VDLKM_SHA="$SHA_612_VDLKM"
else
  BOOT_ENTRY="payload/v80/boot.img"
  BOOT_BYTES="$SHA_V80_BOOT_BYTES"
  BOOT_SHA="$SHA_V80_BOOT"
  if [ "$GPU_CHOICE" = "stock" ]; then
    VBOOT_ENTRY="payload/v80/vendor_boot_stock.img"
    VBOOT_BYTES="$SHA_V80_VBOOT_STOCK_BYTES"
    VBOOT_SHA="$SHA_V80_VBOOT_STOCK"
  else
    VBOOT_ENTRY="payload/v80/vendor_boot_uvoc.img"
    VBOOT_BYTES="$SHA_V80_VBOOT_UVOC_BYTES"
    VBOOT_SHA="$SHA_V80_VBOOT_UVOC"
  fi
  SYSDLKM_ENTRY="payload/v80/system_dlkm.img"
  SYSDLKM_BYTES="$SHA_V80_SYSDLKM_BYTES"
  SYSDLKM_SHA="$SHA_V80_SYSDLKM"
  VDLKM_ENTRY="payload/v80/vendor_dlkm.img"
  VDLKM_BYTES="$SHA_V80_VDLKM_BYTES"
  VDLKM_SHA="$SHA_V80_VDLKM"
fi

set_progress 0.20

# Pre-flight resolve ALL 6 block devices before modifying anything!
ui_print " "
ui_print "- Resolving target block devices for slot ${SLOT}..."
DEV_BOOT="$(resolve_block boot 0)"
DEV_VBOOT="$(resolve_block vendor_boot 0)"
DEV_SYSDLKM="$(resolve_block system_dlkm 1)"
DEV_VDLKM="$(resolve_block vendor_dlkm 1)"
DEV_VENDOR="$(resolve_block vendor 1)"
DEV_ODM="$(resolve_block odm 1)"

prepare_rw_partition system_dlkm "$DEV_SYSDLKM"
prepare_rw_partition vendor_dlkm "$DEV_VDLKM"
prepare_rw_partition vendor "$DEV_VENDOR"
prepare_rw_partition odm "$DEV_ODM"
set_progress 0.25

# Apply surgical vendor & odm first (acts as ROM compatibility safety guard!)
apply_surgical_slices "vendor" "$DEV_VENDOR" "$WORKDIR/payload/vendor_slices.txt" "$MODE"
set_progress 0.35

apply_surgical_slices "odm" "$DEV_ODM" "$WORKDIR/payload/odm_slices.txt" "$MODE"
set_progress 0.45

# Flash zero-resize system_dlkm & vendor_dlkm logical partitions
flash_full_partition "system_dlkm" "$DEV_SYSDLKM" "$SYSDLKM_ENTRY" "$SYSDLKM_BYTES" "$SYSDLKM_SHA"
set_progress 0.60

flash_full_partition "vendor_dlkm" "$DEV_VDLKM" "$VDLKM_ENTRY" "$VDLKM_BYTES" "$VDLKM_SHA"
set_progress 0.78

# Flash vendor_boot & boot
flash_full_partition "vendor_boot ($GPU_CHOICE)" "$DEV_VBOOT" "$VBOOT_ENTRY" "$VBOOT_BYTES" "$VBOOT_SHA"
set_progress 0.90

flash_full_partition "boot ($ROOT_CHOICE)" "$DEV_BOOT" "$BOOT_ENTRY" "$BOOT_BYTES" "$BOOT_SHA"
set_progress 0.98

sync 2>/dev/null || true
set_progress 1.00

ui_print " "
ui_print "========================================"
if [ "$MODE" = "612" ]; then
  ui_print " SUCCESS: Kernel 6.12.119-4k-tarostream"
  ui_print " Root: ${ROOT_CHOICE} | GPU: ${GPU_CHOICE}"
  if [ "$ROOT_CHOICE" = "bakasu" ]; then
    ui_print " Manager: BakaSU v4.2.0-rc3 (35289)"
  else
    ui_print " Manager: KernelSU v3.3.1-61 (32741)"
  fi
else
  ui_print " SUCCESS: Restored Original v8.0 (6.6.163)"
  ui_print " GPU: ${GPU_CHOICE} | All 6 partitions bit-exact!"
fi
ui_print "========================================"

cleanup
exit 0
