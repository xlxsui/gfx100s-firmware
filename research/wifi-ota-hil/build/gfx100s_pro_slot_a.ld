
PHDRS {
  mtbl   PT_LOAD FLAGS(6);
  tramp  PT_LOAD FLAGS(7);
  disp   PT_LOAD FLAGS(6);
  icond  PT_LOAD FLAGS(6);
  imm    PT_LOAD FLAGS(7);
  app    PT_LOAD FLAGS(7);
}
SECTIONS {
  .pro_menu_tables 0x00860000 : {
    KEEP(*(.pro_menu_tables))
  } :mtbl
  ASSERT(. <= 0x00880000, "ERROR: .pro_menu_tables exceeds 128 KiB!")

  .pro_fsim_lut_buf 0x00880000 (NOLOAD) : {
    *(.pro_fsim_lut_buf*)
  }
  ASSERT(. <= 0x00890000, "ERROR: .pro_fsim_lut_buf exceeds 64 KiB!")

  .pro_trampolines 0x00898000 : {
    KEEP(*(.pro_trampolines))
  } :tramp
  ASSERT(SIZEOF(.pro_trampolines) == 0x1000, "ERROR: .pro_trampolines must be 4096 B!")

  .pro_dispatch_ab 0x00899000 : {
    KEEP(*(.pro_dispatch_ab))
  } :disp
  ASSERT(SIZEOF(.pro_dispatch_ab) == 0x0c00, "ERROR: .pro_dispatch_ab must be 3072 B!")

  .pro_icon_descs 0x00899c00 : {
    KEEP(*(.rodata.g_pro_icon_descs))
    . = 0x00899e00;
  } :icond
  ASSERT(SIZEOF(.pro_icon_descs) == 0x0200, "ERROR: .pro_icon_descs must be 512 B!")

  .pro_shared_state 0x0089a000 (NOLOAD) : {
    *(EXCLUDE_FILE(*unified_pro_usbc_dwc3_uvc.o *unified_pro_raw_mjpeg_rec.o *unified_pro_audio_wm8962_dsp.o) .pro_shared_state*)
    ASSERT(. <= 0x0089a780, "ERROR: base .pro_shared_state collides with 0x0089A780!")
    . = 0x0089a800;
    *unified_pro_usbc_dwc3_uvc.o(.pro_shared_state*)
    *unified_pro_raw_mjpeg_rec.o(.pro_shared_state*)
    *unified_pro_audio_wm8962_dsp.o(.pro_shared_state*)
  }
  ASSERT(. <= 0x0089e000, "ERROR: .pro_shared_state overlaps 0x0089E000!")
  ASSERT(. <= 0x0089f000, "ERROR: .pro_shared_state exceeds 20 KiB!")

  .immutable 0x0089f000 : {
    KEEP(*(.pro_immutable))
  } :imm
  ASSERT(. <= 0x0089f700, "ERROR: .immutable exceeds 1792 B!")

  .app 0x00e80000 : {
    *(.text.trampolines)
    *(.text .text.*)
    *(.rodata*)
    *(.data*)
    *(.bss* COMMON)
  } :app
  ASSERT(SIZEOF(.app) <= 0x00080000, "ERROR: .app exceeds 512 KiB!")

  /DISCARD/ : { *(.ARM.exidx*) *(.ARM.attributes*) *(.comment*) *(.note*) *(.pro_icon_descs) }
}
