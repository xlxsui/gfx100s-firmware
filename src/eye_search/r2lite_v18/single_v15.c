/* R2 Lite V1.5:
 * - Retrained V1.4 anti-high-contrast / bright-clip / backlit / side-face int8 weights
 * - Single-pass upright forward inference (~12.5ms on XP4, max 2 passes ~25ms)
 * - High-confidence low-contrast eye recovery in locate():
 *   when neural net is strongly confident (face>=115 && eye>=84), relax rcontrast
 *   (11->7) and peak.score (136->118) to recover washed-out/overexposed eyes while
 *   keeping rcontrast 4-way iris geometry, structured() texture check, native 6px
 *   verify(), and 0/105 background false fills intact.
 * - All 12 native roll angles (0..330 deg) and close-up faces up to scale=280.
 */
#include "single.h"
#include "tiny.inc"
_Static_assert(sizeof(Scratch)==SINGLE_SCRATCH && sizeof(Observation)==36 && sizeof(Suggestion)==12,"layout");
static int ab(int a){return a<0?-a:a;}
static int min2(int a,int b){return a<b?a:b;}
static int max2(int a,int b){return a>b?a:b;}

__attribute__((section(".shift_table")))
static const signed char rot_cs[15]={0,32,55,64,55,32,0,-32,-55,-64,-55,-32,0,32,55};

typedef struct {
    const u8 *p;
    u32 stride,paired;
    int cx,cy;
    signed char c,s;
} RotPixels;

static NOINLINE u32 rot_pt(const RotPixels *im,int x,int y,int inv){
    if(im->c!=64){
        int u=x-im->cx,v=y-im->cy,s=inv?-im->s:im->s;
        x=im->cx+((im->c*u-s*v+32)>>6);
        y=im->cy+((s*u+im->c*v+32)>>6);
    }
    return (u32)clamp(x,639)|((u32)clamp(y,479)<<16);
}

static NOINLINE int rat(const RotPixels *im,int x,int y){
    u32 q=rot_pt(im,x,y,0);
    x=q&65535;y=q>>16;
    return im->p[y*im->stride+(im->paired?2*(x&~1)+(x&1):x)];
}

/* Single upright 40x40 resampling (no mirror pass). */
static NOINLINE void sample(u8 *dst,const RotPixels *im,int x,int y,int h){
    for(int j=0;j<40;j++){
        int y0=y-h+(4*j+1)*h/80,y1=y-h+(4*j+3)*h/80;
        for(int i=0;i<40;i++){
            int k=i<20?19-i:i-20;
            int dir=i<20?-1:1;
            int x0=x+dir*((4*k+1)*h+40)/80;
            int x1=x+dir*((4*k+3)*h+40)/80;
            *dst++=(u8)((rat(im,x0,y0)+rat(im,x1,y0)+rat(im,x0,y1)+rat(im,x1,y1)+2)>>2);
        }
    }
}

/* Single forward pass per scale (~12.5ms on GFX100S X-Processor 4). */
static NOINLINE int maps(Scratch *s,const RotPixels *im,const Observation *f,Suggestion *o,int *band,int radius){
    sample(s->bank,im,f->cx,f->cy,radius);
    infer40(s);
    const u8 *m=s->bank+1600;
    int pk=0;
    for(int i=1;i<100;i++)if(m[2*i]>m[2*pk])pk=i;
    o->face=(sq(2*(pk%10)-9)+sq(2*(pk/10)-9)<=20)?m[2*pk]:0;
    for(int i=0;i<4;i++)band[i]=m[2*(43+i)+1];
    o->eye=max2(band[1],band[2]);
    o->calls+=1;
    return (o->face>=SCORE && o->eye>=SCORE-8) ||
           (radius!=f->h && o->face>=SCORE/2 && o->eye>=SCORE);
}

