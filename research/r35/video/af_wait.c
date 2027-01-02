/* GFX100S OG 视频 AF-S 起点测量。以定点清晰度和实际反馈决定是否可以开始原厂微动。 */
typedef unsigned U;
#define W(x) (*(volatile U*)(x))
#define B(x) (*(volatile unsigned char*)(x))
#define H(x) (*(volatile short*)(x))
#define AF 0x32aca70
#define M 0x86ef0c
typedef struct {U start, tick, last, n, channel;} Wait;
static volatile Wait sample={.start=~0u};

/* 保留原厂的 0x26、0x26c、0x28f 初值，原有测量结果及有效位只读。 */
__attribute__((naked,noinline)) static U contrast_step(void){
    __asm__ volatile(
    "push {r4,r5,r6,r7,fp,lr}\n add fp,sp,#20\n"
    "movw r3,#0xca70\n movt r3,#0x32a\n mov r2,#2\n strb r2,[r3,#0x26]\n"
    "mov r2,#1\n strb r2,[r3,#0x26c]\n mov r2,#0\n strb r2,[r3,#0x28f]\n"
    "movw ip,#0x6acc\n movt ip,#0x242\n bx ip");
}
/* 跳过换点后首帧的旧分数，只接收不同时间且清晰度有实际变化的同通道样本。 */
__attribute__((section(".start"))) U start(void){
    U now=W(0x5c104), channel=B(AF+0xf64),score=W(AF+0xf78);
    U idx=(H(M)-1)&7,stamp=(unsigned short)H(M+24+idx*12);
    int gap=H(0x1a3c24c)-H(AF+0xf0c);
    U rate=B(0x1c97f26);
#ifdef AF_ALL_OG
    U enabled=rate>=4 && rate<=6;
#else
    U enabled=rate==6;
#endif
    if(B(M+0x78)==2 && B(0x2a449b8)==2 && !B(0x1c97f28) &&
       enabled && H(0x3546708)==56 && !B(AF+0x26d) && B(AF+3)==14 &&
       B(AF+0x26c)==1 && gap>=-8 && gap<=8 && score){
        if(stamp!=sample.start || channel!=sample.channel || now-sample.tick>12){
            sample.n=0;sample.start=stamp;sample.channel=channel;
        }else if(now!=sample.tick && score!=sample.last){
            U diff=score>sample.last?score-sample.last:sample.last-score;
            sample.n=diff<=(score>>3)?sample.n+1:0;
        }
        sample.last=score;sample.tick=now;
        if(sample.n>=2 && (unsigned short)(now-stamp)>=8){
            W(M+12)=score;
            sample.n=0;
            return contrast_step();
        }
    }else sample.n=0;
    return ((U(*)(void))0x2426b70)();
}
