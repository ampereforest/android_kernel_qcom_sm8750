### AnyKernel3 Ramdisk Mod Script
## osm0sis @ xda-developers
## tarostream 6.12.119 GKI Drop-In Installer (Xiaomi 15 dada / SM8750)

### AnyKernel setup
properties() { '
kernel.string=tarostream 6.12.119 (__ROOT_NAME__ + SUSFS + NoMount + DroidSpaces)
do.devicecheck=0
do.modules=0
do.systemless=0
do.cleanup=1
do.cleanuponabort=0
do.check_boot_version=0
device.name1=dada
device.name2=PLZ110
device.name3=
device.name4=
device.name5=
supported.versions=
supported.patchlevels=
supported.vendorpatchlevels=
keycheck.timeout=10
'; } # end properties

### AnyKernel install
block=boot
is_slot_device=auto
ramdisk_compression=auto
patch_vbmeta_flag=auto
no_magisk_check=1

. tools/ak3-core.sh

ui_print " "
ui_print "=============================================="
ui_print "  tarostream 6.12.119 — Xiaomi 15 (dada)"
ui_print "  ColorOS 17 V6 Port MOD v7.10"
ui_print "  __ROOT_NAME__ + SUSFS + NoMount + DroidSpaces"
ui_print "=============================================="
ui_print " "

dump_boot
write_boot
