#!/sbin/sh
# Tarostream Linux Kernel 6.12.119 Interactive Recovery Installer & 6.6.163 (v7.10) Restorer
# Target: Xiaomi 15 (dada / SM8750) ColorOS 17 V6 Port MOD v7.10
# Zero AOSP updater deadlocks, zero dynamic partition resizes, high-FD safe ($OUTFD >> /proc/self/fd/$OUTFD).

set -u

API_VER="${1:-3}"
OUTFD="${2:-1}"
ZIPFILE="${3:-}"

# Ensure PATH covers TWRP, OrangeFox, Android recovery, and host simulation
export PATH="/system/bin:/sbin:/vendor/bin:/usr/sbin:/usr/bin:/bin:${PATH:-}"

WORKDIR="${TARO_TEST_WORKDIR:-/tmp/taro612_inst_$$}"
CHILD_PID=""

# High-FD-safe TWRP/OrangeFox/LOS Recovery pipe emitters (works for OUTFD >= 10!)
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

# Extract checksums & slice metadata from ZIP into WORKDIR (tiny text files only)
unzip -oq "$ZIPFILE" "payload/checksums.env" "payload/vendor_slices.txt" "payload/odm_slices.txt" -d "$WORKDIR" \
  || abort "Failed to extract installer metadata from ZIP"
# shellcheck disable=SC1090
. "$WORKDIR/payload/checksums.env"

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
  case "$DEV1|$DEV2|$DEV3|$DEV4" in
    *dada*|*PLZ110*|*OP64DDL1*) ;;
    *) abort "Unsupported device ($DEV1 / $DEV2 / $DEV4). Expected Xiaomi 15 (dada)." ;;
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

# Interactive Volume Up / Volume Down selector
# - On Xiaomi 15 (dada): KEY_VOLUMEUP is gpio-keys (0x0073), KEY_VOLUMEDOWN is pmic_resin (0x0072).
# - Uses `getevent -lqc 1` (single-event exit guarantees immediate stdout flush without stdio buffering).
# - Explicitly closes $OUTFD in every subshell so sideload Cancel NEVER hangs.
# - Sets global CHOSEN to "UP" or "DOWN".
CHOSEN=""
TEST_KEY_QUEUE="${TARO_TEST_KEYS:-}"

choose_vol() {
  TIMEOUT_SEC="${1:-30}"
  DEFAULT_VAL="${2:-UP}"
  CHOSEN="$DEFAULT_VAL"

  # Host automated test harness queue (never set on real device)
  if [ -n "$TEST_KEY_QUEUE" ]; then
    CHOSEN="$(printf '%s' "$TEST_KEY_QUEUE" | awk '{print $1}')"
    TEST_KEY_QUEUE="$(printf '%s' "$TEST_KEY_QUEUE" | awk '{$1=""; sub(/^[ \t]+/, ""); print}')"
    ui_print "  [SIM KEY] -> VOL $CHOSEN"
    return 0
  fi

  if ! command -v getevent >/dev/null 2>&1; then
    ui_print "  (getevent unavailable -> defaulting to VOL $DEFAULT_VAL)"
    CHOSEN="$DEFAULT_VAL"
    return 0
  fi

  # Drain any stale queued key events (200ms) with OUTFD closed
  if command -v timeout >/dev/null 2>&1; then
    ( eval "exec ${OUTFD}>&-" 2>/dev/null || true; exec timeout 1 getevent -lqc 1 ) >/dev/null 2>&1 || true
  fi

  START_TS="$(date +%s 2>/dev/null || echo 0)"
  END_TS=$((START_TS + TIMEOUT_SEC))

  while true; do
    NOW_TS="$(date +%s 2>/dev/null || echo 0)"
    REM=$((END_TS - NOW_TS))
    if [ "$REM" -le 0 ]; then
      ui_print "  (Timeout after ${TIMEOUT_SEC}s -> defaulting to VOL $DEFAULT_VAL)"
      CHOSEN="$DEFAULT_VAL"
      return 0
    fi

    # Listen across all /dev/input/event* simultaneously (covers both gpio-keys & pmic_resin)
    if command -v timeout >/dev/null 2>&1; then
      LINE="$( ( eval "exec ${OUTFD}>&-" 2>/dev/null || true; exec timeout "$REM" getevent -lqc 1 ) 2>/dev/null )"
      RC=$?
      if [ "$RC" -eq 124 ] || [ "$RC" -eq 143 ] || [ "$RC" -eq 137 ]; then
        ui_print "  (Timeout after ${TIMEOUT_SEC}s -> defaulting to VOL $DEFAULT_VAL)"
        CHOSEN="$DEFAULT_VAL"
        return 0
      fi
    else
      LINE="$( ( eval "exec ${OUTFD}>&-" 2>/dev/null || true; exec getevent -lqc 1 ) 2>/dev/null )"
    fi

    case "$LINE" in
      *KEY_VOLUMEUP*DOWN*|*"0001 0073 00000001"*)
        CHOSEN="UP"
        sleep 1 2>/dev/null || true
        return 0
        ;;
      *KEY_VOLUMEDOWN*DOWN*|*"0001 0072 00000001"*)
        CHOSEN="DOWN"
        sleep 1 2>/dev/null || true
        return 0
        ;;
    esac
  done
}

