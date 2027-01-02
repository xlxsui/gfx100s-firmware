/* R35 无线联机传图模块。只在 PCSS 任务中调整套接字、大对象省电模式及选配的发送预算。 */
typedef unsigned U;
typedef unsigned char Byte;
#define FN(a, r, ...) ((r (*)(__VA_ARGS__))(a))
#define WORD(a) (*(volatile U *)(a))
#define LOG FN(0x88a190, void, U, U, U, U, U)
#define OPTIONS FN(0x43bc010, int, U, U, U, const U *, U)
#define TRANSFER FN(0x2575ad4, int, U *)
#define IOCTL FN(0x43c5894, int, U, U, U *, U, U, U)
#define SKIP 32767
#if defined(PCSS_P9) || defined(PCSS_P10)
#define PCSS_P8
#endif
#ifdef PCSS_P8
#define PCSS_P7
#endif
#ifdef PCSS_P7
#define PCSS_P6
#endif
#if defined(PCSS_P5) || defined(PCSS_P6)
#define PCSS_TCP_TRACE
#endif
#if defined(PCSS_P4) || defined(PCSS_TCP_TRACE)
#define PCSS_METRICS
#endif
#ifdef PCSS_P5
/* 仅限制单次占用，队列仍为 P3 的 128 KiB，按 1460 字节参考段取 48 段。 */
#define BURST 70080u
#endif

/* 单个 PCSS 发送任务串行处理描述符，循环中只更新内存计数。 */
static struct {
  U active, accepted, sends, partial, waits, ticks, longest, errors;
#ifdef PCSS_METRICS
  U first_write, prefix_bytes, prefix_ticks, slow_count, slow_ticks, stalls;
  U prefix_start;
#endif
#ifdef PCSS_TCP_TRACE
  U large, send_ticks, send_peak, max_write, sampled;
  U congestion, peer, queued, retries, rto;
#endif
} stat;

#ifdef PCSS_P6
#include "pcss_p6.h"
#ifdef PCSS_P7
#include "pcss_p7.h"
#endif
#endif

#ifdef POWER_TRACE
/* 无线实验的传图有效负载累计值，供后台流量分组。 */
static U pcss_bytes;
#endif

/* 原厂计时器每拍 10 ms。 */
static U now(void) {
  U t = 0;
  FN(0x12b7148, void, U *, U *)(&t, 0);
  return t;
}

#ifdef PCSS_P8
#include "pcss_p8.h"
#endif

/* 原厂先设置发送容量，随之改写低水位，因此低水位最后单独设置。 */
int pcss_options(U fd, U level, U opt, const U *original, U len) {
#ifdef PCSS_P4
  const U wide = 256 * 1024, threshold = 16384;
  int h = OPTIONS(fd, level, opt, &wide, len);
  int l = h < 0 ? SKIP : OPTIONS(fd, level, 0x1003, &threshold, len);
  LOG(0x50435338, fd, h, l, 4);
  if (h >= 0 && l >= 0) {
    LOG(0x50435330, fd, h, l, l);
    return l;
  }
  /* 容量或低水位被拒时重新配置整套 P3 参数。 */
#endif
  const U high = 128 * 1024, low = 8192;
  int a = OPTIONS(fd, level, opt, &high, len);
  int b = a < 0 ? SKIP : OPTIONS(fd, level, 0x1003, &low, len);
  int rc = a < 0 || b < 0 ? OPTIONS(fd, level, opt, original, len) : b;
#ifdef PCSS_P7
#ifdef PCSS_P8
  /* 传图专用连接恢复拥塞窗口收缩，重传间隔仍随 RTT 和退避级数动态增长。 */
  const U on = 1, floor = 400;
  /* 允许接收端一次报告多个缺口，减少逐洞等待超时。 */
  meter.sack_rc = OPTIONS(fd, 6, 0x40, &on, 4);
  stability.cc_rc = OPTIONS(fd, 6, 0x200, &on, 4);
  stability.rto_rc = OPTIONS(fd, 6, 0x4009, &floor, 4);
#ifdef PCSS_P10
  LOG(0x50435338, fd, high, low, 10);
#elif defined(PCSS_P9)
  LOG(0x50435338, fd, high, low, 9);
#else
  LOG(0x50435338, fd, high, low, 8);
#endif
#else
  const U off = 0;
  meter.sack_rc = OPTIONS(fd, 6, 0x40, &off, 4);
  LOG(0x50435338, fd, high, low, 7);
#endif
#elif defined(PCSS_P6)
  LOG(0x50435338, fd, high, low, 6);
#elif defined(PCSS_P5)
  LOG(0x50435338, fd, high, low, 5);
#endif
  LOG(0x50435330, fd, a, b, rc);
  return rc;
}

