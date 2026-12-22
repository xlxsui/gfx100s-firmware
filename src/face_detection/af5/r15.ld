/* R15 第四窗之后的扩展。代码与常量分离，数据复用 AF3 预留区尾部。 */
PHDRS { code PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); }
SECTIONS {
 .text 0x85c000 : { *(.text*) } :code
 ASSERT(. <= 0x860000, "AF5 代码跨入胶片资源")
 .rodata 0x4ac0000 : { *(.rodata*) *(.data*) } :data
 .bss (NOLOAD) : { *(.bss*) *(COMMON) } :data
 ASSERT(. <= 0x4b30000, "AF5 越过 AF3 的 RAM 预留范围")
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) }
}
