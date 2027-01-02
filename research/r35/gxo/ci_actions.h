/* GFX100S 2.13 无线台固定动作。普通键、菜单观测和本地定时录像共用 GXO1 操作 5。 */
#define CI_API 0x434933u
#define CI_RECORD 19u
#define CI_MOVIE_AF 20u
#define CI_STATE 0u
#define CI_POINT 21u
#define CI_AIM 22u
#define CI_RACK 23u
#define CI_RETURN 24u
#define CI_DISPLAY 25u
/* 键号来自 2.13 的事件名称表，顺序与 PC 的 CI_KEYS 保持一致。 */
static const U ci_key[] = {
    0, 0x3a, 0x3e, 0x40, 0x3c, 0x42, 0x24, 0x25, 0x26, 0x2022,
    0x43, 0x44, 0x2b, 0x21, 0x203f, 0x3b, 0x3d, 0x3f, 0x41
};
/* 仅接收预定义动作，录像限定在视频待机中申请，时长为 1 至 30 秒。 */
static int ci_valid(const Gxo1HilTestReq *r) {
  U minimum=r->arg1==CI_RECORD ? 1000 : 0;
#ifdef R35_MOVIE_AF
  if (r->arg1==CI_RETURN || r->arg1==CI_DISPLAY) return !r->arg2;
  if (r->arg1==CI_MOVIE_AF) minimum=5000;
#endif
  if (minimum
#ifdef R35_MOVIE_AF
      || (r->arg1>=CI_POINT && r->arg1<=CI_RACK)
#endif
      ) {
    /* 停录后即使已经回到待机，原厂仍会保留录制页编号，直到下一次菜单切换。 */
    U screen=U32(0x1cc6424);
    U standby=screen==0x100 || screen==0x11d || screen==0x208;
#ifdef R35_MOVIE_AF
    /* 实机在普通 4K60P 空闲取景期间会从 0x100 转入 0x102。 */
    standby |= screen==0x102;
    if (r->arg1>=CI_POINT && r->arg1<=CI_RACK)
      return MOVIE_MODE==1 && UI==3 && standby && (r->arg1==CI_POINT || r->arg2<256*192);
#endif
    return MOVIE_MODE==1 && UI==3 && standby &&
           r->arg2>=minimum && r->arg2<=30000;
  }
  return r->arg1<sizeof(ci_key)/sizeof(ci_key[0]) && !r->arg2;
}
/* 采集菜单节点、当前行和实际屏幕编号。最后一项保留录像格式字段。 */
static void ci_state(void) {
  result.aux[0]=U32(0x1cc6424);
  result.aux[1]=U32(0x1b07e80);
  result.aux[2]=U32(0x1b07e84);
  result.aux[3]=U32(0x1b07e8c);
  result.aux[4]=U8(0x1c97f26)|(U8(0x1c97f28)<<8)|(MOVIE_MODE<<16);
}
/* 复用原厂的 S1 和 S2 顺序，松手顺序与按下相反。 */
static U ci_shutter(U expected) {
  if (MOVIE_MODE!=expected || UI!=3 || HALF) return HIL_ST_ERR_BUSY;
  if (post(7)) return HIL_ST_ERR_BUSY;
  delay(4);
  int fail=MOVIE_MODE!=expected || UI!=3 || post(8);
  if (!fail) {
    delay(8);
    fail=post(0x808);
  }
  if (post(0x807)) fail=1;
  return fail ? HIL_ST_ERR_MODE : 0;
}
#ifdef R35_MOVIE_AF
/* 从原厂的背屏对焦框换算到 256×192 无线缩略图坐标。0 表示当前无区域框。 */
static U ci_point(void) {
  if (!U32(0x1c9160c)) return 0;
  U x=(U16(0x1c91610)+U16(0x1c91614)+4)/8;
  U y=(U16(0x1c91612)+U16(0x1c91616)+4)/8;
  return x<256 && y<192 ? x|(y<<8) : 0;
}
/* 按画面目标移动原厂拨杆，每步按原厂画框反馈决定下一步，不直接写入对焦坐标。 */
static U ci_aim(U target, U mode) {
  U prev=0;
  for (U i=0;i<=16;i++) {
    U pt=ci_point();
    if (!pt || MOVIE_MODE!=mode || UI!=3 || HALF) return HIL_ST_ERR_MODE;
    int dx=(int)(target&255)-(int)(pt&255), dy=(int)(target>>8)-(int)(pt>>8);
    U key=dx>10 ? 0x3c : dx< -10 ? 0x40 : dy>10 ? 0x3e : dy< -10 ? 0x3a : 0;
    if (!key) return 0;
    if (pt==prev || i==16) return HIL_ST_ERR_TIMEOUT;
    prev=pt;
    if (post(key)) return HIL_ST_ERR_BUSY;
    delay(6);
    if (post(key|0x800)) return HIL_ST_ERR_MODE;
    delay(22);
  }
  return HIL_ST_ERR_TIMEOUT;
}
/* 本地测量三秒半按，定时停录由外层任务负责。只采样原厂镜头和测量结果。 */
static U ci_measure_focus(U start) {
  while (MOVIE_MODE==2 && tick()-start<100) delay(2);
  if (MOVIE_MODE!=2) return HIL_ST_ERR_MODE;
  U first=POS;
  if (HALF || post(7)) return HIL_ST_ERR_BUSY;
  U begin_half=tick(), fired=U32(0x86d5e4), commands=0;
  report.before=first;
  report.first_motion=report.span=report.peak=sample.peak_ms=0;
  while (MOVIE_MODE==2 && tick()-begin_half<300) {
    delay(2);
    U pos=POS, elapsed=(tick()-begin_half)*10;
    int delta=(int16_t)pos-(int16_t)first;
    U distance=(U)(delta<0 ? -delta : delta);
    U cmd=U16(0x3546708);
    if (cmd==0x38) commands|=1;
    if (cmd==0x10e) commands|=2;
    if (distance && !report.first_motion) report.first_motion=elapsed;
    if (distance>report.span) report.span=distance;
    U score=U32(0x32ad9e8);
    if (score>report.peak) {
      report.peak=score;
      sample.peak_ms=elapsed;
    }
  }
  report.after=POS;
  report.elapsed=tick()-begin_half;
  if (post(0x807)) return HIL_ST_ERR_MODE;

  /* 复用规格字的高半字，记录 AF-S、AF-C 指令和复测到期增量。 */
  result.aux[4]=(commands<<16)|((U32(0x86d5e4)-fired)<<18);
  report.phase=6;
  return 0;
}
#endif
/* 停录由机身本地时钟触发，断开无线时仍能松手。若已经自行停录，避免再次启动。 */
static U ci_record(U duration) {
  U begin=tick(), rc=ci_shutter(1);
  if (rc) return rc;
  /* R35 开录从待机 1 进入准备 3，录制为 2。 */
  while (tick()-begin<500) {
    U mode=MOVIE_MODE;
    if (mode!=1 && mode!=3) break;
    delay(5);
  }
  result.aux[0]=(tick()-begin)*10;
  if (MOVIE_MODE!=2) return HIL_ST_ERR_TIMEOUT;
  result.done_steps=1;
  U start=tick();
  U focus_rc=0;
#ifdef R35_MOVIE_AF
  U point_a=0, point_b=0, first_pos=0;
  if (job.arg1==CI_MOVIE_AF || job.arg1==CI_RACK) focus_rc=ci_measure_focus(start);
  if (job.arg1==CI_RACK && !focus_rc) {
    point_a=ci_point();
    first_pos=report.after;
    delay(40);
    focus_rc=ci_aim(job.arg2,2);
    point_b=ci_point();
    if (!focus_rc && point_a!=point_b) focus_rc=ci_measure_focus(tick());
    else if (!focus_rc) focus_rc=HIL_ST_ERR_MODE;
  }
#endif
  while (MOVIE_MODE==2 && (tick()-start)*10<duration) delay(2);
  result.aux[1]=(tick()-start)*10;
  if (MOVIE_MODE!=2) return HIL_ST_ERR_MODE;
#ifdef R35_MOVIE_AF
  U final_pos=POS;
#endif
  U end=tick();
  rc=ci_shutter(2);
  if (rc) return rc;
  /* 停录后经过保存 4，回到待机 1 后再交还 Wi-Fi。 */
  while (tick()-end<800) {
    U mode=MOVIE_MODE;
    if (mode!=2 && mode!=4) break;
    delay(5);
  }
  result.aux[2]=(tick()-end)*10;
  result.aux[3]=MOVIE_MODE;
  result.aux[4]|=U8(0x1c97f26)|(U8(0x1c97f28)<<8);
#ifdef R35_MOVIE_AF
  if (job.arg1==CI_MOVIE_AF || job.arg1==CI_RACK) result.aux[3]|=final_pos<<16;
  if (job.arg1==CI_RACK) {
    /* 双点任务以两个落点和首次半按的镜头位置替代起停耗时。 */
    result.aux[0]=point_a|(point_b<<16);
    result.aux[2]=first_pos;
  }
#endif
  if (MOVIE_MODE!=1) return HIL_ST_ERR_TIMEOUT;
  result.done_steps=2;
  return focus_rc;
}
/* HIL 任务在本地串行执行，导航之后等待 UI 消抖再读菜单。 */
static U ci_execute(void) {
  if (!idle() || HALF || !ci_valid(&job)) return HIL_ST_ERR_BUSY;
#ifdef R35_MOVIE_AF
  /* 机身本地连续返回，回到取景立即停止，避免在取景界面切换显示。 */
  if (job.arg1==CI_RETURN) {
    for (U i=0; i<6 && UI!=3 && idle() && !HALF; ++i) {
      if (post(9)) return HIL_ST_ERR_BUSY;
      delay(8);
      if (post(0x809)) return HIL_ST_ERR_MODE;
      ++result.done_steps;
      delay(40);
    }
    ci_state();
    return UI==3 ? 0 : HIL_ST_ERR_TIMEOUT;
  }
  if (job.arg1==CI_DISPLAY) {
    lcd_state();
    result.done_steps=1;
    return 0;
  }
  if (job.arg1==CI_POINT || job.arg1==CI_AIM) {
    U rc=job.arg1==CI_AIM ? ci_aim(job.arg2,1) : 0;
    result.aux[0]=ci_point();
    result.aux[1]=U16(0x1c97f46);
    result.aux[2]=POS;
    result.aux[3]=U32(0x1cc6424);
    result.aux[4]=U8(0x1c97f26)|(U8(0x1c97f28)<<8);
    result.done_steps=!rc;
    return rc;
  }
  if (job.arg1==CI_RACK) return ci_point() ? ci_record(15000) : HIL_ST_ERR_MODE;
#endif
  if (job.arg1==CI_RECORD || job.arg1==CI_MOVIE_AF) return ci_record(job.arg2);
  if (job.arg1!=CI_STATE) {
    U key=ci_key[job.arg1];
    if (post(key)) return HIL_ST_ERR_BUSY;
    delay(8);
    if (post(key|0x800)) return HIL_ST_ERR_MODE;
    delay(25);
  }
  ci_state();
  result.done_steps=1;
  return 0;
}
