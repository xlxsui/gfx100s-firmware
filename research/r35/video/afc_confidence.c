/* GFX100S S6C3。原厂单窗选择后，采纳前检查分区一致性与镜头反馈突变。
 * 仅 OG 高速视频待机 AF-C 生效。原厂继续生成镜头动作和复查。 */
typedef unsigned U;
#define W(a) (*(volatile U*)(a))
#define B(a) (*(volatile unsigned char*)(a))
#define H(a) (*(volatile unsigned short*)(a))
typedef struct {
    U rate,xy,tick,unstable,waiting;
    int pos,goal,candidate;
} Follow;
static Follow prev={.rate=~0u};

/* 判断当前反馈与前一帧已下发目标是否相容，跳变时等一小段新测量。 */
static int use_sample(U rate,U item){
    U now=W(0x5c104),xy=W(0x1c91610);
    int pos=(short)H(0x1a3c24c),goal=(short)H(0x2c4d71c);
    int dest=(short)H(item+16);
    int same=prev.rate==rate && prev.xy==xy && now-prev.tick<=12;
    if(!same)prev.unstable=0;
    /* 3798：近点保持 6021，反馈瞬间跳到 -500，但目标仍在 6036 附近。 */
    if(same && !prev.unstable && (U)(pos-prev.pos+2047)>=4095 &&
       (U)(goal-prev.goal+112)<=224 && (U)(prev.pos-prev.goal+112)<=224)
        prev.unstable=now;
    if((U)(pos-goal+112)<=224 || now-prev.unstable>=25)prev.unstable=0;
    int weak=B(item+0x2bb)==48 && (U)(dest-pos+111)>=223;
    int agree=same && prev.waiting && (U)(dest-prev.candidate+112)<=224;
    prev=(Follow){rate,xy,now,prev.unstable,weak,pos,goal,dest};
    return !prev.unstable && (!weak || agree);
}

/* 使用原厂拒绝状态，同时让选择序号、候选位及随后读取的头部一致。 */
__attribute__((section(".entry"))) U select_action(U ctx,U m){
    U pick=((U(*)(U,U))0x23d9834)(ctx,m);
    U rate=B(0x1c97f26),item=m+12;
    if(B(0x2a449b8)!=1 || B(0x1cbfc98)!=3 || H(0x3546708)!=270 ||
       B(0x1c97f24)!=8 || B(0x1c97f28) || rate-5>1 || H(0x2da496e)!=4 ||
       B(m+6)!=1 || pick || W(m) || W(item)){
        if(prev.rate!=~0u)prev.rate=~0u;
        return pick;
    }
    if(use_sample(rate,item))return pick;
    W(m)=W(item)=2;W(item+0x1c)|=512;
    return 255;
}
