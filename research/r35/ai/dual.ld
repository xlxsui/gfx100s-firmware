/* GFX100S 2.13 V4.0 Dual-Core Full-Color AI AF Memory Layout (strictly ascending VAs for ld.lld!)
 *   - .text    @ 0x00EC0000..0x00ED0000 (16 KB verified zero code region)
 *   - .bss     @ 0x04914100..0x04920000 (47.7 KB NOLOAD shared lock-free handoff + tracker state)
 *   - .rodata  @ 0x04AC5000..0x04AE4000 (144 KB silicon-proven zero INT8 weight region)
 *   - .ws_c1   @ 0x04AE4000..0x04B0A000 (152 KB NOLOAD Core 1 dedicated scratchpad; 0 B in FFBOOT.BIN!)
 *   - .ws_c3   @ 0x04B0A000..0x04B30000 (152 KB NOLOAD Core 3 dedicated scratchpad; 0 B in FFBOOT.BIN!)
 */
PHDRS {
    code  PT_LOAD FLAGS(5);
    bss   PT_LOAD FLAGS(6);
    ro    PT_LOAD FLAGS(4);
    bssc1 PT_LOAD FLAGS(6);
    bssc3 PT_LOAD FLAGS(6);
}
SECTIONS {
    .text 0x00EC0000 : { *(.text*) } :code
    ASSERT(. <= 0x00ED0000, "AI V4.0 code exceeds 16KB 0x00ED0000 limit")

    .bss 0x04914100 (NOLOAD) : { *(.bss*) *(COMMON) } :bss
    ASSERT(. <= 0x04920000, "AI V4.0 tracker bss exceeds 0x04920000 limit")

    .rodata 0x04AC5000 : { *(.rodata*) *(.data*) } :ro
    ASSERT(. <= 0x04AE4000, "AI V4.0 weights exceed 144KB 0x04AE4000 limit")

    .ws_c1 0x04AE4000 (NOLOAD) : { *(.ws_c1*) } :bssc1
    ASSERT(. <= 0x04B0A000, "AI V4.0 Core 1 workspace exceeds 152KB limit")

    .ws_c3 0x04B0A000 (NOLOAD) : { *(.ws_c3*) } :bssc3
    ASSERT(. <= 0x04B30000, "AI V4.0 Core 3 workspace exceeds 152KB limit")

    /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) }
}
