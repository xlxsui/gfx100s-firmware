/* SPDX-License-Identifier: GPL-2.0-only
 * R2 Lite V1.4:
 * - Retrained anti-high-contrast/bright-clip/backlit/side-face int8 weights
 * - Single-pass fast forward (12.5ms typical / 25ms max vs 50-120ms in V1.3)
 * - Real GFX100S descriptor (box[6]=w, box[7]=h), 12-angle roll, scale<=280, silent 4th-window exit.
 */
#include "single.h"
typedef unsigned u32;
typedef unsigned short u16;
typedef unsigned char u8;
#include "d342_public.h"
static inline const volatile u8 *eye_cancelled(void){
    return (const volatile u8 *)EYE_CANCEL;
}
#define R2_NOTE 0x44340211u
#define R2_SCHEMA 0xa1000000u
#define DECISION 0x44340212u
typedef int (*EyeCheck)(void *,const void *,u32,u32,u32,const void *,u32,u32);
enum { LOG_ONLY=1, ORDER, NO_MATCH, DISAGREE, ACCEPT, NO_CONTEXT, UNSUPPORTED };
#include "side.inc"

static NOINLINE int pair_ok(const Observation *f,int empty,int x,int y){
    int old=2-empty,ax=f->eye[old],ay=f->eye[old+1],h=f->h;
    int gap=empty ? ax-x : x-ax;
    return ax && ay && x>0 && x<640 && y>0 && y<480 &&
           x>=f->cx-h/3 && x<=f->cx+h/3 && y<f->cy && f->cy-y<=h/3 &&
           ay<=f->cy && f->cy-ay<=h/3 && gap>12 && gap>=(h+3)/7 &&
           gap*2<=h && ab(y-ay)*8<=h;
}
static NOINLINE u32 stamp(const volatile u8 *img,int x,int y,int h){
    u32 v=1;int d=h/12;
    for(int j=-3;j<=1;j++)for(int i=-3;i<=3;i++){
        int px=x+i*d;
        v=33*v+img[(y+j*d)*1280+4*(px/2)+(px&1)];
    }
    return v;
}
typedef struct {
    u32 lock;
    Observation face;
    Suggestion advice;
    u8 scratch[SINGLE_SCRATCH];
} Work;
static Work work __attribute__((aligned(16)));
_Static_assert(sizeof(Work)==2548, "Work size");
enum { DIM=9, ROTATED, GEOMETRY, BUSY, STALE, CANCELLED, CHANGED, NO_ID };

static NOINLINE int ctx_changed(const volatile u8 *desc,const volatile u16 *pts,
                                const Observation *f,const u16 *orig){
    const volatile u16 *box=(const volatile u16 *)desc;
    if(box[3]!=f->cx || box[4]!=f->cy || box[6]!=f->h || desc[19]!=f->reserved)return 1;
    for(int k=0;k<4;k++)if(pts[k]!=orig[k])return 1;
    return 0;
}

__attribute__((section(".shift_table")))
static const u16 verify_params[5]={160,40,40,40,40};

static NOINLINE int seeds_match(const RotPixels *im,const u16 *seed,int cx,int cy,int off,int tol){
    u32 p0=rot_pt(im,seed[0],seed[1],1),p1=rot_pt(im,seed[2],seed[3],1);
    return ab((int)(p0&65535)-(cx+off))<=tol && ab((int)(p0>>16)-(cy-off))<=tol &&
           ab((int)(p1&65535)-(cx-off))<=tol && ab((int)(p1>>16)-(cy-off))<=tol;
}