#ifdef PCSS_TCP_TRACE
/* 与原厂 send 的句柄获取和释放成对使用，只在长等待期间读一次连接字段。 */
static void sample_tcp(U fd) {
  stat.sampled = 1;
  U sock = FN(0x44958bc, U, U)(fd);
  if (!sock)
    return;
  if (*(volatile Byte *)(sock + 0x44) == 6) {
    stat.congestion = WORD(sock + 0x184);
    stat.peer = WORD(sock + 0x18c);
    stat.queued = WORD(sock + 0x58);
    stat.retries = WORD(sock + 0x30c);
    stat.rto = WORD(sock + 0x14c);
#ifdef PCSS_P6
    link_stall(sock);
#endif
    stat.sampled = 2;
  }
  FN(0x4495a38, int, U, U, U, U)(sock, fd, 0, 0);
}
#endif

/* 仍由原厂 select 阻塞，统计跨过时钟节拍的等待和最长等待。 */
int pcss_select(U n, U rd, U wr, U ex, U timeout) {
  U t = stat.active ? now() : 0;
  int (*wait_write)(U, U, U, U, U) = FN(0x43bc030, int, U, U, U, U, U);
  int rc;
#ifdef PCSS_P7
  if (stat.active && stat.large && link_live()) {
    link_before();
    meter.before_blocked = credit_blocked();
#ifdef PCSS_P10
    if (HALF(link.bus + 0x5e))
      adapt.clear = 0;
#endif
  }
#endif
#ifdef PCSS_TCP_TRACE
#ifdef PCSS_P8
  if (stat.active && stat.large && !timeout && wr && !rd && !ex && n && n <= 32) {
    U mask = WORD(wr);
    /* 锁 0x93 归原厂持有。只有连续等待可写超过 20 秒才退出本次传输。 */
    do {
      U interval[2] = {0, 500000};
      WORD(wr) = mask;
      rc = wait_write(n, rd, wr, ex, (U)interval);
      if (rc > 0)
        break;
      if (rc < 0 || now() - t >= 2000) {
        stability.exit_reason = rc < 0 ? 1 : 2;
        rc = -255;
        break;
      }
#ifdef PCSS_P10
      adapt.clear = 0;
      adapt.tick = now();
#endif
      if (!stat.sampled)
        sample_tcp(n - 1);
    } while (1);
  } else
#else
  /* PCSS 只等待一个写描述符。首次超过 500 ms 时取样，恢复原集合再继续原厂等待。 */
  if (stat.active && stat.large && !stat.sampled && !timeout && wr && n && n <= 32) {
    U interval[2] = {0, 500000};
    U mask = WORD(wr);
#if defined(PCSS_P6) && !defined(PCSS_P7)
    link_before();
#endif
    rc = wait_write(n, rd, wr, ex, (U)interval);
    if (rc == 0) {
      sample_tcp(n - 1);
      WORD(wr) = mask;
      rc = wait_write(n, rd, wr, ex, timeout);
    }
  } else
#endif
#endif
    rc = wait_write(n, rd, wr, ex, timeout);
  if (stat.active) {
    U elapsed = now() - t;
#ifdef PCSS_P10
    if (stat.large) {
      adapt.tick = t + elapsed;
      if (elapsed && rc > 0)
        adapt_wake(link_live());
    }
#endif
#ifdef PCSS_METRICS
#ifdef PCSS_P6
    if (elapsed) {
      link_wake();
#ifdef PCSS_P7
      meter_wake();
#ifdef PCSS_P8
      if (rc > 0 && stability.next && now() - stat.prefix_start >= stability.next)
        sample_rate(now() - stat.prefix_start);
#endif
#endif
    }
#endif
    if (elapsed >= 20) {
      stat.slow_count++;
      stat.slow_ticks += elapsed;
      stat.stalls += elapsed >= 100;
    }
#endif
    stat.waits += elapsed != 0;
    stat.ticks += elapsed;
    if (elapsed > stat.longest)
      stat.longest = elapsed;
  }
  return rc;
}

