/* GFX100S S6C4 实验。保留 S6C3 的选窗判断，处理 OG 高速单窗的小偏差累积。 */
typedef unsigned U;
#define B(a) (*(volatile unsigned char*)(a))
#define H(a) (*(volatile unsigned short*)(a))
#define W(a) (*(volatile U*)(a))

/* 补回 S6C3 入口被替换的压栈指令。 */
__attribute__((naked,noinline)) static U original(U ctx,U m){
    __asm__ volatile("push {r3-r11,lr}\nldr pc,=0xedd804");
}

/* 单窗至少 40 个有效分区聚在一组，且位置和估计都接近参考值时，复用参考。
 * 偏差超出范围和多窗沿用 S6C3 的返回。 */
__attribute__((section(".entry"))) U select_action(U ctx,U m){
    U pick=original(ctx,m);
    U item=m+12;
    if(pick || B(0x2a449b8)!=1 || B(0x1cbfc98)!=3 || H(0x3546708)!=270 ||
       B(0x1c97f24)!=8 || B(0x1c97f28) || (U)(B(0x1c97f26)-5)>1 ||
       H(0x2da496e)!=4 || B(m+6)!=1 || W(m) || W(item))return pick;
    int pos=(short)H(0x1a3c24c),ref=(short)H(0x32ad97c);
    int est=(short)H(item+16);
    if(B(item+0x2b8)>=40 && B(item+0x2ba)==1 &&
       (U)(pos-ref+96)<=192 && (U)(est-ref+96)<=192){
        H(item+16)=ref;
        ++W(0xedff80);
    }
    return pick;
}
