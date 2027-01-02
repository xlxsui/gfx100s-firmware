osd_is_hidden       = 0x03C4FF8C;
osd_rect_x          = 0x03C3D194;
osd_rect_y          = 0x03C3D2B4;
osd_scale_x         = 0x03C478B8;
osd_scale_y         = 0x03C47914;
osd_prep_line       = 0x03C31A80;
osd_commit          = 0x03BF6160;

draw_crop_box_entry = 0x03eb8980;
backup_get_01021470 = 0x01021470;
backup_set_01021450 = 0x01021450;
fn_redraw_020df320 = 0x020DF320;
fn_noop_020df328 = 0x020DF328;
can_exec_ret_020e2718 = 0x020E2718;
SECTIONS {
 .tail 0x020b7194 : { *(.text.crop_fn_tail) }
 .cycle 0x020df2bc : { *(.text.crop_fn_main) }
 .allow 0x020e2e60 : { *(.text.crop_fn_allow) }
 .badge 0x03eb9880 : { *(.text.pet_osd_wrap) *(.text*) *(.rodata*) }
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) }
}