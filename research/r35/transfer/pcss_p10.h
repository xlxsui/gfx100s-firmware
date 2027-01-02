/* P10 基于 P8 原始补发策略，仅在恢复到 16 段前、驱动通畅时小幅增加拥塞避免增量。
   网络栈只更新内存。时间来自传图任务原有的 10 ms 时钟采样。 */
static struct {
  volatile U tick, clear, repeats;
  U last_repeats, ready, active, start, drops, completed, total, peak;
  U blocked, windows, extra, repeat_bytes;
} adapt;

/* 每个大对象独立统计，首次慢启动达到 16 段后再监测收缩。 */
static void adapt_begin(U tick) {
  adapt.tick = tick;
  adapt.clear = adapt.repeats = adapt.last_repeats = 0;
  adapt.ready = adapt.active = adapt.drops = adapt.completed = 0;
  adapt.total = adapt.peak = adapt.blocked = adapt.windows = adapt.extra = 0;
  adapt.repeat_bytes = 0;
}

/* 传图任务在有实际等待后读取队列。只有两次连续空队列且有写入进展才允许加速。 */
__attribute__((noinline))
static void adapt_wake(U live) {
  U repeated = adapt.repeats;
  if (!live || HALF(link.bus + 0x5e) ||
      (Byte)(OCTET(link.bus + 0x122) - OCTET(link.bus + 0x121) - 2) > 125 ||
      OCTET(link.bus + 0x41) || WORD(link.host + 0xcc) == link.before_wr ||
      repeated != adapt.last_repeats) {
    adapt.clear = 0;
  } else if (adapt.clear < 2) {
    adapt.clear++;
  }
  adapt.last_repeats = repeated;
}

/* 从已到达 16 段后首次跌破该值开始计时，记录恢复至 16 段的累计耗时。 */
static void observe_window(U window, U target) {
  if (window >= target) {
    adapt.ready = 1;
    if (adapt.active) {
      U elapsed = adapt.tick - adapt.start;
      adapt.active = 0;
      adapt.completed++;
      adapt.total += elapsed;
      if (elapsed > adapt.peak)
        adapt.peak = elapsed;
    }
  } else if (adapt.ready && !adapt.active) {
    adapt.active = 1;
    adapt.start = adapt.tick;
    adapt.drops++;
  }
}

/* 每次重复立即停止额外增长，补发顺序、尾段及超时全部由原栈决定。 */
static void adapt_repeat(U sock, U n) {
  adapt.clear = 0;
  adapt.repeats++;
  observe_window(WORD(sock + 0x184), 16u * HALF(sock + 0x330));
  if (adapt.active)
    adapt.repeat_bytes += n;
}

/* 已退出快速恢复且窗口处于 8 至 16 段之间，最多增加原增量的四分之一。 */
__attribute__((used, noinline))
static U ack_growth(U sock, U increment, U window, U threshold) {
  U next = window + increment;
  if (sock != __atomic_load_n(&meter.socket, __ATOMIC_ACQUIRE))
    return next;
  U mss = HALF(sock + 0x330), target = 16 * mss;
  observe_window(window, target);
  if (adapt.active && window > threshold && window >= 8 * mss &&
      next < target && !WORD(sock + 0x30c) && !(HALF(sock + 0x33a) & 8)) {
    U bonus = increment >> 2;
    if (adapt.clear < 2 || adapt.last_repeats != adapt.repeats) {
      adapt.blocked++;
    } else if (bonus && next + bonus <= target && next + bonus <= WORD(sock + 0x18c)) {
      adapt.windows++;
      adapt.extra += bonus;
      next += bonus;
    }
  }
  if (next >= target)
    observe_window(next, target);
  return next;
}

/* 每张图汇总三条，保留未恢复次数，避免把传图结束计入成功恢复。 */
static void adapt_report(U id) {
  LOG(0x5043534d, id, 0, adapt.windows, adapt.extra);
  LOG(0x5043534e, id, adapt.drops, adapt.completed, adapt.total);
  LOG(0x5043534f, id, adapt.peak, adapt.blocked, adapt.repeat_bytes);
}
