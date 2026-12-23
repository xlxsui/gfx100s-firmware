/* AF5-RC4：局部人脸热图、独立双尺度分类与亮度模板接管。 */
#include "af5.h"
/* ARMv7-A 使用四路点积，其余平台保留标量实现。 */
#if defined(__arm__) && defined(__ARM_FEATURE_DSP) && !defined(AF5_SCALAR)
#include "direct.h"
#include "network_fast.inc"
#define net net_fast
#else
#include "network.inc"
#endif
#include "heat.inc"

/* 读取 YYUV 像素对中的亮度。 */
static int lum(const u8 *p,int x,int y){
    x=clamp(x,639);y=clamp(y,479);
    return p[y*1280+2*(x&~1)+(x&1)];
}
/* 等距时取偶数，复现裁切回放的坐标舍入。 */
static int rnd(int n,int d){
    int v=n<0?-n:n,r=v/d,m=v-r*d;
    r+=2*m>d || (2*m==d && (r&1));
    return n<0?-r:r;
}
/* 128 窗采用半像素双线性，160 窗整像素取样。 */
int af5_predict(Af5 *s,const u8 *p,int x,int y,int w,Face5 *b){
    static const u8 widths[2][33]={
      {21,22,23,25,26,28,30,32,34,36,38,41,44,46,49,53,56,60,63,68,72,77,81,87,92,98,105,111,119,126,134,143,152},
      {26,27,29,31,33,35,37,40,42,45,48,51,55,58,62,66,70,75,79,84,90,96,102,108,115,123,131,139,148,158,168,179,190}};
    int k=w/32,z[4];
    for(int j=0;j<32;j++)for(int i=0;i<32;i++){
        int u=x-w/2+k*i+(k-1)/2,v=y-w/2+k*j+(k-1)/2;
        int a=lum(p,u,v);
        if(k==4)a=(a+lum(p,u+1,v)+lum(p,u,v+1)+lum(p,u+1,v+1)+2)>>2;
        s->input[j*32+i]=a-128;
    }
    net(s->input,s->a,s->b,z);
    int size=widths[k==5][clamp(z[3]+16,32)];
    b->x=rnd(2*x+z[1]*k+k-1-size,2);
    b->y=rnd(2*y+z[2]*k+k-1-size,2);
    b->w=b->h=size;
    return z[0];
}
/* PR #5 的正向采样和双通道热图，保留原始量化权重。 */
int af5_heat(Af5 *s,const u8 *p,int x,int y,int w,Face5 *b){
    u8 *a=s->bank;
    for(int j=0;j<40;j++)for(int i=0;i<40;i++){
        int k=i<20?19-i:i-20,d=i<20?-1:1;
        int l=x+d*((4*k+1)*w+40)/80,r=x+d*((4*k+3)*w+40)/80;
        int t=y-w+(4*j+1)*w/80,v=y-w+(4*j+3)*w/80;
        a[j*40+i]=(lum(p,l,t)+lum(p,r,t)+lum(p,l,v)+lum(p,r,v)+2)>>2;
    }
    infer40((Scratch*)a);
    a+=1600;
    int m=0,e=0;
    for(int i=1;i<100;i++)if(a[2*i]>a[2*m])m=i;
    for(int i=0;i<100;i++)if(__builtin_abs(i%10-m%10)<=2 && i/10<=m/10 && i/10>=m/10-2 && a[2*i+1]>e)e=a[2*i+1];
    *b=(Face5){x+rnd((2*(m%10)-9)*w,10)-w/2,y+rnd((2*(m/10)-9)*w,10)-w/2,w,w};
    return a[2*m]+(e<<8);
}
/* 按交并比判断跨尺度一致性。 */
static int overlap(Face5 a,Face5 b,int pct){
    int x=a.x>b.x?a.x:b.x,y=a.y>b.y?a.y:b.y;
    int u=a.x+a.w<b.x+b.w?a.x+a.w:b.x+b.w;
    int v=a.y+a.h<b.y+b.h?a.y+a.h:b.y+b.h;
    if(u<=x||v<=y)return 0;
    return (u-x)*(v-y)*(100+pct)>=pct*(a.w*a.h+b.w*b.h);
}
/* 边缘窗口须能放下整张候选脸。 */
static int inside(Face5 b){
    return b.x>0 && b.y>0 && b.x+b.w<640 && b.y+b.h<480;
}
/* 双尺度独立确认，低分或大小不适用时只算一次。 */
int af5_confirm(Af5 *s,const u8 *p,int x,int y,Face5 *out){
    Face5 a,b;
    if(af5_predict(s,p,x,y,128,&a)<4 || a.w<56 || a.w>64)return 0;
    if(af5_predict(s,p,x,y,160,&b)<2 || !overlap(a,b,45))return 0;
    int u=3*(2*a.x+a.w)+2*(2*b.x+b.w),v=3*(2*a.y+a.h)+2*(2*b.y+b.h);
    if(sq(u-10*x)+sq(v-10*y)>78400)return 0;
    int w=rnd(94*a.w,100),h=rnd(115*a.w,100);
    *out=(Face5){rnd(u-5*w,10),rnd(v-5*h,10),w,h};
    return inside(*out);
}
/* 7×7 亮度采样，乘 49 后减总和以移除整体亮度变化。 */
static int patch(const u8 *p,Face5 b,int *a){
    int sum=0;unsigned var=0;
    for(int i=0;i<49;i++){a[i]=lum(p,b.x+b.w*(1+i%7)/8,b.y+b.h*(1+i/7)/8);sum+=a[i];}
    for(int i=0;i<49;i++){a[i]=49*a[i]-sum;var+=sq(a[i]);}
    return var>=100*49*49*49;
}
/* 在框内一次计算横向偏移，匹配时省略方差，超出最优差值提前停止。 */
static int score(const Af5 *s,const u8 *p,Face5 f,int limit){
    int off[7],z[49],sum=0,d=0;
    for(int j=0;j<7;j++){
        int x=f.x+f.w*(1+j)/8;
        off[j]=2*(x&~1)+(x&1);
    }
    for(int i=0;i<7;i++){
        const u8 *row=p+(f.y+f.h*(1+i)/8)*1280;
        for(int j=0;j<7;j++){int v=row[off[j]];sum+=v;z[7*i+j]=v;}
    }
    for(int i=0;i<49&&d<limit;i++)d+=__builtin_abs(49*z[i]-sum-s->patch[i]);
    return d;
}
/* 借鉴 XP4 PR #2 的网格与级联，在原生丢框且模板变化时才扩搜。 */
static int follow(Af5 *s,const u8 *p){
    Face5 b=s->box;int best=24010,step=rnd(b.w,16);
    for(int i=-3;i<=3;i++)for(int j=-3;j<=3;j++){
        Face5 f=b;f.x+=step*i;f.y+=step*j;
        if(!inside(f)||f.w<12)continue;
        int d=score(s,p,f,best);
        if(d<best){s->box=f;best=d;if(d<7203)return 1;}
    }
    Face5 c=s->box;
    for(int sc=-1;sc<=1;sc++)for(int i=-1;i<=1;i++)for(int j=-1;j<=1;j++){
        Face5 f=c;f.w=c.w+sc*step;f.h=f.w;
        f.x+=step*i-sc*step/2;f.y+=step*j-sc*step/2;
        if(!inside(f)||f.w<12)continue;
        int d=score(s,p,f,best);
        if(d<best){s->box=f;best=d;if(d<7203)return 1;}
    }
    if(best>7203 && best<24010){
        Face5 anchor=s->box;
        for(int axis=0;axis<3;axis++){
            for(int sign=-1;sign<=1;sign+=2){
                Face5 f=anchor;
                if(axis==0)f.x+=2*sign;
                if(axis==1)f.y+=2*sign;
                if(axis==2){f.x-=sign;f.y-=sign;f.w+=2*sign;f.h=f.w;}
                if(!inside(f)||f.w<16)continue;
                int diff=score(s,p,f,best);
                if(diff<best){s->box=f;best=diff;}
            }
            anchor=s->box;
        }
    }
    return best<24010;
}
/* 对齐原有肤色和亮度的 25 个采样位置。 */
static int skin(const u8 *p,Face5 b){
    static const int s[]={2,4,5,6,8};
    int ok=0,tone=0;
    for(int i=0;i<5;i++)for(int j=0;j<5;j++){
        const u8 *v=p+(b.y+b.w*s[j]/10)*1280+(10*b.x+b.w*s[i])/20*4;
        ok+=v[0]>=36&&v[0]<=247&&__builtin_abs(v[2]-128)+__builtin_abs(v[3]-128)<=65;
        tone+=v[3]+4>=v[2]&&v[3]>=124;
    }
    return ok>=16&&tone>=7;
}
/* 遮挡后先比较局部亮度差，再对相似位置执行完整模板复核。 */
static int recover(Af5 *s,const u8 *p){
    Face5 b=s->box,chosen=b;
    int step=rnd(b.w,16),best=15001;
    if(step<2)step=2;
    for(int i=-3;i<=3;i++)for(int j=-3;j<=3;j++){
        Face5 f=b;f.x+=step*i;f.y+=step*j;
        if(!inside(f)||f.w<12)continue;
        int d=score(s,p,f,best);
        if(d<best){best=d;chosen=f;}
        if(best<7203)goto found;
    }
    if(best>7203){
        int radius=step>6?18:3*step;
        for(int i=-radius;i<=radius;i++)for(int j=-radius;j<=radius;j++){
            Face5 f=b;f.x+=i;f.y+=j;
            if(!inside(f))continue;
            int diff=0;
            for(int k=8;k<=40 && diff<3000;k+=8){
                int y=f.y+f.h*(1+k/7)/8;
                int delta=lum(p,f.x+f.w*(2+k%7)/8,y)-lum(p,f.x+f.w*(k%7)/8,y);
                diff+=__builtin_abs(49*delta-s->patch[k+1]+s->patch[k-1]);
            }
            if(diff>=3000)continue;
            int d=score(s,p,f,best);
            if(d<best){best=d;chosen=f;}
            if(best<7203)goto found;
        }
    }
found:
    if(best>15000||!skin(p,chosen))return 0;
    s->box=chosen;return 1;
}
/* 重置请求生命周期，保留激活缓冲供下一次覆盖。 */
void af5_reset(Af5 *s,int x,int y){
    s->valid=s->miss=s->tries=s->contrast=s->still=0;
    s->start=s->age=s->seen=s->locked=s->until=s->near=s->used=s->probe=s->attempt=0;
    s->ax=x;s->ay=y;
}
/* 单帧接管。原生观测优先，丢脸仅短时接续，局部弱峰须经眼位复核。 */
int af5_step(Af5 *s,const u8 *p,int x,int y,const Face5 *faces,int n,const Face5 *weak,Eye5 eye,Face5 *out){
    if(!s->age||__builtin_abs(x-s->ax)>12||__builtin_abs(y-s->ay)>12)af5_reset(s,x,y);
    int now=++s->age;
    s->seen=((s->seen<<1)|(n!=0))&4095;
    int best=-1,dist=2000000;
    for(int i=0;i<n;i++){
        Face5 b=faces[i];int dx=2*(b.x-x)+b.w,dy=2*(b.y-y)+b.h;
        if(inside(b)&&__builtin_abs(dx)<=b.w+40&&__builtin_abs(dy)<=b.h+40&&sq(dx)+sq(dy)<dist){
            best=i;dist=sq(dx)+sq(dy);
        }
    }
    if(best>=0){
        Face5 b=faces[best];
        s->near=s->near&&overlap(s->box,b,40)?s->near+1:1;
        /* 连续相同的上游坐标可能是历史框，避免用背景重建模板。 */
        s->still=s->near>1 && b.x==s->box.x && b.y==s->box.y && b.w==s->box.w?s->still+1:0;
        s->box=b;s->locked=now;s->probe=s->until=0;
        s->miss=s->tries=s->contrast=0;
        if(s->near==1||s->still>=24)s->valid=0;
        if(s->still<4 && (s->near<=4 || !(s->near%8)) &&
           (dist<=4*28*28||100*dist<=121*sq(b.w)) && skin(p,b) &&
           (s->near>=2||eye(p,b)==2)){
            s->valid=patch(p,b,s->patch);
            if(s->valid&&!s->start&&s->near<5)s->until=now+5;
        }
        return 0;
    }
    if(s->near&&s->until)s->start=now-1;
    s->near=0;
    if(s->locked){
        if(!s->valid||++s->miss>24)return 0;
        int z[49],d=0;
        if(!patch(p,s->box,z)){s->until=0;s->contrast=-1;return 0;}
        for(int k=0;k<49;k++)d+=__builtin_abs(z[k]-s->patch[k]);
        Face5 save=s->box;
        if(s->miss>9||s->contrast==-1){
            /* 长短遮挡统一处理，纹理重现时只做一次精搜。 */
            if(s->contrast!=-1||s->tries)return 0;
            s->tries=1;
            if(!recover(s,p)){s->valid=0;return 0;}
            s->miss=5;
        }else if(d>7203){
            if(s->contrast==2 && s->miss%3)return 0;
            if(!follow(s,p)){s->contrast=2;return 0;}
        }else if(!d && !s->contrast){
            if(now>s->until)return 0;
            if(now==s->start+3&&eye(p,s->box))s->until=s->start+9;
        }
        for(int i=0;i<n;i++)if(overlap(s->box,faces[i],18)){s->box=save;return 0;}
        if(d||s->contrast)s->contrast=1;
        *out=s->box;return 2;
    }
    Face5 b;int hit=0;
    if(s->probe){
        s->probe=0;
        int z[49],d=0;patch(p,s->pending,z);
        for(int i=0;i<49;i++)d+=__builtin_abs(z[i]-s->check[i]);
        if(d<=9*2401&&weak&&inside(*weak)&&overlap(*weak,s->pending,s->attempt==2?25:35)
           &&__builtin_abs(2*(weak->x-x)+weak->w)<=weak->w+40
           &&__builtin_abs(2*(weak->y-y)+weak->h)<=weak->h+40&&eye(p,*weak)){
            b=*weak;hit=1;
        }
    }
    if(!hit&&(now==12||now==18||now==24)){
        int w=now==12?40:now==18?56:80;
        if(now!=24||s->attempt){
            int q=af5_heat(s,p,x,y,w,&b);
            if(inside(b)&&__builtin_abs(b.x+w/2-x)*20<=13*w&&__builtin_abs(b.y+w/2-y)*20<=13*w&&(q&255)>=110){
                int agree=s->attempt&&100*(sq(b.x+w/2-s->prev.x-s->prev.w/2)+sq(b.y+w/2-s->prev.y-s->prev.h/2))<=9*sq(s->prev.w);
                s->attempt=1;s->prev=b;
                if((q&255)>=120&&(q>>8)>=92&&skin(p,b)){
                    int eyes=eye(p,b);
                    if(agree&&(q&255)>=135&&(q>>8)>=105&&eyes==2)hit=1;
                    else if(eyes&&!s->used&&patch(p,b,s->check)){
                        s->pending=b;s->used=1;s->probe=agree&&(q&255)<135?31:7;
                    }
                }
            }
        }
        if(!hit&&now==24&&s->seen&&af5_confirm(s,p,x,y,&b))hit=3;
    }
    if(!hit)return 0;
    s->locked=now;s->probe=0;s->box=b;s->start=now;
    s->valid=patch(p,b,s->patch);
    if(s->valid)s->until=now+4;
    *out=b;return hit;
}
