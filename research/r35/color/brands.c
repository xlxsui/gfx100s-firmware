/* 品牌选择器的静态显示名称。 */
#include <stdint.h>
const char brand_names[5][12]={"KODAK","LEICA","FUJIFILM","RICOH GR","HASSELBLAD"};
static const struct {char file[13], title[15];} names[]={
{"01SX1.CUB","FILM SX1"},
{"02SX2.CUB","FILM SX2"},
{"03SX3.CUB","FILM SX3"},
{"04SX4.CUB","FILM SX4"},
{"05SX5.CUB","FILM SX5"},
{"06TX1.CUB","FILM TX1"},
{"07TX2.CUB","FILM TX2"},
{"08TX3.CUB","FILM TX3"},
{"09TX4.CUB","FILM TX4"},
{"10TX5.CUB","FILM TX5"},
{"11K160.CUB","FILM 160"},
{"12K160B.CUB","FILM 160B"},
{"13K320.CUB","FILM 320"},
{"14K320K.CUB","FILM 320K"},
{"15K800.CUB","FILM 800"},
{"16K800CX.CUB","FILM 800CX"},
{"17KCX1.CUB","FILM CX1"},
{"18KCX2.CUB","FILM CX2"},
{"2J19M2.CUB","5219 S2 JPG -2"},
{"2J19M4.CUB","5219 S2 JPG -4"},
{"2J19MS.CUB","5219 S2 JPG -S"},
{"2J19P2.CUB","5219 S2 JPG +2"},
{"2J19P4.CUB","5219 S2 JPG +4"},
{"2R19M2.CUB","5219 S2 RAW -2"},
{"2R19M4.CUB","5219 S2 RAW -4"},
{"2R19MS.CUB","5219 S2 RAW -S"},
{"2R19P2.CUB","5219 S2 RAW +2"},
{"2R19P4.CUB","5219 S2 RAW +4"},
{"GRNEG.CUB","NEGATIVE FILM"},
{"GRPOS.CUB","POSITIVE FILM"},
{"GRSTD.CUB","STANDARD"},
{"HNCS.CUB","HNCS NATURAL"},
{"K5219P4.CUB","5219 S1 RAW +4"},
{"KSUMMER.CUB","SUMMER"},
{"LBLUE.CUB","BLUE"},
{"LETERNAL.CUB","ETERNAL"},
{"LSELENUM.CUB","SELENIUM"},
{"LSEPIA.CUB","SEPIA"},
{"OJ19M2.CUB","5219 OG JPG -2"},
{"OJ19M4.CUB","5219 OG JPG -4"},
{"OJ19MS.CUB","5219 OG JPG -S"},
{"OJ19P2.CUB","5219 OG JPG +2"},
{"OJ19P4.CUB","5219 OG JPG +4"},
{"OR19M2.CUB","5219 OG RAW -2"},
{"OR19M4.CUB","5219 OG RAW -4"},
{"OR19MS.CUB","5219 OG RAW -S"},
{"OR19P2.CUB","5219 OG RAW +2"},
{"OR19P4.CUB","5219 OG RAW +4"},
{"S5PROBW.CUB","S5 PRO B/W"},
{"S5PRO_F2.CUB","S5 PRO F2"},
{"SJ19M2.CUB","5219 S1 JPG -2"},
{"SJ19M4.CUB","5219 S1 JPG -4"},
{"SJ19MS.CUB","5219 S1 JPG -S"},
{"SJ19P2.CUB","5219 S1 JPG +2"},
{"SJ19P4.CUB","5219 S1 JPG +4"},
{"SMOOTH33.CUB","M240 SMOOTH"},
{"SR19M2.CUB","5219 S1 RAW -2"},
{"SR19M4.CUB","5219 S1 RAW -4"},
{"SR19MS.CUB","5219 S1 RAW -S"},
{"SR19P2.CUB","5219 S1 RAW +2"},
{"TONEKOD.CUB","TONE 1"},
{"TONEKOD2.CUB","TONE 2"},
{"TONEKOD3.CUB","TONE 3"},
{"X2DII.CUB","X2D II"},
};
/* 使用已有读卡快照。未收录的自选表仍显示原文件名。 */
unsigned brand_shown(unsigned slot,char *out,unsigned cap){
    unsigned ok=((unsigned(*)(unsigned,char*,unsigned))0xe80730)(slot,out,cap);
    if(!ok)return 0;
    for(unsigned i=0;i<sizeof(names)/sizeof(names[0]);i++){
        unsigned j=0;
        while(out[j] && out[j]==names[i].file[j])j++;
        if(out[j] || names[i].file[j])continue;
        for(j=0;j+1<cap && names[i].title[j];j++)out[j]=names[i].title[j];
        out[j]=0;
        break;
    }
    return ok;
}