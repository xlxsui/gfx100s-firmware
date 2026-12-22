/* Cortex-A7 ROI rescue after the existing v24, single-image, no OS or persistent I/O. */
typedef unsigned char u8;
typedef signed char i8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef signed int i32;
typedef struct {u32 start,offset;u8 co,k,stride,dw;} Layer;
#include "weights.h"
typedef struct { u8 bank[2496]; } Scratch;
#define NOINLINE __attribute__((noinline))
static inline int clamp(int a,int max){return a<0?0:(a>max?max:a);}
static inline int sq(int a){return a*a;}
static inline u8 act(int v,int j,int hi){return (u8)clamp(v>>shifts[j],hi);}
static inline int dot4(const u8 *x,const i8 *w,int s) {
#ifdef __arm__
    unsigned v,y;
    __builtin_memcpy(&v,x,4);__builtin_memcpy(&y,w,4);
    unsigned a,b;
    __asm__("uxtb16 %0,%2\n\tsxtb16 %1,%3":"=&r"(a),"=&r"(b):"r"(v),"r"(y));
    __asm__("smlad %0,%1,%2,%0":"+r"(s):"r"(a),"r"(b));
    __asm__("uxtb16 %0,%2,ror #8\n\tsxtb16 %1,%3,ror #8":"=&r"(a),"=&r"(b):"r"(v),"r"(y));
    __asm__("smlad %0,%1,%2,%0":"+r"(s):"r"(a),"r"(b));
    return s;
#else
    for(int k=0;k<4;k++)s+=x[k]*w[k];
    return s;
#endif
}
static NOINLINE void infer40(Scratch *mem){
    u8 *x=mem->bank,*dest=mem->bank+96;
    int n=40,ci=1;
    for(int l=0;l<NL;l++){
        const Layer *d=layers+l;
        int co=d->co, step=d->stride, side=n/step,offset=d->offset;
        int cap=l==NL-1?255:96;
        if(d->k==1){
            for(int j=side*side-1;j>=0;j--){
                const u8 *in=x+j*ci;
                for(int o=0;o<co;o++){
                    const i8 *w=weights+d->start+ci*o;
                    int v=bias[offset+o],k=0;
                    for(;k+4<=ci;k+=4)v=dot4(in+k,w+k,v);
                    for(;k<ci;k++)v+=in[k]*w[k];
                    dest[j*co+o]=act(v,offset+o,cap);
                }
            }
        }else{
            /* Descending output rows preserve every live input row in the overlapping first layer. */
            for(int t=side-1;t>=0;t--)for(int ix=0;ix<side;ix++){int y=l?side-1-t:t;
                int y0=y*step-1,x0=ix*step-1;
                /* Interior: reuse the row offsets and avoid nine bounds tests per channel. */
                if((unsigned)x0<(unsigned)(n-2) && (unsigned)y0<(unsigned)(n-2)){
                    const u8 *r0=x+(y0*n+x0)*ci;
                    const u8 *r1=r0+n*ci,*r2=r1+n*ci;
                    const i8 *w=weights+d->start;
                    int dc=d->dw?1:0;
                    for(int o=0,c=0;o<co;o++,c+=dc,w+=9){
                        int v=bias[offset+o];
                        v+=w[0]*r0[c]+w[1]*r0[c+ci]+w[2]*r0[c+2*ci];
                        v+=w[3]*r1[c]+w[4]*r1[c+ci]+w[5]*r1[c+2*ci];
                        v+=w[6]*r2[c]+w[7]*r2[c+ci]+w[8]*r2[c+2*ci];
                        dest[(y*side+ix)*co+o]=act(v,offset+o,cap);
                    }
                    continue;
                }
                for(int o=0;o<co;o++){
                    const i8 *w=weights+d->start+o*9;
                    int v=bias[offset+o];
                    int ch=d->dw?o:0;
                    for(int yy=0;yy<3;yy++)for(int xx=0;xx<3;xx++){
                        int sy=y0+yy,sx=x0+xx;
                        int val=((unsigned)sy<(unsigned)n && (unsigned)sx<(unsigned)n)?
                            x[(sy*n+sx)*ci+ch]:(l==0?128:0);
                        v+=w[yy*3+xx]*val;
                    }
                    dest[(y*side+ix)*co+o]=act(v,offset+o,cap);
                }
            }
        }
        x=dest;dest=mem->bank+((l&1)?(l==9?1600:640):0);
        ci=co;n=side;
    }
}

typedef struct {const u8 *p;u32 stride,paired;} Pixels;
static inline int at(const Pixels *im,int x,int y){
    return im->p[y*im->stride+(im->paired?2*(x&~1)+(x&1):x)];
}
static NOINLINE void crop40(u8 *dest,const Pixels *im,int cx,int cy,int radius){
    int top=cy-radius,left=cx-radius;
    for(int y=0;y<40;y++){
        int y0=clamp(top+(4*y+1)*radius/80,479);
        int y1=clamp(top+(4*y+3)*radius/80,479);
        for(int x=0;x<40;x++){
            int x0=clamp(left+(4*x+1)*radius/80,639);
            int x1=clamp(left+(4*x+3)*radius/80,639);
            *dest++=(u8)((at(im,x0,y0)+at(im,x0,y1)+at(im,x1,y0)+at(im,x1,y1)+2)>>2);
        }
    }
}
static int valid_pair(const u16 *p){return p[0] || p[1];}
