ENTRY(touch_recv)
PHDRS { app PT_LOAD FLAGS(7); }
SECTIONS { .text 0xec5000 : { *(.text*) *(.rodata*) *(.data*) } :app
.bss (NOLOAD) : { *(.bss*) } :app
ASSERT(. <= 0xed0000,"touch too large")
pro_card_lut_set_folder = 0xe80694; pro_card_lut_shown = 0xe80730;
/DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) } }