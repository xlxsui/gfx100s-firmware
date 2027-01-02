/* GFX100S S6C4 双引擎。仅复用本轮原厂眼搜索和现有检测任务，镜头分派保持原样。 */
#include "ai_models.h"
#define W(a) (*(volatile u32 *)(a))
#define B(a) (*(volatile u8 *)(a))
#define R(n) W(0x4930000u+(n))
#define GROUP 0x810
#define PARENT 0x344
#define SUBJECT 0x811
volatile u32 engine, active, subject;
volatile u8 pet_model;
static u32 last, age, fresh;
volatile u32 scans, reviews, skips, refined, fallback;

/* 新菜单复用 LUT 模块的通用入口，未处理项尾调用原分派。 */
int menu_pred(u32 g,u32 v,u32 c,u32 d) {
    if(g==SUBJECT || (g==9 && v==PARENT+1))return engine?0:1;
    if(g==GROUP || (g==9 && v==PARENT)) return 0;
    return ((int(*)(u32,u32,u32,u32))0xe80000)(g,v,c,d);
}
/* 返回当前选择，默认 XP4。 */
int menu_get(u32 g,u32 arg,u32 c,u32 d) {
    if(g==SUBJECT)return subject;
    if(g==GROUP)return engine;
    return ((int(*)(u32,u32,u32,u32))0xe80028)(g,arg,c,d);
}
/* 使用菜单已有的即时生效路径。 */
int menu_gate(u32 kind,u32 g,u32 v,u32 d){
    if(g==GROUP || g==SUBJECT)return kind==1;
    if(g==9 && (v==PARENT || v==PARENT+1))return 0;
    return ((int(*)(u32,u32,u32,u32))0xe80050)(kind,g,v,d);
}
/* 仅改变本次启动的意向值，下一次请求统一切换。 */
int menu_commit(u32 g,u32 v,u32 c,u32 d){
    if(g==SUBJECT){subject=v==1;return 0;}
    if(g==GROUP){engine=v==1;return 0;}
    if(g==9 && (v==PARENT || v==PARENT+1))return 0;
    return ((int(*)(u32,u32,u32,u32))0xe80078)(g,v,c,d);
}
/* 对齐机身人脸、眼优先和休眠设置。 */
static int enabled(void){return B(0x1c982b7)==1 && B(0x1c982b9) && !B(0x1c9845d);}
/* 每个请求只使用一种引擎，XP4 原样进入 AF5。 */
u32 plan(u32 open){
    u32 old=active;
    active=engine && enabled();
    if(!active)return ((u32(*)(u32))0x85df78)(open);
    u32 prior=((u32(*)(u32))0x897200)(open);
    u32 now=W(0x4abec1c);
    if(!old || pet_model!=subject || !R(0) || !R(24) || now<age || last!=R(0x124)){
        pet_model=subject;
        ai_tracker_v4_reset((R(28)+32768)>>16,(R(32)+32768)>>16);
        fresh=1;
    }
    age=now;
    return prior;
}
/* AF5 特有的局部窗口掩码只在 XP4 模式执行。 */
__attribute__((naked)) void mask(void){
    __asm__ volatile("ldr r0,=active\nldr r0,[r0]\ncmp r0,#0\nldreq pc,=0x85e888\nmovw r0,#0x6408\nbx lr");
}
/* AI 对完整取景帧推理，量化到厂商候选池的十二档尺寸。 */
void pool(u8 *p,const u32 *work,void (*finish)(u8*,const u32*)){
    if(!active){((void(*)(u8*,const u32*,void(*)(u8*,const u32*)))0x85e148)(p,work,finish);return;}
    const u8 *img=(const u8*)W(0x4abec14);
    static const u16 sizes[]={32,40,51,64,81,102,128,161,203,256,323,406};
    if(img && enabled() && R(0x120) && R(0x124)!=last && p[0]<=16){
        last=R(0x124);p[0]=0;
        if(!R(64)){
            ++scans;
            ai_tracker_v4_c1_step(img,(R(28)+32768)>>16,(R(32)+32768)>>16,W(0x5c104),B(0x1c982b9));
            if(g_c1_to_c3.valid){
                int k=0;
                while(k<11 && 2*g_c1_to_c3.face_h>sizes[k]+sizes[k+1])++k;
                int w=sizes[k],x=g_c1_to_c3.face_cx-w/2,y=g_c1_to_c3.face_cy-w/2;
                if(x<1)x=1;
                if(y<1)y=1;
                if(x+w>=639)x=638-w;
                if(y+w>=479)y=478-w;
                u32 *r=(u32*)(p+4);
                r[0]=k;r[1]=work[8]<240?240:work[8];r[2]=x<<7;r[3]=y<<7;p[0]=1;
            }
        }
    }
    finish(p,work);
}
/* 同眼距离按当前人脸框宽度比较，支持歪头。 */
static int near(const u16 *a,const u16 *b,int tol){
    int x=a[0]-b[0],y=a[1]-b[1];
    return a[0] && a[1] && b[0] && b[1] && x*x+y*y<=tol*tol;
}
/* 仅在连续稳定且本帧原厂仍找到同眼时隔轮复用，向 C1 反馈当前测量。 */
static unsigned streak,prevseq,slot,mode;
static u16 prev[2];
int refine(const u16 *desc,u16 *out,const u8 *img){
    u32 seq=g_c1_to_c3.seq,now=W(0x5c104);
    int h=g_c1_to_c3.face_h,dx=desc[3]-g_c1_to_c3.face_cx,dy=desc[4]-g_c1_to_c3.face_cy;
    if(!enabled() || !img || !g_c1_to_c3.valid || now-g_c1_to_c3.tick>20 ||
        dx*dx+dy*dy>h*h/4)return 0;
    u16 ai[4]={0};
    unsigned core;
    __asm__ volatile("mrc p15,0,%0,c0,c0,5":"=r"(core));
    if((core&3)==1){
        for(int i=0;i<4;i++)ai[i]=g_c1_to_c3.out_eye[i];
        if(!ai[0]&&!ai[2])return 1;
    }else{
        int move=h/24+1;
        if(fresh || prevseq+1!=seq || mode!=g_c1_to_c3.eye_mode || g_c1_to_c3.c1_ran_eye)streak=0;
        fresh=0;prevseq=seq;mode=g_c1_to_c3.eye_mode;
        if(!pet_model && streak>=3 && g_c3_to_c1.status==1 && near(out+slot,prev,move)
           && near(out+slot,g_c3_to_c1.out_eye+slot,move)){
            out[2-slot]=out[3-slot]=0;
            g_c3_to_c1.tick=now;
            g_c3_to_c1.cx=g_c1_to_c3.face_cx;g_c3_to_c1.cy=g_c1_to_c3.face_cy;
            g_c3_to_c1.out_eye[slot]=out[slot];g_c3_to_c1.out_eye[slot+1]=out[slot+1];
            __asm__ volatile("dmb ish":::"memory");
            g_c3_to_c1.seq=seq;
            streak=2;++skips;return 1;
        }
        if(!g_c1_to_c3.c1_ran_eye)++reviews;
        ai_tracker_v4_c3_step(img,(const u8*)desc,ai,now);
    }
    int j=ai[0]?0:2;
    int ok=!pet_model && near(out+j,ai+j,desc[6]*17/100);
    if((core&3)!=1){
        streak=ok && slot==j && near(out+j,prev,h/24+1)?streak+1:0;
        slot=j;prev[0]=out[j];prev[1]=out[j+1];
    }
    if(ok){ai[j]=out[j];ai[j+1]=out[j+1];++refined;}else ++fallback;
    for(int i=0;i<4;i++)out[i]=ai[i];
    return 1;
}
/* 0x898434 位于原厂眼搜索返回处，沿用原保存现场与栈恢复。 */
__attribute__((naked)) void dispatch_eye(void){
    __asm__ volatile("ldr ip,=active\nldr ip,[ip]\ncmp ip,#0\nldreq pc,=0x898480\n"
        "cmp r5,#640\ncmpeq r7,#480\nbne 1f\nmov r0,r6\nmov r1,r4\nmov r2,r8\nbl refine\ncmp r0,#0\nbeq 1f\nldr r1,[r4]\nldr r2,[r4,#4]\norrs r1,r1,r2\nmovne r1,#1\nstr r1,[sp,#0x1c]\n"
        "1: ldr pc,=0x8984a4");
}
