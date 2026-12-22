/* GFX100S R15 的 AF5 适配，保留 tracking19、第四窗和原生候选池处理。 */
#include "af5.h"
typedef unsigned char U8;
typedef unsigned short U16;
typedef unsigned U;
#define R(off) (*(volatile U *)(0x04930000u+(off)))
#define W(addr) (*(volatile U *)(addr))
#define B(addr) (*(volatile U8 *)(addr))
static Af5 state;
static U last,previous_age; U local,mask;
static U16 desc[88],points[4];
static Face5 observations[16];
/* 读取原厂的脸眼开关，关闭时直接归还。 */
static int enabled(void){return B(0x01c982b7)==1&&B(0x01c982b9);}
/* 沿用第四窗的眼任务空闲判定和 R15 已迁移的入口。 */
static int eyes(const U8 *p,Face5 f){
    U epoch=W(0x490f944);
    if(epoch!=W(0x490f948))return 0;
    for(int i=0;i<88;i++)desc[i]=0;
    desc[3]=f.x+f.w/2;desc[4]=f.y+f.h/2;desc[6]=f.w;desc[7]=f.h;
    ((void(*)(U16*,U16*))0x025a3b44)(desc,points);
    ((void(*)(U16*,const U8*,U,U,U16*))0x025a7928)(desc,p,640,480,points);
    if(epoch!=W(0x490f944))return 0;
    int dx=points[0]-points[2],dy=__builtin_abs(points[1]-points[3]);
    if(points[0]&&points[1]&&points[2]&&points[3]&&dx*100>15*f.w&&dx*100<60*f.w&&dy*100<23*f.w)return 2;
    return points[0]||points[2];
}
/* 保留 V1.9 的决策，借用下一次空闲主链时隙执行一次局部确认。 */
U af5_plan(U open){
    U prior=((U(*)(U))0x8984c0)(open);
    int x=(R(28)+32768)>>16,y=(R(32)+32768)>>16;
    U age=W(0x4abec1c);
    local=0;
    if(!enabled()||!R(24)||!R(0)||age<previous_age||last!=R(0x124)){
        af5_reset(&state,x,y);
    }
    previous_age=age;
    if(!state.probe||R(0x40)||!enabled()||__builtin_abs(x-state.ax)>12||__builtin_abs(y-state.ay)>12)return prior;
    int left=state.pending.x+state.pending.w/2-160,top=state.pending.y+state.pending.h/2-120;
    mask=state.probe;local=1;
    R(56)=1;R(60)=0;R(64)=1;
    R(68)=left<0?0:left>320?320:left;
    R(72)=top<0?0:top>240?240:top;
    R(76)=320;R(80)=240;R(84)=2;
    return 0;
}
/* 复用当前请求的 DMA，不新增硬件调用，按融合分数保留邻近峰。 */
static Face5 *peak(const U *work,Face5 *result){
    const U *dma=(const U*)work[0];U best=94;
    for(U i=0;i<(work[1]&65535);i++){
        U a=dma[i*2],b=dma[i*2+1],pose=(b>>25)&7,k=b>>28;
        if(pose>4||k>=15)continue;
        U t=pose==0?2:pose<=2?4:6;
        U q=(work[t]*(a&0x3ffff)+work[t+1]*((a>>18)|((b&3)<<14)))>>6;
        if(q<=best)continue;
        const U *g=work+9+3*k;
        int w=g[0]/16,x=R(68)+(g[0]*((b>>2)&1023)+g[1])/512,y=R(72)+(g[0]*((b>>12)&511)+g[2])/512;
        if(w<12||w>240||__builtin_abs(x+w/2-state.pending.x-state.pending.w/2)*20>=11*state.pending.w||
           __builtin_abs(y+w/2-state.pending.y-state.pending.h/2)*20>=11*state.pending.h)continue;
        best=q;*result=(Face5){x,y,w,w};
    }
    return best>=95?result:0;
}
/* 在第四窗尾部接收原生池。使用原厂 0x1b4 字节步长，已有目标优先。 */
void af5_pool(U8 *pool,const U *work,void (*finish)(U8*,const U*)){
    static const int sizes[]={32,40,51,64,81,102,128,161,203,256,323,406};
    const U8 *im=(const U8*)W(0x4abec14);
    U now=R(0x124);
    if(enabled()&&R(0x120)&&im&&now!=last&&pool[0]<=16){
        last=now;
        int n=0,scale=local?2:1;
        for(int i=0;i<pool[0];i++){
            U *row=(U*)(pool+4+0x1b4*i);U k=row[0]&255;
            if(k>=12)continue;
            int w=sizes[k]/scale;
            if(R(64)&&!local)w=sizes[k]*R(76)/640;
            observations[n++]=(Face5){R(68)+(row[2]>>7)*R(76)/640,R(72)+((row[3]&65535)>>7)*R(80)/480,w,w};
        }
        Face5 weak,b;
        /* 专用复核帧只接受热图指向的脸，普通主链和 AF 三窗保持原池。 */
        Face5 *test=0;
        if(local&&state.probe){
            if(n){
                int best=0,distance=2000000;
                for(int i=0;i<n;i++){
                    Face5 v=observations[i],t=state.pending;
                    int dx=2*(v.x-t.x)+v.w-t.w,dy=2*(v.y-t.y)+v.h-t.h;
                    if(dx*dx+dy*dy<distance){distance=dx*dx+dy*dy;best=i;}
                }
                test=observations+best;state.attempt=2;
            }else test=peak(work,&weak);
            pool[0]=0;n=0;
        }
        int kind=af5_step(&state,im,(R(28)+32768)>>16,(R(32)+32768)>>16,observations,n,
                           test,eyes,&b);
        if(kind&&pool[0]<10&&(!R(64)||local)){
            int w=(b.w+b.h)*scale/2,k=0;
            while(k<11&&w*2>sizes[k]+sizes[k+1])k++;
            int x=(b.x+b.w/2-(int)R(68))*scale-sizes[k]/2;
            int y=(b.y+b.h/2-(int)R(72))*scale-sizes[k]/2;
            if(x>0&&y>0&&x+sizes[k]<640&&y+sizes[k]<480){
                U *row=(U*)(pool+4+0x1b4*pool[0]);
                row[0]=k;row[1]=work[8]<240?240:work[8];row[2]=x*128;row[3]=y*128;
                ++pool[0];
            }
        }
    }
    finish(pool,work);
}
