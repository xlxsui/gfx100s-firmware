/* GFX100S 2.13 无线相册。按原厂回放项目翻页与单张删除，沿用机身的配对文件策略。 */
typedef unsigned U;
typedef unsigned char B;
#define W(p) (*(volatile U *)(p))
#define BYTE(p) (*(volatile B *)(p))
#define WAIT(t) ((void (*)(U))0x12b7b58)(t)
#define POST(k) ((int (*)(U,U))0x115a664)((k),0)
#define PAGE W(0x1cc6424)
#define UI BYTE(0x1cbfc98)
#define PATH ((const volatile B *)0x1b19d8c)
#define DCF ((const volatile B *)0x1b19d7c)
#define DONE W(0xedbe20)
#define AUX ((volatile B *)0xedbe3c)

/* 发送短按和松手事件，让回放任务自己修改目录、缩略图与媒体索引。 */
static int tap(U key) {
    if(POST(key))return 3;
    WAIT(8);
    if(POST(key|0x800))return 7;
    WAIT(40);
    return 0;
}

/* 原厂回放记录为盘符、八字节目录、八字节文件主名、三字节扩展名。 */
static U current(void){
    if(UI!=4 || DCF[0]=='0' || DCF[0]==0 || !PATH[0])return 0;
    U id=PATH[0]<<24;
    U n=0;
    for(U i=0;i<7;i++)n=10*n+DCF[i+(i<3?0:9)]-'0';
    return id|n;
}

/* 用 5 个返回字传递完整的原厂 DCF 名称。空相册会保留上一次路径，按目录判空。 */
static void describe(void){
    if(!current())return;
    AUX[0]=PATH[0];
    for(U i=0;i<16;i++)AUX[1+i]=DCF[i];
    for(U i=0;i<3;i++)AUX[17+i]=PATH[26+i];
}

/* 取景时进入回放。参数 0 读取、1/2 翻页，其他为 PC 在同一相册读出的目标编号。 */
__attribute__((section(".media"))) U media(U request){
    int rc;
    if(UI==3 && request==0){
        if((rc=tap(10)))return rc;
        WAIT(65);
    }
    if(UI!=4)return 7;
    if(request==1 || request==2){
        if((rc=tap(request==1?0x40:0x3c)))return rc;
        WAIT(30);
    }else if(request){
        if(current()!=request)return 7;
        if(PAGE!=0x31b){
            if((rc=tap(0x2046)))return rc;
            if(PAGE!=0x31c || W(0x1b07e80)!=80 || W(0x1b07e84))return 7;
            if((rc=tap(1)))return rc;
        }
        /* 只提交单张确认。选项、当前卡或画面变化时不再发送 OK。 */
        if(PAGE!=0x31b || current()!=request)return 7;
        if((rc=tap(1)))return rc;
        for(U i=0;i<40 && current()==request;i++)WAIT(5);
        if(current()==request)return 8;
        WAIT(30);
    }
    describe();
    DONE=1;
    return 0;
}
