/* SPDX-License-Identifier: GPL-2.0-only
 * S6C4 照片取景手势桥。复用 3000LUT 的弹窗和曲线，文件交给原有读卡任务。
 */
#include <stdint.h>
#include "pro_curve.h"
#include "pro_lut_pick.h"
typedef uint32_t U;
extern void pro_card_lut_set_folder(U);
#define B(p) (*(volatile uint8_t*)(p))
#define W(p) (*(volatile U*)(p))
#define GET ((int(*)(U))0xe80d44)
#define SET ((int(*)(U,U))0xe80e40)
#define POLL ((void(*)(void))0xe80bdc)
#define REDRAW ((void(*)(U))0x1195ba0)
const U g_pro_card_reader=1;
static U awaiting;
static volatile U dirty,view;
/* 依据 3000LUT pro_live_assist 的取景请求协议，仅在手势更新后请求重绘。 */
static volatile U own;
volatile U frames,draws,geometry,drawn,curve_used,tone_calls;
/* 关机、原厂布局更新或已有显示请求时优先让出。 */
static int quiet(void){
    return view && !B(0x1cbfc9b) && B(0x1c924bc)!=1 && !B(0x290aa52)
        && W(0x18bca88) && !B(0x18a4574);
}
/* 已取得本帧锁时只交接一次，其他帧保留原厂等待。 */
int take_frame(void){
    if(own){own=0;return 0;}
    return ((int(*)(void))0x128375c)();
}
/* 在原任务空闲时用一次非阻塞取锁补画，收到正常请求优先返回原消息。 */
int wait_frame(U box,U *msg,int timeout){
    int (*recv)(U,U*,int)=(void*)0x12b6ee8;
    void (*post)(U)=(void*)0x12b6884;
    if(own){own=0;post(0x39);}
    while(dirty){
        if(quiet() && !((int(*)(U,int))0x12b6834)(0x39,0)){
            int rc=recv(box,msg,0);
            if(rc!=-50 || !quiet()){
                post(0x39);
                if(rc!=-50)return rc;
            }else{
                U *p=(U*)msg[2];
                p[0]=view;
                for(int i=1;i<7;i++)p[i]=0;
                p[5]=0x1250248;
                for(int i=0;i<4;i++)p[7+i]=W(0x18bca94+i*4);
                p[11]=B(0x18bcaa8)|((U)B(0x18bdb8d)<<8);
                *(uint16_t*)msg=0x178d;msg[1]=48;
                own=1;dirty=0;
                return 0;
            }
        }
        if(!view || B(0x1cbfc9b) || !W(0x18bca88)){dirty=0;break;}
        int rc=recv(box,msg,33);
        if(rc!=-50)return rc;
    }
    return recv(box,msg,timeout);
}

