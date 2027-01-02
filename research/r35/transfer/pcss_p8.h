/* P8 传图稳定性。速率快照留在 RAM，释放原厂发送锁后一次性写出。 */
static struct {
  int cc_rc, rto_rc;
  U exit_reason, count, next;
  struct { U ticks, accepted, reading; } samples[6];
} stability;

/* 在第 0、1、4、10、20、40 秒后的首次唤醒时取样。驱动接口变化或读取失败即停止。 */
static void sample_rate(U ticks) {
  static const U schedule[] = {100, 400, 1000, 2000, 4000, 0};
  U i = stability.count, rate = 0, signal[3] = {0, 0, 0};
  stability.next = 0;
  if (!link_live() || IOCTL(link.pub, 12, &rate, 4, 0, 0) || !link_live() ||
      IOCTL(link.pub, 127, signal, sizeof(signal), 0, 0))
    return;
  stability.samples[i].ticks = ticks;
  stability.samples[i].accepted = stat.accepted;
  stability.samples[i].reading = (rate << 16) | (signal[0] & 65535);
  stability.count++;
  while (i < 5 && schedule[i] <= ticks)
    i++;
  stability.next = schedule[i];
}

/* 记录各快照相对时间、累计进度和射频状态，随段末汇总落盘。 */
static void stability_report(U id) {
  for (U i = 0; i < stability.count; i++)
    LOG(0x5043534b, id, stability.samples[i].ticks, stability.samples[i].accepted,
        stability.samples[i].reading);
  LOG(0x5043534c, id, stability.exit_reason, stability.cc_rc, stability.rto_rc);
}

/* 透传栈上的第五个参数。仅大对象等待失败时跳到本机原有 -255、释放锁和回调路径。 */
__attribute__((naked)) void pcss_wait(void) {
  __asm__ volatile(
      "ldr ip,[sp]\n"
      "push {ip,lr}\n"
      "bl pcss_select\n"
      "pop {ip,lr}\n"
      "cmn r0,#255\n"
      "ldreq pc,=0x02575c2c\n"
      "bx lr\n.ltorg\n");
}
