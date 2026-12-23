/* AF5 独立检测和接管。坐标均指 640×480 原始 YYUV 画面。 */
#pragma once
typedef struct { int x,y,w,h; } Face5;
typedef struct {
    int age,ax,ay,seen,locked,until,start,near,used,probe,attempt;
    Face5 box,prev,pending;
    int valid,contrast,miss,tries,still;
    int patch[49],check[49];
    unsigned char bank[2496];
    signed char input[1024],a[2048] __attribute__((aligned(4))),b[1200] __attribute__((aligned(4)));
} Af5;
typedef int (*Eye5)(const unsigned char *,Face5);
/* 当前帧独立中心回归，输出定点分数和还原后的框。 */
int af5_predict(Af5 *,const unsigned char *,int,int,int,Face5 *);
/* 独立热图定位，低字节为脸分数，其次为眼分数。 */
int af5_heat(Af5 *,const unsigned char *,int,int,int,Face5 *);
/* 新会话或换人时归还上一目标。 */
void af5_reset(Af5 *,int,int);
/* 处理一轮，已有候选和弱候选均先于 AI 独立确认。 */
int af5_step(Af5 *,const unsigned char *,int,int,const Face5 *,int,const Face5 *,Eye5,Face5 *);