# Resolve physical (boot / vendor_boot) or logical (system_dlkm / vendor_dlkm / vendor / odm) block device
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
    # Attempt to map logical partition via dmctl/lptools if unmapped in recovery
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
      "/dev/block/by-name/${PNAME}${SLOT}" \
      "/dev/block/bootdevice/by-name/${PNAME}${SLOT}" \
      "/dev/block/by-name/${PNAME}" \
      "/dev/block/bootdevice/by-name/${PNAME}"; do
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
  # Safely unmount any active mountpoints pointing at this partition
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

# Stream full partition image from ZIP directly to block device & verify exact SHA-256 readback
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

# Surgical 4K raw block slice updater for vendor (52 KiB) & odm (40 KiB)
# Pre-flight validates every slice matches EITHER v7.10 OR 6.12.119 before touching a single byte!
apply_surgical_slices() {
  LABEL="$1"
  DEV="$2"
  SLICE_FILE="$3"
  MODE="$4"  # "612" or "v710"

  ui_print "- Verifying $LABEL baseline blocks before patching..."
  while IFS=' ' read -r BLK_OFF BLK_CNT SHA_V710 SHA_612 ENT_V710 ENT_612; do
    [ -z "$BLK_OFF" ] && continue
    case "$BLK_OFF" in \#*) continue ;; esac
    CUR_SHA="$(dd if="$DEV" bs=4096 skip="$BLK_OFF" count="$BLK_CNT" 2>/dev/null | sha256_of_stdin)"
    if [ "$CUR_SHA" != "$SHA_V710" ] && [ "$CUR_SHA" != "$SHA_612" ]; then
      abort "$LABEL block $BLK_OFF ($BLK_CNT blks) matches neither v7.10 nor 6.12.119! Refusing to patch unknown ROM."
    fi
  done < "$SLICE_FILE"

  ui_print "- Patching $LABEL ($MODE surgical EROFS slices)..."
  while IFS=' ' read -r BLK_OFF BLK_CNT SHA_V710 SHA_612 ENT_V710 ENT_612; do
    [ -z "$BLK_OFF" ] && continue
    case "$BLK_OFF" in \#*) continue ;; esac
    if [ "$MODE" = "612" ]; then
      TGT_SHA="$SHA_612"
      TGT_ENT="$ENT_612"
    else
      TGT_SHA="$SHA_V710"
      TGT_ENT="$ENT_V710"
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
# MAIN INTERACTIVE FLOW
# ==============================================================================
check_device
set_progress 0.05

ui_print "========================================"
ui_print " Tarostream Kernel 6.12.119 Installer"
ui_print " Xiaomi 15 (dada) | ColorOS 17 V6 v7.10"
ui_print " Active Slot: ${SLOT}"
ui_print "========================================"
ui_print " "
ui_print " [VOL UP]   Install Kernel 6.12.119"
ui_print " [VOL DOWN] Restore Original Kernel 6.6.163 (v7.10)"
ui_print " "
ui_print " Press Volume Up or Volume Down (30s timeout -> Install)..."

choose_vol 30 UP
ACTION="$CHOSEN"
set_progress 0.10

if [ "$ACTION" = "UP" ]; then
  MODE="612"
  ui_print "=> Selected: Install Kernel 6.12.119-4k-tarostream"
  ui_print " "
  ui_print " Select Root Implementation:"
  ui_print " [VOL UP]   BakaSU (tarostream default, v4.2.0-rc3 / 35289)"
  ui_print " [VOL DOWN] KernelSU (v3.3.1-61 / 32741)"
  ui_print " "
  ui_print " Press Volume Up or Volume Down (30s timeout -> BakaSU)..."

  choose_vol 30 UP
  if [ "$CHOSEN" = "UP" ]; then
    ROOT_CHOICE="bakasu"
    BOOT_ENTRY="payload/612/boot_bakasu.img"
    BOOT_BYTES="$SHA_612_BOOT_BAKASU_BYTES"
    BOOT_SHA="$SHA_612_BOOT_BAKASU"
    ui_print "=> Selected Root: BakaSU (35289)"
  else
    ROOT_CHOICE="kernelsu"
    BOOT_ENTRY="payload/612/boot_ksu.img"
    BOOT_BYTES="$SHA_612_BOOT_KSU_BYTES"
    BOOT_SHA="$SHA_612_BOOT_KSU"
    ui_print "=> Selected Root: KernelSU (32741)"
  fi
  set_progress 0.15

  ui_print " "
  ui_print " Select GPU Profile for 6.12.119:"
  ui_print " [VOL UP]   Normal / Stock GPU (vendor_boot_stock)"
  ui_print " [VOL DOWN] Undervolt/OC GPU (vendor_boot_uvoc, 1100MHz)"
  ui_print " "
  ui_print " Press Volume Up or Volume Down (30s timeout -> UVOC GPU)..."

  choose_vol 30 DOWN
  if [ "$CHOSEN" = "UP" ]; then
    GPU_CHOICE="stock"
    VBOOT_ENTRY="payload/612/vendor_boot_stock.img"
    VBOOT_BYTES="$SHA_612_VBOOT_STOCK_BYTES"
    VBOOT_SHA="$SHA_612_VBOOT_STOCK"
    ui_print "=> Selected GPU: Normal / Stock OPP"
  else
    GPU_CHOICE="uvoc"
    VBOOT_ENTRY="payload/612/vendor_boot_uvoc.img"
    VBOOT_BYTES="$SHA_612_VBOOT_UVOC_BYTES"
    VBOOT_SHA="$SHA_612_VBOOT_UVOC"
    ui_print "=> Selected GPU: Undervolt/OC (speed_bin=232 1100MHz TURBO)"
  fi

  SYSDLKM_ENTRY="payload/612/system_dlkm.img"
  SYSDLKM_BYTES="$SHA_612_SYSDLKM_BYTES"
  SYSDLKM_SHA="$SHA_612_SYSDLKM"
  VDLKM_ENTRY="payload/612/vendor_dlkm.img"
  VDLKM_BYTES="$SHA_612_VDLKM_BYTES"
  VDLKM_SHA="$SHA_612_VDLKM"
else
  MODE="v710"
  ROOT_CHOICE="v710-orig"
  ui_print "=> Selected: Restore Original Kernel 6.6.163 (v7.10)"
  ui_print " "
  ui_print " Select v7.10 GPU Profile to Restore:"
  ui_print " [VOL UP]   Stock GPU (v7.10 vendor_boot_stock)"
  ui_print " [VOL DOWN] Undervolt/OC GPU (v7.10 vendor_boot_uvoc) [Default]"
  ui_print " "
  ui_print " Press Volume Up or Volume Down (30s timeout -> v7.10 UVOC)..."

  choose_vol 30 DOWN
  if [ "$CHOSEN" = "UP" ]; then
    GPU_CHOICE="stock"
    VBOOT_ENTRY="payload/v710/vendor_boot_stock.img"
    VBOOT_BYTES="$SHA_V710_VBOOT_STOCK_BYTES"
    VBOOT_SHA="$SHA_V710_VBOOT_STOCK"
    ui_print "=> Restoring v7.10 Stock GPU (vendor_boot_stock)"
  else
    GPU_CHOICE="uvoc"
    VBOOT_ENTRY="payload/v710/vendor_boot_uvoc.img"
    VBOOT_BYTES="$SHA_V710_VBOOT_UVOC_BYTES"
    VBOOT_SHA="$SHA_V710_VBOOT_UVOC"
    ui_print "=> Restoring v7.10 Undervolt/OC GPU (vendor_boot_uvoc)"
  fi

  BOOT_ENTRY="payload/v710/boot.img"
  BOOT_BYTES="$SHA_V710_BOOT_BYTES"
  BOOT_SHA="$SHA_V710_BOOT"
  SYSDLKM_ENTRY="payload/v710/system_dlkm.img"
  SYSDLKM_BYTES="$SHA_V710_SYSDLKM_BYTES"
  SYSDLKM_SHA="$SHA_V710_SYSDLKM"
  VDLKM_ENTRY="payload/v710/vendor_dlkm.img"
  VDLKM_BYTES="$SHA_V710_VDLKM_BYTES"
  VDLKM_SHA="$SHA_V710_VDLKM"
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

# Apply surgical vendor & odm first (fastest + acts as ROM compatibility safety guard!)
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
  ui_print " SUCCESS: Restored Original v7.10 (6.6.163)"
  ui_print " GPU: ${GPU_CHOICE} | All 6 partitions bit-exact!"
fi
ui_print "========================================"

cleanup
exit 0