void r2_note(const u8 *desc,const u8 *pixels,u32 w,u32 h,u16 *points,
             const u16 *seed,u32 entry,u32 status,u32 roll,EyeCheck verify) {
    const volatile u16 *box=(const volatile u16 *)desc;
    u32 ended=WORD(GFX_EYE_END);
    if(!entry || ended==entry)return;
    u32 mask=(!!(points[0]|points[1]))|((!!(points[2]|points[3]))<<1);
    if(mask==3)return;
    u32 code=0,xy=0,metrics=0,calls=0;
    u32 choice=0,anchor=0,confirmed=0,second=0,slot_bit=0;
    u32 scale=box[6],cx=box[3],cy=box[4],r=desc[19];
    u32 sc_log=(u32)min2((int)scale,255);
    u32 offset=(3*(scale/2)+4)/8;
    RotPixels im={pixels,1280,1,(int)cx,(int)cy,r<12?rot_cs[r+3]:64,r<12?rot_cs[r]:0};
    int seed_ok=r<12 && seeds_match(&im,seed,(int)cx,(int)cy,(int)offset,r?3:0);
    if(WORD(GFX_EYE_BEGIN)!=entry)code=STALE;
    else if(!pixels || w!=640 || h!=480)code=DIM;
    else if(r>=12 || roll!=r*30u)code=ROTATED;
    else if(scale<40 || scale>280 || !seed_ok ||
            cx<scale/2 || cx>=640-scale/2 || cy<scale/2 || cy>=480-scale/2)code=GEOMETRY;
    else if(*eye_cancelled())code=CANCELLED;
    else if(__atomic_exchange_n(&work.lock,1,__ATOMIC_ACQUIRE))code=BUSY;
    else {
        Observation *f=&work.face;
        u16 orig_pts[4];
        f->len=640*480*2; f->stride=1280; f->mode=1; f->faces=1; f->ready=1;
        f->cx=cx;f->cy=cy;f->h=scale;f->reserved=r;
        for(int k=0;k<=2;k+=2){
            orig_pts[k]=points[k];orig_pts[k+1]=points[k+1];
            u32 q=(orig_pts[k]|orig_pts[k+1])?rot_pt(&im,orig_pts[k],orig_pts[k+1],1):0;
            f->eye[k]=(u16)q;f->eye[k+1]=(u16)(q>>16);
        }
        u32 before=stamp(pixels,cx,cy,scale);
        Suggestion *a=&work.advice;
        code=single(f,pixels,a,work.scratch,sizeof(work.scratch))&255u;
        calls=a->calls;
        metrics=(u32)a->face | ((u32)a->eye<<8) | ((u32)a->contrast<<16) | (sc_log<<24);
        if(WORD(GFX_EYE_BEGIN)!=entry || WORD(GFX_EYE_END)!=ended)code=STALE;
        if(*eye_cancelled())code=CANCELLED;
        if(ctx_changed(desc,points,f,orig_pts))code=CHANGED;
        int ix=0,iy=0;
        if(code==FIRST || code==EXTRA){
            xy=rot_pt(&im,a->x,a->y,0);
            ix=xy&65535;iy=xy>>16;
        }
        if((code==FIRST && !mask) || (code==EXTRA && (mask==1 || mask==2))){
            int hole=mask==1?2:0;
            if(!mask)hole=choose_side(&im,cx,scale,a,&anchor);
            if(status!=1 || scale<40 || !verify)choice=UNSUPPORTED;
            else if(hole<0)choice=LOG_ONLY;
            else if(mask && !pair_ok(f,hole,a->x,a->y))choice=ORDER;
            else {
                slot_bit=1u<<(hole/2);
                u16 refined[2]={0,0};
                int found=0;
                for(int k=0;k<(mask?2:3);k++){
                    if(WORD(GFX_EYE_BEGIN)!=entry || WORD(GFX_EYE_END)!=ended ||
                       *eye_cancelled() || stamp(pixels,cx,cy,scale)!=before)break;
                    int rate,sx=a->x,sy=a->y;
                    if(mask){
                        if(k)second=ab(a->x-f->eye[2-hole])<=(int)offset?1:2;
                        rate=k?(second==1?25:30):35;
                    }else{
                        second=k;
                        rate=k==2?40:30;
                        if(k)sy+=k*((scale+32)/64);
                    }
                    u32 q=rot_pt(&im,sx,sy,0);
                    refined[0]=(u16)q;refined[1]=(u16)(q>>16);
                    found=verify(refined,pixels,w,h,scale*rate/100,verify_params,roll,9+hole/2);
                    if(found!=1 || (refined[0]|refined[1]))break;
                }
                int rx=refined[0],ry=refined[1],dx=rx-ix,dy=ry-iy;
                u32 uq=rot_pt(&im,rx,ry,1);
                int ux=uq&65535,uy=uq>>16;
                if(found!=1 || !rx || !ry)choice=NO_MATCH;
                else if(rx>=640 || ry>=480 || dx*dx+dy*dy>36 ||
                        (mask ? !pair_ok(f,hole,ux,uy) :
                           (ab(ux-(int)cx)*3>(int)scale || uy>=(int)cy || ((int)cy-uy)*3>(int)scale)))choice=DISAGREE;
                else choice=ACCEPT;
                if(stamp(pixels,cx,cy,scale)!=before || ctx_changed(desc,points,f,orig_pts) ||
                   *eye_cancelled() || WORD(GFX_EYE_BEGIN)!=entry || WORD(GFX_EYE_END)!=ended)
                    choice=NO_CONTEXT;
                if(choice==ACCEPT){
                    confirmed=(u32)rx|((u32)ry<<16);
                    points[hole]=(u16)rx;
                    points[hole+1]=(u16)ry;
                }
            }
            if(mask)anchor=orig_pts[2-hole]|((u32)orig_pts[3-hole]<<16);
        }
        __atomic_store_n(&work.lock,0,__ATOMIC_RELEASE);
    }
    if(code>=9 && !metrics)
        metrics=(sc_log<<24)|((r&255)<<16)|((seed_ok?1u:0u)<<8)|(box[7]&255);
    trace(R2_NOTE,entry,xy,metrics,R2_SCHEMA|(mask<<12)|(calls<<8)|code);
    if(choice){
        if(!mask)trace(DECISION,entry,0,0,0xa2000001u);
        trace(mask?DECISION:0x44340213u,entry,confirmed,anchor,
              (mask?0xa2000000u|(mask<<12):0xa3000000u|(slot_bit<<12))|(second<<8)|choice);
    }
}
