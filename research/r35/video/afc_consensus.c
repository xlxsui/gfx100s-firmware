/* GFX100S 2.13 视频待机。OG 高速单窗在无一致组时复核孤立的大跳变。 */
typedef unsigned U;
#define W(a) (*(volatile U*)(a))
#define B(a) (*(volatile unsigned char*)(a))
#define H(a) (*(volatile unsigned short*)(a))
typedef struct { U xy,rate,when; int delta; } Pending;
static Pending pending={.rate=~0u};

/* 仅在原厂单候选选中后按同落点、同方向的下一次估计复核。保留多目标分派。 */
__attribute__((section(".entry"))) U select_action(U ctx,U m){
    U picked=((U(*)(U,U))0x23d9834)(ctx,m);
    U rate=B(0x1c97f26),item=m+12;
    if(B(0x2a449b8)!=1 || B(0x1cbfc98)!=3 || H(0x3546708)!=270 ||
       B(0x1c97f24)!=8 || B(0x1c97f28) || rate<5 || rate>6 || H(0x2da496e)!=4)
        return picked;
    if(picked || B(m+6)!=1 || W(m)!=0 || W(item)!=0 || B(item+0x2bb)!=48){
        pending.rate=0;
        return picked;
    }
    int delta=(short)H(item+0x10)-(short)H(0x1a3c24c);
    if(delta<768 && delta> -768){
        pending.rate=0;
        return picked;
    }
    U xy=W(0x1c91610),now=W(0x5c104);
    U same=rate==pending.rate && xy==pending.xy && now-pending.when<=12 &&
           ((delta>0)==(pending.delta>0));
    pending=(Pending){xy,rate,now,delta};
    if(same)return picked;
    /* 对齐原厂拒绝路径，同时影响选窗和随后写入历史的候选状态。保留原始分支号。 */
    W(m)=2;W(item)=2;W(item+0x1c)|=0x200;
    return 255;
}
