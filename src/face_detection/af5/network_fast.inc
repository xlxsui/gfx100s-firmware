/* 中心回归网络快速版：通道内循环四路点积（ARM smlad，
 * 主机等价展开）。与 network.inc 数学等价，逐位一致
 * 由 equivalence 测试验证。实际指令数依编译器与目标配置而变。 */
/* 需先包含 direct.h（与 network.inc 共用权重） */
/* 对齐的四通道向量用两条双乘加完成点积。 */
static inline int dot4s(const signed char *x,const signed char *w,int s){
#ifdef __arm__
    /* 首层单通道走标量。后续层通道数为 8、12、16，步幅均为四的倍数。 */
    x=__builtin_assume_aligned(x,4);
    w=__builtin_assume_aligned(w,4);
    unsigned v,y;__builtin_memcpy(&v,x,4);__builtin_memcpy(&y,w,4);
    unsigned a,b;
    __asm__("sxtb16 %0,%2\n\tsxtb16 %1,%3":"=&r"(a),"=&r"(b):"r"(v),"r"(y));
    __asm__("smlad %0,%1,%2,%0":"+r"(s):"r"(a),"r"(b));
    __asm__("sxtb16 %0,%2,ror #8\n\tsxtb16 %1,%3,ror #8":"=&r"(a),"=&r"(b):"r"(v),"r"(y));
    __asm__("smlad %0,%1,%2,%0":"+r"(s):"r"(a),"r"(b));
    return s;
#else
    for(int k=0;k<4;k++)s+=x[k]*w[k];
    return s;
#endif
}
/* 卷积块按通道四个一组累加，尾部采用标量。 */
static __attribute__((noinline)) void block_fast(const signed char* in,signed char* out,int* scores,int n,int ic,int oc,int stride,int radius,const signed char* w,const int *b,const int *s){
 for(int y=0;y<n;y+=stride)for(int x=0;x<n;x+=stride)for(int k=0;k<oc;k++){
  int a=b[k],d=2*radius+1;
  for(int j=-radius;j<=radius;j++)for(int i=-radius;i<=radius;i++){
   if((unsigned)(y+j)>=n||(unsigned)(x+i)>=n)continue;
   const signed char* pi=in+((y+j)*n+x+i)*ic;
   const signed char* pw=w+((k*d+j+radius)*d+i+radius)*ic;
   int c=0;for(;c+4<=ic;c+=4)a=dot4s(pi+c,pw+c,a);
   for(;c<ic;c++)a+=pi[c]*pw[c];
  }
  a>>=s[k];
  if(scores)*scores++=a;else *out++=a<0?0:a>127?127:a;
 }
}
/* 中心回归的四个卷积层和最终四项输出。 */
static void net_fast(signed char* input,signed char* a,signed char* b,int* scores){
 block_fast(input,a,0,32,1,8,2,1,w0,b0,s0);
 block_fast(a,b,0,16,8,12,2,1,w1,b1,s1);
 block_fast(b,a,0,8,12,16,2,1,w2,b2,s2);
 block_fast(a,b,0,4,16,16,1,1,w3,b3,s3);
 for(int k=0;k<4;k++){int acc=b4[k],i=0;for(;i+4<=256;i+=4)acc=dot4s(b+i,w4+256*k+i,acc);scores[k]=acc>>s4[k];}
}
