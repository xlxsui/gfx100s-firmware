/* 小型灰度侧脸网络，输入32×32，输出中心目标的分值、横纵偏移、对数宽度。 */
#include "direct.h"
/* 采用通道连续布局，逐通道定点移位。 */
static __attribute__((noinline)) void block(const signed char* in,signed char* out,int* scores,int n,int ic,int oc,int stride,int radius,const signed char* w,const int *b,const int *s){
 for(int y=0;y<n;y+=stride)for(int x=0;x<n;x+=stride)for(int k=0;k<oc;k++){
  int a=b[k],d=2*radius+1;
  for(int j=-radius;j<=radius;j++)for(int i=-radius;i<=radius;i++){
   if((unsigned)(y+j)>=n||(unsigned)(x+i)>=n)continue;
   const signed char* pi=in+((y+j)*n+x+i)*ic;
   const signed char* pw=w+((k*d+j+radius)*d+i+radius)*ic;
   for(int c=0;c<ic;c++)a+=pi[c]*pw[c];
  }
  a>>=s[k];
  if(scores)*scores++=a;else *out++=a<0?0:a>127?127:a;
 }
}
/* 输入为减128后的有符号亮度，两个激活区轮换。 */
static void net(signed char* input,signed char* a,signed char* b,int* scores){
 block(input,a,0,32,1,8,2,1,w0,b0,s0);
 block(a,b,0,16,8,12,2,1,w1,b1,s1);
 block(b,a,0,8,12,16,2,1,w2,b2,s2);
 block(a,b,0,4,16,16,1,1,w3,b3,s3);
 for(int k=0;k<4;k++){int acc=b4[k];for(int i=0;i<256;i++)acc+=b[i]*w4[256*k+i];scores[k]=acc>>s4[k];}
}
