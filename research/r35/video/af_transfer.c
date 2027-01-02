/* GFX100S 录像 AF-S。换点后评分突降且短试探方向不明确时，优先向近处寻找主体。 */
typedef unsigned U;
#define B(a) (*(volatile unsigned char*)(a))
#define H(a) (*(volatile short*)(a))
#define W(a) (*(volatile U*)(a))
#define M 0x86ef0c
#define AF 0x32aca70
#define LCD 0xecfd68
/* 保留已有选向。仅在同一次录制、上一点实际到位后改变首扫顺序。 */
__attribute__((section(".transfer"))) void transfer(void){
    ((void(*)(void))0xedd000)();
    U rate=B(0x1c97f26);
    if(B(M+120)!=2 || B(0x2a449b8)!=2 || B(0x1c97f28) || rate<4 || rate>6 ||
       H(0x3546708)!=56 || !B(M+122) || B(AF+0xf11) || !B(AF+0x26d) || B(AF+1)!=1)return;
    U n=(unsigned short)H(M), prev=(n-2)&7,trace=0x86d600+24*prev;
    U init=W(M+12), now=W(AF+0xf78), peak=W(trace+12), landed=W(trace+16);
    int delta=H(AF+0x1a)-H(AF+0xf0c), gap=H(AF+0xf0c)-H(M+32+12*prev);
    unsigned short age=H(0x5c104)-H(M+24+12*prev);
    U valid=n>1 && age<1000 && (B(trace+23)&0xb0)==16 && landed>=(peak>>1) &&
        gap>=-64 && gap<=64 && delta>=8 && delta<=128 && B(M+121)==B(AF+0xf64);
    /* 当换点后的清晰度低于上一落点四分之一时，背景边缘可使微动下降约一成。 */
#ifdef AF_DEEP_DROP
    U tolerance=init<(landed>>2) ? init>>3 : init>>4;
#else
    U tolerance=init>>4;
#endif
#ifdef AF_WEAK_SUBJECT
    /* 换点后只剩不到八分之一的细节，微步下降常来自远景纹理。
     * 1453 和 1474 的首扫分别跌约两成和四分之一，继续向远会拾取背景峰。 */
    if(init<(landed>>3) && init<(peak>>3))tolerance=init/3;
#endif
    U change=valid && B(AF+0x18)==255 && init && init<peak/3 && init<(landed>>1) &&
             now>=init-tolerance;
    if(change) B(AF+0x18)=1;
#ifndef AF_SD
    /* 无线回放复用时序记录的五个备用字，停录后一次性带回。 */
    if(W(0xedbddc)==23 && W(LCD+4)==0x31544641 && W(0xedbe10+60)){
        W(LCD+52)=init;W(LCD+56)=now;W(LCD+60)=peak;W(LCD+64)=landed;
        W(LCD+68)=0x54000000|change|(valid<<1)|(B(AF+0x18)<<8)|((delta&255)<<16);
    }
#endif
}
