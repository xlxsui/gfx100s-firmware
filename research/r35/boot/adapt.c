/* SPDX-License-Identifier: GPL-2.0-only
 * R35 混合启动适配。原厂解压后仅在 CPU0 的 RAM 中调整应用布局。
 * 其余三核仍在上游发布屏障等待，保留每核的原始入口参数。
 */
typedef unsigned char u8;
typedef unsigned int u32;
typedef struct { u32 src,dst,n; } Move;
typedef struct { u32 start,len,count,bytes; Move moves[]; } Segment;

/* 按字复制对齐的长段，首尾和错位段按字节搬运。 */
static __attribute__((noinline)) void copy(u8 *to,const u8 *from,u32 n){
    if(!(((u32)to^(u32)from)&3)){
        while(n && ((u32)to&3)){
            *to++=*from++;
            n--;
        }
        while(n>=32){
            __asm__ volatile("ldmia %0!,{r3-r10}\n\tstmia %1!,{r3-r10}"
                             :"+&r"(from),"+&r"(to)::"r3","r4","r5","r6","r7","r8","r9","r10","memory");
            n-=32;
        }
        while(n>=4){
            *(u32 *)to=*(const u32 *)from;
            to+=4; from+=4; n-=4;
        }
    }
    while(n--)*to++=*from++;
}

/* 解码修正记录中的跳过长度和差量长度。 */
static u32 length(const u8 **ptr){
    u32 v=0,s=0,t;
    do{
        t=*(*ptr)++;
        v|=(t&127)<<s;
        s+=7;
    }while(t&128);
    return v;
}

/* 先核对第二个原厂标识，原生路径直接交回 HYB2 继续原有核对。 */
__attribute__((section(".first"))) u32 adapt(void){
    const u32 *meta=(const u32 *)0x21000;
    const u8 *stream=(const u8 *)meta+meta[20];
    u32 id=meta[13];
    for(u32 i=0;i<meta[14];i++)if(stream[i]!=((const u8 *)id)[i])return id;
    stream+=meta[14];
    for(u32 k=0;k<3;k++){
        const Segment *seg=(const Segment *)stream;
        u8 *base=(u8 *)seg->start;
        /* 分两遍搬移，重叠的源区先取完整快照，原地保留没有变化的段。 */
        for(u32 pass=0;pass<2;pass++){
            u8 *tmp=(u8 *)0xa500000;
            for(u32 i=0;i<seg->count;i++){
                Move m=seg->moves[i];
                tmp+=((m.src-(u32)tmp)&3);
                if(pass)copy(base+m.dst,tmp,m.n);
                else copy(tmp,base+m.src,m.n);
                tmp+=m.n;
            }
        }
        stream=(const u8 *)&seg->moves[seg->count];
        const u8 *end=stream+seg->bytes;
        u8 *ptr=base;
        while(stream<end){
            ptr+=length(&stream);
            u32 n=length(&stream);
            while(n--) *ptr++ += *stream++;
        }
        stream=(const u8 *)(((u32)stream+3)&~3u);
        /* 只在执行布局转换时清理涉及的原厂段缓存。 */
        for(u32 a=seg->start;a<seg->start+seg->len;a+=32)
            __asm__ volatile("mcr p15,0,%0,c7,c10,1"::"r"(a):"memory");
    }
    __asm__ volatile("dsb sy":::"memory");
    return id;
}