/* 对接本机已有的 3D LUT 加载器。 */
U gfx_pro_hwlut_cube_supported(void){return 1;}
/* 卡任务维护当前列表，不复制文件名。 */
U pro_card_lut_folder(void){return B(0xe98044);}
/* 获取当前目录的读取状态。 */
U pro_card_lut_ready(void){return B(0xe98045);}
/* 列表扫描完成后发布数量。 */
U pro_card_lut_count(void){return pro_card_lut_ready()?B(0xe98046):0;}
/* 复用 S6C4 已有的目录请求。 */
void pro_card_lut_scan(void){pro_card_lut_set_folder(pro_card_lut_folder());}
/* 从原菜单取得文件和目录编号。 */
U gfx_pro_native_menus_get_val(U n){return GET(n==57?0x80e:0x80d);}
/* 百分比显示与菜单十档保持一致。 */
U gfx_pro_lut_opacity_pct(void){return 10*W(0xe847ac);}
/* 松手才重新混合查找表。 */
void gfx_pro_lut_opacity_set_pct(U pct,U save){if(save)SET(0x80f,(pct+5)/10);}
/* 关闭时首次选择默认仅预览，保留已有照片应用选择。 */
void gfx_pro_lut_enable(void){if(!W(0xe9805c))W(0xe9805c)=1;}
/* 列表与 IQ 菜单共享选择值，只向后台送一次读请求。 */
void pro_card_lut_tfn(U folder,U slot){
    W(0xe98064)=folder;
    ((void(*)(U))0xe81084)(slot);
    awaiting=1;
}
/* 由现有读卡完成通知发布表与设置。 */
U pro_card_lut_tfn_done(void){
    POLL();
    U state=((U(*)(U))0xe807cc)(0);
    if(state==8)return 0;
    awaiting=0;
    return state?2:1;
}
/* 文件发布已在原任务完成，仅标记界面更新。 */
void gfx_pro_lut_mark(U folder,U slot){}
/* 界面更新由原厂 OSD 下一帧消费。 */
void gfx_pro_assist_refresh(void){
    static const U none[12];
    if(!dirty){dirty=1;((void(*)(U,U,const U*))0x12822c0)(0x17ff,48,none);}
}
/* 识别视频拨杆和菜单占用。 */
static int unavailable(void){return B(0x1cbfc98)!=3 || B(0x1b08a24) || (W(0x1cbf518)&0x4000000);}
/* 仅消费拍照取景的下滑、左滑及弹窗内部事件。 */
int handle_touch(U event,U *p){
    if(unavailable())return 0;
    if(gfx_pro_curve_open_now()){
        gfx_pro_curve_touch(event,p);
        if(!gfx_pro_curve_open_now())REDRAW(0);
    }else if(gfx_pro_lut_pick_open_now()){
        gfx_pro_lut_pick_touch(event,p);
    }else{
        if(event!=0xb012 && event!=0xb013)return 0;
        int dx=(int)p[1]-(int)p[3],dy=(int)p[2]-(int)p[4];
        if(dy>60 && dy>__builtin_abs(dx))return gfx_pro_lut_pick_swipe();
        if(dx< -100 && -dx>__builtin_abs(dy))return gfx_pro_curve_swipe();
        return 0;
    }
    return 1;
}
/* 保留原厂收件调用与返回状态，菜单、拨轮和普通触控继续原分派。 */
U touch_recv(U **req){
    U status=((U(*)(U**))0x21f848c)(req);
    if(status)return status;
    static U listed;
    if(awaiting || gfx_pro_lut_pick_open_now()){
        gfx_pro_lut_pick_poll();
        U ready=pro_card_lut_ready();
        if(ready!=listed)gfx_pro_assist_refresh();
        listed=ready;
    }else listed=0;
    if(gfx_pro_curve_open_now())gfx_pro_curve_poll();
    U ev=*req[1];
    if(ev>=0xb00c && ev<=0xb016 && handle_touch(ev,req[3])){
        *req[1]=*req[2]=0;
        for(int i=0;i<6;i++)req[3][i]=0;
    }
    return status;
}
/* 记录本帧的显示尺寸，菜单使用原厂绘图。 */
void overlay(int x,int y,int w,int h){
    ((void(*)(int,int,int,int))0x136ba34)(x,y,w,h);
    ++frames;geometry=(w<<16)|h;
    if((x|y)|| !((w==1024 && h==768)||(w==1280 && h==960))||unavailable())return;
    if(W(0x18a4544))view=W(0x18a4544);
}
/* 原厂对焦框绘制后再叠加选项，防止挡住触控按钮。 */
U after_osd(U a,U b,U c){
    U ret=((U(*)(U,U,U))0x12835d0)(a,b,c);
    unsigned w=geometry>>16,h=geometry&65535;
    if(unavailable() || !((w==1024 && h==768)||(w==1280 && h==960)))return ret;
    if(dirty || gfx_pro_lut_pick_need_frame() || gfx_pro_curve_need_frame()){
        ++draws;dirty=0;
        gfx_pro_lut_pick_vg(w,h);
        gfx_pro_curve_vg(w,h);
        drawn+=gfx_pro_curve_open_now()+gfx_pro_lut_pick_open_now();
    }
    return ret;
}
/* 回放色调函数首条指令，保留原厂栈帧。 */
__attribute__((naked)) static U stock_tone(void *cfg,uint8_t *out){
    __asm__ volatile(".word 0xe92d49f0\nldr pc,=0x219b02c");
}
/* 胶片色调之后叠加照片曲线，视频维持原路径。 */
U tone(void *cfg,uint8_t *out){
    U rc=stock_tone(cfg,out);
    ++tone_calls;
    if(!(W(0x1cbf518)&0x4000000) && gfx_pro_curve_on()){
        ++curve_used;
        gfx_pro_curve_apply(out);
    }
    return rc;
}




/* 还原原厂 Fn 分派序言，保留所有物理 Fn 键。 */
__attribute__((naked)) static U original_fn(U context){
    __asm__ volatile(".word 0xe92d4830\nldr pc,=0x20debcc");
}
/* 机身转换成 T-Fn 的手势也可以进入与原始滑动相同的页面。 */
U touch_fn(U context){
    if(!unavailable()){
        U key=B(0x1cc0028);
        if(key==5 && gfx_pro_curve_swipe())return 0;
        if(key==7 && gfx_pro_lut_pick_swipe())return 0;
    }
    return original_fn(context);
}