static inline int mean9(const RotPixels *p,int x,int y,int d){
    int t=0;
    for(int j=-1;j<=1;j++)
        for(int i=-1;i<=1;i++)t+=rat(p,x+i*d,y+j*d);
    return (t+4)/9;
}
static NOINLINE int rcontrast(const RotPixels *p,int x,int y,int d,int r){
    int a=mean9(p,x,y,d);
    int u=mean9(p,x,y-r,d)-a,b=mean9(p,x,y+r,d)-a;
    int l=mean9(p,x-r,y,d)-a,t=mean9(p,x+r,y,d)-a;
    int vert=min2(u,b),hor=min2(l,t);
    if(vert<3||hor<3)return 0;
    return (2*(vert+hor)+l+t+u+b)/8;
}
typedef struct {int x,y,score,c;} Peak;
static void consider(Peak *best,Peak q,int cx){
    if(q.score<best->score)return;
    if(q.score==best->score){
        if(q.c<best->c)return;
        if(q.c==best->c){
            int gap=ab(q.x-cx)-ab(best->x-cx);
            if(gap>0 || (gap==0 && q.y>best->y))return;
            if(!gap && q.y==best->y && q.x!=best->x){best->y=-q.y;return;}
        }
    }
    *best=q;
}
static NOINLINE int structured(const RotPixels *im,const Observation *f,int strength){
    int fine=0,coarse=0,h=f->h;
    for(int j=-8;j<=8;j++){
        int d=j*h/16,last[4]={0,0,0,0},prev=0;
        for(int i=-8;i<=8;i++){
            int t=i*h/16;
            int x=rat(im,f->cx+t,f->cy+d),y=rat(im,f->cx+d,f->cy+t);
            int pair=x|(y<<8);
            if(i>-8)fine+=ab(x-(prev&255))+ab(y-(prev>>8));
            int k=(i+8)&3;
            if(i>=-4)coarse+=ab(x-(last[k]&255))+ab(y-(last[k]>>8));
            prev=last[k]=pair;
        }
    }
    if(!fine || strength*1088<3*fine || 64*coarse<65*fine)return 0;
    return fine<=24*544?1:2;
}
static NOINLINE int locate(const Observation *f,const RotPixels *im,const int *band,int old,Suggestion *o){
    int h=f->h,cx=f->cx,cy=f->cy,d=(h+32)/64,r=(h+8)/16;
    int hi=(o->face>=115 && o->eye>=84);
    int cmin=o->face<SCORE?32:(hi?7:11);
    Peak peak={0,0,0,0},alt={0,0,0,0};
    int ax=old>=0?f->eye[old]:cx,ay=old>=0?f->eye[old+1]:cy;
    for(int j=2;j<=16;j++)for(int i=-17;i<=17;i++){
        int x=cx+(i*h+(i<0?-32:32))/64,y=cy-(j*h+32)/64;
        int pos=39+2*(o->calls==1?i:(i*8)/7);
        int a=pos/26,b=pos-26*a;
        int net=(band[a]*(26-b)+band[a+1]*b+13)/26;
        if(net<SCORE-20)continue;
        int c=rcontrast(im,x,y,d,r);
        if(c<cmin)continue;
        int score=net+min2(65,c)*2-3*ab(j-9)-2*max2(0,ab(i)-10);
        Peak next={x,y,score,c};
        consider(&peak,next,cx);
        if(old>=0 && (ax-cx)*(x-cx)<0 && ab(x-ax)*5>=h &&
           ab(x-ax)*5<=3*h && ab(y-ay)*6<=h)consider(&alt,next,cx);
    }
    if(peak.score<(hi?118:136) || peak.y<0)return NO_PEAK;
    if(old>=0){
        int near=sq(peak.x-ax)+sq(peak.y-ay)<=sq(h/8);
        int across=(ax-cx)*(peak.x-cx)<0 && ab(ax-cx)*12>=h;
        if(!near && (ab(ax-cx)*5>=h || across) && ab(peak.x-cx)*7<=h &&
           ab(peak.x-ax)*7>=h && ab(peak.y-ay)*8<=h &&
           peak.c>=28 && peak.score>=170)alt=peak;
        if(alt.score<148 || alt.y<0 || alt.score+42<peak.score)return near?EXISTING:UNRESOLVED;
        if(near && (ab(ax-cx)*9<h || ab(alt.x-cx)*9<h))return EXISTING;
        peak=alt;
    }
    int texture=structured(im,f,peak.c);
    if(!texture)return TEXTURE;
    if(texture==2){
        int edge=0;
        for(int j=-3*d;j<=2*d;j++)for(int i=-3*d;i<=2*d;i++){
            int x=peak.x+i,y=peak.y+j,a=rat(im,x,y);
            edge=max2(edge,max2(ab(a-rat(im,x+d,y)),ab(a-rat(im,x,y+d))));
        }
        if(edge<peak.c)return TEXTURE;
    }
    o->x=peak.x;o->y=peak.y;o->contrast=peak.c;
    return old>=0?EXTRA:FIRST;
}
API int single(const Observation *f,const u8 *pixels,Suggestion *o,void *scratch,unsigned capacity){
    if(!o)return INVALID;
    o->x=o->y=o->face=o->eye=o->contrast=o->calls=0;
    if(!f || !pixels || !scratch || capacity<SINGLE_SCRATCH || f->reserved>=12)return INVALID;
    int x=f->cx,y=f->cy,h=f->h;
    if(h<40||h>280||x<h/2||x>=640-h/2||y<h/2||y>=480-h/2)return INVALID;
    int old=-1;
    for(int i=0;i<=2;i+=2)if(valid_pair(f->eye+i)){
        if(f->eye[i]>=640 || f->eye[i+1]>=480 ||
           ab(f->eye[i]-x)*2>h || ab(f->eye[i+1]-y)*2>h)return INVALID;
        if(old>=0)return COMPLETE;
        old=i;
    }
    u32 r=f->reserved;
    RotPixels im={pixels,f->stride,f->mode,x,y,rot_cs[r+3],rot_cs[r]};
    int band[4];
    if(!maps((Scratch *)scratch,&im,f,o,band,h)){
        /* Early abort on clearly weak/non-face crops -> 1 forward pass (~12.5ms) instead of 2! */
        if(o->face<SCORE/2 && o->eye<SCORE/2)return WEAK;
        if(!maps((Scratch *)scratch,&im,f,o,band,(7*h+4)/8))return WEAK;
    }
    return locate(f,&im,band,old,o);
}
