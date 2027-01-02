/* OG60 录像单次对焦。仅在原厂已结束第二次扫描时复核起点峰，沿用原厂制动与行程控制。 */
typedef unsigned U;
#define B(a) (*(volatile unsigned char*)(a))
#define H(a) (*(volatile short*)(a))
#define W(a) (*(volatile U*)(a))
#define M 0x86ef0c
#define AF 0x32aca70
/* 限于记录中的单点 OG60，采样、目标和原始位置一致。 */
static U active(void){
    return B(0x2a449b8)==2 && B(0x1c97f24)==8 && B(0x1c97f26)==6 && !B(0x1c97f28)
        && H(0x3546708)==56 && B(M+120)==2 && B(M+121)==B(AF+0xf64);
}
/* 1049 和 1065 的回扫没有超越起点峰，原目标却跨出 500 单位。仅在最终分派时采用同峰实测位置。 */
__attribute__((section(".near"))) void select_peak(U gate,U state,U flags){
    if(!gate && state==15 && active() && B(AF+0xf11)==2 && !B(M+130) && B(M+134)==1){
        U idx=(H(M)-1)&7, trace=0x86d600+idx*24;
        int origin=H(AF+0xf0c), fb=H(trace+2), gap=H(AF+0xf20)-fb;
        U init=W(M+12), peak=W(M+16), now=W(AF+0xf78);
        if(H(M+28+idx*12)==origin && H(M+22)>=8 && B(trace+10)<=2 && !(B(trace+23)&2)
           && fb>=H(AF+12) && fb<=H(AF+14) && fb-origin>=-64 && fb-origin<=64
           && gap>480 && gap<=1280 && peak && W(trace+12)==peak && init>=peak-(peak>>3)
           && init<=peak+(peak>>3) && now && now<peak){
            H(M+20)=fb;
            H(trace+4)=fb;
            B(M+130)=2;
        }
    }
    ((void(*)(U,U,U))0x870a04)(gate,state,flags);
}