/* 仅累计 TCP 实收字节，错误码继续由原有发送循环处理。 */
int pcss_send(U fd, U data, U size, U flags) {
  U submit = size;
#ifdef PCSS_P7
  if (stat.active && stat.large && !stat.sends)
    meter_attach(fd);
#endif
#ifdef PCSS_TCP_TRACE
  U t = stat.active ? now() : 0;
#endif
#ifdef PCSS_P5
  if (stat.active && stat.large && size > BURST)
    submit = BURST;
#endif
  int rc = FN(0x43bbf90, int, U, U, U, U)(fd, data, submit, flags);
  if (stat.active) {
#ifdef PCSS_TCP_TRACE
    U dt = now() - t;
    stat.send_ticks += dt;
    if (dt > stat.send_peak)
      stat.send_peak = dt;
    if (rc > 0 && (U)rc > stat.max_write)
      stat.max_write = rc;
#endif
    stat.sends++;
    if (rc < 0) {
      stat.errors++;
    } else {
      stat.accepted += rc;
#ifdef PCSS_METRICS
      if (!stat.first_write)
        stat.first_write = rc;
      if (!stat.prefix_bytes && stat.accepted >= 1048576) {
        stat.prefix_bytes = stat.accepted;
        stat.prefix_ticks = now() - stat.prefix_start;
      }
#endif
#ifdef POWER_TRACE
      __atomic_fetch_add(&pcss_bytes, (U)rc, __ATOMIC_RELAXED);
#endif
      stat.partial += (U)rc < submit;
    }
  }
  return rc;
}

/* 使用本版驱动持有的 DHD 上下文，确认接口已经进入数据态。 */
static U radio(void) {
  U dev = WORD(0x3b76014);
  U pub = dev ? WORD(dev + 12) : 0;
  return pub && *(volatile Byte *)(pub + 0x17) == 2 ? pub : 0;
}

/* 用两个有符号半字存放配套的状态码。 */
static U pair(int a, int b) { return ((U)a << 16) | (b & 65535); }

