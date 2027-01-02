/* P9 仅为在传的 PCSS 大对象调整快速恢复与拥塞避免，保留原厂慢启动和超时退避。 */
static struct {
  U paused, edge, windows, extra;
} recovery;

/* SACK 块按到达顺序链接。只在刚补齐最远已收块前的缺口时暂停本轮连发。
   发送游标、重传队列及计时器继续由原栈维护。同一边界再次进入时沿用原策略。 */
static void finish_gaps(U sock, U after) {
  U flags = HALF(sock + 0x33a);
  if ((flags & 0x2008) != 0x2008 || !(HALF(sock + 0x338) & 0x40) ||
      (recovery.paused && recovery.edge == after))
    return;
  U edge = after, left = after - 1;
  for (U node = WORD(sock + 0x124); node; node = WORD(node)) {
    U end = WORD(node + 12);
    if ((int)(end - edge) > 0) {
      edge = end;
      left = WORD(node + 8);
    }
  }
  U tail = WORD(sock + 0x168) - edge;
  if (left == after && (int)tail >= (int)(4u * HALF(sock + 0x330))) {
    HALF(sock + 0x33a) = flags & ~0x2000u;
    recovery.edge = after;
    recovery.paused++;
  }
}

/* 仅在累计确认前进、已经退出丢包恢复且处在拥塞避免时加快小窗口增长。
   额外增量至多为原增量，原厂后续继续限制协商窗口。 */
__attribute__((used, noinline))
static U ack_growth(U sock, U increment, U window, U threshold) {
  U next = window + increment;
  if (sock != __atomic_load_n(&meter.socket, __ATOMIC_ACQUIRE) ||
      window <= threshold || !(HALF(sock + 0x338) & 0x200) ||
      WORD(sock + 0x30c) || (HALF(sock + 0x33a) & 8))
    return next;
  U mss = HALF(sock + 0x330);
  if (window < 4 * mss || next + increment > 48 * mss ||
      next + increment > WORD(sock + 0x18c))
    return next;
  recovery.windows++;
  recovery.extra += increment;
  return next + increment;
}
