/* 录像单点 AF-S 框色同步。复用原厂第 9 组绘制队列，不改对焦状态、图像平面或显示缓存。 */
typedef unsigned U;
typedef unsigned char B;
#define H(a) (*(volatile unsigned short*)(a))
#define V(a) (*(volatile B*)(a))
#define M 0x86ef0c
static const B waiting[4]={195,195,195,255};

/* 记录上一轮单点绿色的首次请求时间，用来吸收半按命令入队前的短暂抢显。 */
#ifdef AF_FIRST_FRAME
static volatile U last=~0u,begin=~0u;
#endif
/* 只接管普通单点的绿色画笔，测量或回程中继续用原厂灰色。 */
__attribute__((used,noinline)) static const B *colour(const B *pen,U destination){
    if(destination!=0x1c9161e || pen[0] || pen[1]!=195 || pen[2] ||
       V(0x2a449b8)!=2 || V(0x1c97f24)!=8)return pen;
#ifdef AF_FIRST_FRAME
    U rate=V(0x1c97f26), aspect=V(0x1c97f28);
    /* 普通 4K50/60 与 OG30/50/60 共用命令；仅 OG60 有对应的收尾分数。 */
    if(!((rate==5 || rate==6) && (aspect==0 || aspect==2)) && !(rate==4 && !aspect))return pen;
#else
    if(V(0x1c97f26)!=6 || V(0x1c97f28))return pen;
#endif
    if(H(0x3546708)==56)return waiting;
#ifdef AF_FIRST_FRAME
    if(H(0x3546708)!=269)return pen;
#else
    if(H(0x3546708)!=269 || !H(M))return pen;
#endif
    U slot=(H(M)-1)&7;
    U a=M+24+slot*12;
    /* 仅看本次单次扫描的收尾。丢焦和到位分低于峰值一半时继续等待。 */
    unsigned short age=H(0x5c104)-H(a)-H(a+2);
#ifndef AF_FIRST_FRAME
    if(age<300 && H(a+2) && (V(0x86d600+24*slot+23)&32))return waiting;
#else
    if(rate==6 && !aspect && H(M) && H(a+2) && age<300){
        if(V(0x86d600+24*slot+23)&32)return waiting;
        if(age<25)return pen;
    }
    if(H(0x1c8897e)==0xc3c3){
        U now=*(volatile U*)0x5c104;
        if(now-last>12)begin=now;
        last=now;
        if(now-begin<10)return waiting;
    }
#endif
    return pen;
}
/* 接回原厂 RGB 装载，保留渲染器使用的三个寄存器和栈布局。 */
__attribute__((naked,section(".paint"))) void paint(void){
    __asm__ volatile("push {r1,r2,r3,lr}\n"
        "bl colour\n pop {r1,r2,r3,lr}\n ldrh ip,[r0]\n bx lr");
}
