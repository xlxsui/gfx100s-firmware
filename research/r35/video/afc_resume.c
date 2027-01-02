/* GFX100S 2.13 复查任务在旧位置时，给父任务一次从新位置重新测量的机会。
 * 仅返回原厂调度选项，复查完成、异步等待、启动主路均由原厂处理。 */
typedef unsigned U;
#define B(addr) (*(volatile unsigned char *)(addr))
#define H(addr) (*(volatile unsigned short *)(addr))
#define W(addr) (*(volatile U *)(addr))
typedef struct { U rate,xy,begin,last,seq,moved; } Resume;
/* 状态跟随模块装入，首次调用以不同规格开始计时。 */
static Resume state={.rate=~0u};

/* 对应 0x023C4330。原判定含清除一次性标志的副作用，每次都先执行。 */
__attribute__((section(".entry"))) U select_action(U previous){
    U change=((U(*)(U))0x241b4e4)(previous);
    U rate=B(0x1c97f26);
    if(change || B(0x2a449b8)!=1 || B(0x1cbfc98)!=3 || H(0x3546708)!=270 ||
       B(0x1c97f24)!=8 || B(0x1c97f28) || rate<5 || rate>6 || H(0x2da496e)!=1){
        state.rate=0;
        return change;
    }
    U xy=W(0x1c91610),seq=H(0x2ab3946),now=W(0x5c104);
    /* 出现新历史、重新进入复查或读数中断，即从当前点重新计时。 */
    if(!xy || state.rate!=rate || state.seq!=seq || now-state.last>25){
        state=(Resume){rate,xy,now,now,seq,0};
        return 0;
    }
    state.last=now;
    if(xy!=state.xy){
        state.moved=state.xy!=0;
        state.xy=xy;state.begin=now;
    }
    if(!state.moved || now-state.begin<54 || !seq)return 0;
    state.moved=0;
    U record=0x2ab3954+((seq-1)%200)*0xab8;
    return B(record+0xa93)==2 && B(record+0x12)==255;
}