/* 大对象每段在同步发送内部切换 PM，回调之后同路径恢复，避免跨消息持有状态。 */
int pcss_payload(U *req) {
  U header = WORD(0x399b144);
  if (header != 0x10090002 && header != 0x101b0002)
    return TRANSFER(req);
  U id = WORD(0x399b148), index = WORD(0x399b1c4), bytes = req[4];
  U begin = now(), old = SKIP, zero = 0;
  int get = SKIP, set = SKIP, restore = SKIP;
  U pub = bytes >= 131072 ? radio() : 0;
  if (pub) {
    get = IOCTL(pub, 85, &old, 4, 0, 0);
    if (get == 0 && (old == 1 || old == 2))
      set = IOCTL(pub, 86, &zero, 4, 1, 0);
  }
  U start = now();
  stat.accepted = stat.sends = stat.partial = stat.waits = 0;
  stat.ticks = stat.longest = stat.errors = 0;
#ifdef PCSS_METRICS
  stat.first_write = stat.prefix_bytes = stat.prefix_ticks = 0;
  stat.slow_count = stat.slow_ticks = stat.stalls = 0;
  stat.prefix_start = start;
#endif
#ifdef PCSS_TCP_TRACE
  stat.large = bytes >= 131072;
  stat.send_ticks = stat.send_peak = stat.max_write = stat.sampled = 0;
#endif
#ifdef PCSS_P6
  link_begin(pub, get == 0);
#ifdef PCSS_P7
#ifdef PCSS_P10
  adapt_begin(start);
#elif defined(PCSS_P9)
  recovery.paused = recovery.windows = recovery.extra = 0;
#endif
  meter.flags = meter.emitted = meter.repeated = meter.packets = 0;
  meter.fast = meter.backed_off = meter.dup_peak = 0;
  meter.sampled_waits = meter.queue_over_window = meter.credit_return = meter.no_progress = 0;
#endif
#endif
#ifdef PCSS_P8
  stability.count = stability.exit_reason = stability.next = 0;
  if (stat.large) {
    LOG(0x5043534a, id, bytes, index, pair(stability.cc_rc, stability.rto_rc));
    if (get == 0 && link_live())
      sample_rate(0);
  }
#endif
  __atomic_store_n(&stat.active, 1, __ATOMIC_RELAXED);
  int rc = TRANSFER(req);
  __atomic_store_n(&stat.active, 0, __ATOMIC_RELAXED);
#ifdef PCSS_P6
#ifdef PCSS_P7
  __atomic_store_n(&meter.socket, 0, __ATOMIC_RELEASE);
#endif
  link_end();
#endif
  U done = now();
  if (set == 0)
    restore = radio() == pub ? IOCTL(pub, 86, &old, 4, 1, 0) : -32000;
#ifdef PCSS_METRICS
  /* 仅在完整大段成功入队、PM 已恢复且无线接口仍在时读取末端快照。
     Broadcom GET_RATE 的单位为 0.5 Mbps，GET_RSSI 使用带空 MAC 的 scb_val。 */
  U rate = 0, signal[3] = {0, 0, 0};
  int rate_rc = SKIP, signal_rc = SKIP;
  if (get == 0 && rc == 0 && stat.accepted == bytes && radio() == pub) {
    rate_rc = IOCTL(pub, 12, &rate, sizeof(rate), 0, 0);
    if (rate_rc == 0 && radio() == pub)
      signal_rc = IOCTL(pub, 127, signal, sizeof(signal), 0, 0);
  }
#endif
  U end = now();
  LOG(0x50435331, id, pair(header >> 16, index), bytes, rc);
  LOG(0x50435332, id, stat.accepted, done - start, end - begin);
  LOG(0x50435333, id, stat.sends, stat.partial, stat.errors);
  LOG(0x50435334, id, stat.waits, stat.ticks, stat.longest);
#ifdef PCSS_METRICS
  LOG(0x50435336, id, stat.first_write, stat.prefix_bytes, stat.prefix_ticks);
  LOG(0x50435337, id, stat.slow_count, stat.slow_ticks, stat.stalls);
  LOG(0x50435339, id, pair(rate_rc, signal_rc), rate, signal[0]);
#endif
#ifdef PCSS_TCP_TRACE
  LOG(0x5043533a, id, stat.send_ticks, stat.send_peak, stat.max_write);
  if (stat.sampled == 2) {
    LOG(0x5043533b, id, stat.congestion, stat.peer, stat.queued);
    LOG(0x5043533c, id, stat.retries, stat.rto, stat.sampled);
  } else {
    LOG(0x5043533c, id, 0, 0, stat.sampled);
  }
#endif
#ifdef PCSS_P6
  link_report(id);
#ifdef PCSS_P7
  if (stat.large)
    meter_report(id);
#endif
#endif
#ifdef PCSS_P8
  if (stat.large)
    stability_report(id);
#endif
  LOG(0x50435335, id, pair(old, get), pair(set, restore), pub != 0);
  return rc;
}
