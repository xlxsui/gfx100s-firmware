/* P6 在原厂联机传图任务中采集 TCP、DHD 和 SDIO 的同段计数。 */
#define RX_BUSY_LIMIT WORD(0x4667cb4)
#define OCTET(a) (*(volatile Byte *)(a))
#define HALF(a) (*(volatile unsigned short *)(a))
#define NET_TX WORD(0x3bf247c)
#define NET_FAIL WORD(0x3bf2480)
#define NET_RX WORD(0x3bf2464)

static U radio(void);
static struct {
  U pub, bus, host, changed, net, failed, enqueued, transmitted, errors, writes, reads, rx;
  U depth, blocked, stalled, pending, before_tx, before_wr, before_rx;
  U flight, credit, free, stall_tx, stall_wr, stall_rx, limit;
} link;

/* 只沿当前数据态接口取驱动对象，断线或更换接口时停止采样。 */
static int link_live(void) {
  return link.pub && radio() == link.pub && WORD(link.pub + 4) == link.bus;
}

/* 保存累计值，临时放宽接收未排空时的收尾发送预算，保持正常预算和总线配置。 */
static void link_begin(U pub, int pm_ok) {
  link.pub = link.changed = 0;
  if (!pub)
    return;
  U bus = WORD(pub + 4);
  if (!bus || WORD(bus) != pub || !OCTET(bus + 0x241))
    return;
  U sdh = WORD(bus + 4), host = sdh ? WORD(sdh + 4) : 0;
  if (!host)
    return;
  link.bus = bus;
  link.host = host;
  link.depth = link.blocked = link.stalled = 0;
  link.net = NET_TX;
  link.failed = NET_FAIL;
  link.rx = NET_RX;
  link.enqueued = WORD(bus + 0x1ec);
  link.transmitted = WORD(pub + 0x40);
  link.errors = WORD(pub + 0x60);
  link.writes = WORD(host + 0xcc);
  link.reads = WORD(host + 0xc8);
  if (pm_ok && RX_BUSY_LIMIT == 1) {
    RX_BUSY_LIMIT = 4;
    link.changed = 1;
  }
  link.limit = RX_BUSY_LIMIT;
  link.pub = pub;
}

/* 在首次长等待前只读三个计数，避免每个包写日志。 */
static void link_before(void) {
  if (!link_live())
    return;
  link.before_tx = WORD(link.pub + 0x40);
  link.before_wr = WORD(link.host + 0xcc);
  link.before_rx = NET_RX;
}

/* 记录 500 ms 等待窗口的实际进展，以及此时芯片信用、流控和发送池。 */
static void link_stall(U sock) {
  if (!link_live())
    return;
  U bus = link.bus, pool = WORD(0x3b76650);
  link.flight = WORD(sock + 0x168) - WORD(sock + 0x160);
  link.pending = HALF(bus + 0x5e);
  link.credit = OCTET(bus + 0x121) | ((U)OCTET(bus + 0x122) << 8)
              | ((U)OCTET(bus + 0x120) << 16) | ((U)OCTET(bus + 0x41) << 24);
  link.free = pool ? WORD(pool + 0xc) : 0xffff;
  link.stall_tx = WORD(link.pub + 0x40) - link.before_tx;
  link.stall_wr = WORD(link.host + 0xcc) - link.before_wr;
  link.stall_rx = NET_RX - link.before_rx;
  link.stalled = 1;
}

/* 只在实际等待后采样，统计有积压且可用信用不足的次数。 */
static void link_wake(void) {
  if (!link_live())
    return;
  U bus = link.bus, q = HALF(bus + 0x5e);
  if (q > link.depth)
    link.depth = q;
  if (q && (Byte)(OCTET(bus + 0x122) - OCTET(bus + 0x121) - 2) > 125)
    link.blocked++;
}

/* 传输返回即恢复原预算，先冻结计数，再交给原有日志批量写出。 */
static void link_end(void) {
  if (link.changed && RX_BUSY_LIMIT == 4)
    RX_BUSY_LIMIT = 1;
  if (!link_live()) {
    link.pub = 0;
    return;
  }
  link.net = NET_TX - link.net;
  link.failed = NET_FAIL - link.failed;
  link.rx = NET_RX - link.rx;
  link.enqueued = WORD(link.bus + 0x1ec) - link.enqueued;
  link.transmitted = WORD(link.pub + 0x40) - link.transmitted;
  link.errors = WORD(link.pub + 0x60) - link.errors;
  link.writes = WORD(link.host + 0xcc) - link.writes;
  link.reads = WORD(link.host + 0xc8) - link.reads;
}

/* 大段固定增加四条事件，仅有长等待时再加两条。 */
static void link_report(U id) {
  if (!link.pub)
    return;
  LOG(0x50435340, id, link.net, link.failed, link.enqueued);
  LOG(0x50435341, id, link.transmitted, link.errors, link.rx);
  LOG(0x50435342, id, link.writes, link.reads, link.limit);
  LOG(0x50435343, id, link.depth, link.blocked, link.changed);
  if (link.stalled) {
    LOG(0x50435344, id, link.flight, link.credit, (link.free << 16) | link.pending);
    LOG(0x50435345, id, link.stall_tx, link.stall_wr, link.stall_rx);
  }
}
