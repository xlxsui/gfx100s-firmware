/* OG60 AF-S 试探方向对照。只对录像中首次有效正向小步、同窗口同通道评分上升的情况选向。 */
typedef unsigned U;
#define U8(a) (*(volatile unsigned char *)(a))
#define S8(a) (*(volatile signed char *)(a))
#define S16(a) (*(volatile short *)(a))
#define W(a) (*(volatile U *)(a))
#define AF 0x32aca70
#define M 0x86ef0c
#define LCD 0xecfd68
/* 只保留同一次试探末尾四个不同时刻的升分情况。 */
static volatile U previous_tick=~0u, rises=0x100;
 /* 在原厂准备将轮次从零加一前选择首扫方向，沿用原有的分数采集和镜头行程。 */
__attribute__((section(".probe"))) void pick(void){
    ((void(*)(void))0x870480)();
    if(U8(M+0x78)!=2 || U8(0x2a449b8)!=2 || U8(0x1c97f28) ||
       U8(0x1c97f26)!=6 || S16(0x3546708)!=0x38 || !U8(M+0x7a) || U8(AF+0xf11)) return;
    U init=W(M+12), now=W(AF+0xf78);
    int delta=S16(AF+0x1a)-S16(AF+0xf0c);
    U tick=W(0x5c104);
    if(tick-previous_tick>12 || delta<8 || delta>128)rises=0;
    if(tick!=previous_tick){
        previous_tick=tick;
        rises=((rises<<1)|(init && now>init && now-init>(init>>6)))&15;
    }
    if(!U8(AF+0x26d) || U8(AF+1)!=1)return;
    int side=S8(AF+0x18),last=S8(AF+0x19);
    /* 940 和 964 均在前一目标落点分数显著下滑后发生。
     * 末帧有回落时，连续两次仍高于起点 1/64 才采信。
     * 仅从刚完成且评分稳定的同一位置出发，允许省略试探后的反向首扫。 */
    U requests=(unsigned short)S16(M),slot=(requests-2)&7;
    U trace=0x86d600+24*slot;
    int offset=S16(AF+0xf0c)-S16(M+32+12*slot);
    U peak=W(trace+12),landed=W(trace+16);
    U ready=requests>1 && (U8(trace+23)&48)==16 && peak && landed>=peak-(peak>>2)
        && offset>=-64 && offset<=64;
    U use=ready && side==-1 && init && now>init && (now-init>(init>>5) || (rises&3)==3)
        && delta>=8 && delta<=128 && U8(M+0x79)==U8(AF+0xf64);
    rises=0;
    if(use) S8(AF+0x18)=1;
    /* 仅在 CI 双点试验期间回传，不调用文件系统。 */
#ifndef AF_SD
    if(W(0xedbddc)==23 && W(LCD+4)==0x31544641 && W(0xedbe10+60)){
        W(LCD+52)=init;W(LCD+56)=now;W(LCD+60)=ready;
        W(LCD+64)=((U)delta<<16)|((last&255)<<8)|(side&255);
        W(LCD+68)=0x41460000|use|(U8(AF+0xf64)<<8);
    }
#endif
}

/* 只在原厂结束本段、已完成制动决定的回调内保留首扫峰值，扫描途中不请求停扫。 */
__attribute__((section(".turn"))) U turn(U limit,U pass){
    U stop=((U(*)(U,U))0x870844)(limit,pass);
    if(stop || pass!=1 || U8(M+0x78)!=2 || U8(0x2a449b8)!=2 ||
       U8(0x1c97f28) || U8(0x1c97f26)!=6 || S16(0x3546708)!=0x38 ||
       U8(M+0x86)!=1 || U8(M+0x79)!=U8(AF+0xf64) || !U8(AF+0x28e))return stop;
    U slot=(S16(M)-1)&7, trace=0x86d600+24*slot;
    U init=W(M+12), peak=W(M+16), now=W(AF+0xf78);
    int origin=S16(AF+0xf0c),fb=S16(trace+2),dist=fb-origin;
    if(!init || !peak || !now || now>(peak>>1) || W(trace+12)!=peak ||
       origin!=S16(M+28+slot*12) || fb<S16(AF+12) || fb>S16(AF+14) ||
       S16(M+22)<6 || (U8(trace+23)&2))return stop;
    /* 只接受正向首扫中明显高于起点的强峰。 */
    U crossed=dist>112 && S16(AF+0x1a)>fb+256 && (peak>>1)>init;
    if(!crossed)return stop;
    S16(M+20)=fb;S16(trace+4)=fb;U8(M+0x82)=2;
#ifndef AF_SD
    if(W(0xedbddc)==23 && W(LCD+4)==0x31544641 && W(0xedbe10+60))
        W(LCD+60)=0x53000000|(2u<<16)|(fb&65535);
#endif
    return 1;
}
