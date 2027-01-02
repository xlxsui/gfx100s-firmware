/* P7 仅记录当前 PCSS 数据连接的序号重叠和驱动额度，不读取照片内容。 */
static struct {
  U socket, flags, emitted, repeated, packets, fast, backed_off, dup_peak;
  U sampled_waits, queue_over_window, credit_return, before_blocked, no_progress;
  int sack_rc;
} meter;

#ifdef PCSS_P10
#include "pcss_p10.h"
#elif defined(PCSS_P9)
#include "pcss_p9.h"
#endif

#if defined(PCSS_P9) || defined(PCSS_P10)
/* 0x0449c770 的输入是 r1 增量、r2 窗口、r0 阈值、r4 连接。
   返回 r1 新窗口，重放窗口缩放因子读取，继续执行原厂上限比较。 */
__attribute__((naked)) void pcss_ack(void) {
  __asm__ volatile(
      "push {r0,r2,r3,r5,r12,lr}\n"
      "mov r3,r0\n"
      "mov r0,r4\n"
      "bl ack_growth\n"
      "mov r1,r0\n"
      "pop {r0,r2,r3,r5,r12,lr}\n"
      "ldrb r2,[r4,#0x344]\n"
      "ldr pc,=0x0449c778\n.ltorg\n");
}
#endif

/* 每个大段首次提交时读取原厂连接协商标志。释放后只把地址用作身份标识。 */
static void meter_attach(U fd) {
  U sock = FN(0x44958bc, U, U)(fd);
  if (!sock)
    return;
  if (OCTET(sock + 0x44) == 6) {
    meter.flags = HALF(sock + 0x338);
    __atomic_store_n(&meter.socket, sock, __ATOMIC_RELEASE);
  }
  FN(0x4495a38, int, U, U, U, U)(sock, fd, 0, 0);
}

/* 只累计与历史最大发送序号重叠的字节，覆盖部分重叠及序号跨零。 */
__attribute__((used, noinline))
static void meter_segment(U sock, U seq, U bytes) {
  if (sock != __atomic_load_n(&meter.socket, __ATOMIC_ACQUIRE) || !bytes)
    return;
  meter.emitted += bytes;
  int overlap = (int)(WORD(sock + 0x168) - seq);
  if (overlap <= 0)
    return;
  U n = (U)overlap < bytes ? (U)overlap : bytes;
  meter.repeated += n;
  meter.packets++;
#ifdef PCSS_P10
  adapt_repeat(sock, n);
#endif
  U dup = OCTET(sock + 0x347);
  if (dup > meter.dup_peak)
    meter.dup_peak = dup;
  if (WORD(sock + 0x30c))
    meter.backed_off += n;
  else if (HALF(sock + 0x33a) & 8) {
    meter.fast += n;
#ifdef PCSS_P9
    finish_gaps(sock, seq + bytes);
#endif
  }
}

/* 原厂复制完 TCP 载荷，更新发送游标之前。回放被替换的两条加载，保留上下文。 */
__attribute__((naked)) void pcss_emit(void) {
  __asm__ volatile(
      "push {r2,r3,r12,lr}\n"
      "mov r0,r6\n"
      "ldr r1,[r11,#-40]\n"
      "ldr r2,[r11,#-60]\n"
      "bl meter_segment\n"
      "pop {r2,r3,r12,lr}\n"
      "ldr r0,[r11,#-40]\n"
      "ldr r1,[r11,#-60]\n"
      "ldr pc,=0x044a238c\n"
#ifdef PCSS_P8
      ".ltorg\n"
#endif
      );
}

/* 对照 DHD 等待首尾的可发额度。空队列时芯片暂停不算积压。 */
static U credit_blocked(void) {
  U bus = link.bus;
  return HALF(bus + 0x5e) &&
         (Byte)(OCTET(bus + 0x122) - OCTET(bus + 0x121) - 2) > 125;
}

/* 快照覆盖每个有时钟跨度的等待，包括首次长等待之后的传输。 */
static void meter_wake(void) {
  if (!link_live())
    return;
  meter.sampled_waits++;
  meter.queue_over_window += HALF(link.bus + 0x5e) > 90;
  meter.credit_return += meter.before_blocked && !credit_blocked();
  meter.no_progress += WORD(link.host + 0xcc) == link.before_wr;
}

/* PCSS 同步调用完成后统一写出，发送、确认、驱动线程均不写文件。 */
static void meter_report(U id) {
  LOG(0x50435346, id, meter.emitted, meter.repeated, meter.packets);
  LOG(0x50435347, id, meter.fast, meter.backed_off, meter.dup_peak);
  LOG(0x50435348, id, meter.sampled_waits, meter.queue_over_window, meter.no_progress);
  LOG(0x50435349, id, meter.flags, meter.sack_rc, meter.credit_return);
#ifdef PCSS_P10
  adapt_report(id);
#elif defined(PCSS_P9)
  LOG(0x5043534d, id, recovery.paused, recovery.windows, recovery.extra);
#endif
}
