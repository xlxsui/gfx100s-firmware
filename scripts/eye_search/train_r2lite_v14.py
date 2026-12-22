#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Standalone training & power-of-two INT8 quantization pipeline for R2 Lite V1.4/V1.5.

Network:
  11-layer depthwise-separable 40x40 -> 10x10 2-channel heatmap CNN (face + eye),
  1,456 INT8 weights, 134 INT32 biases, 161,800 MACs per forward pass (~12.5-15 ms
  pure forward on GFX100S Cortex-A7; ~26.7 ms mean / 30 ms median end-to-end in
  real 100Hz camera logs including resampling, contrast search, and optional 2nd scale).

Quantization contract (matches src/eye_search/r2lite_v18/tiny.inc):
  - Fold Conv2d + BatchNorm2d in float64
  - Per-output-channel power-of-two shift s in [0..18]:
      qw = round(w * 2^s) clamped to [-127, 127] (int8)
      qb = round((16 * b + (128 if last else 0)) * 2^s) + rounding half-step (int32)
      Layer 0 folds neutral-grey input centering (-128 * sum(qw)) directly into qb.
  - Hidden activations live on a /16 fixed-point grid clamped to [0, 96];
    final output is clamped to [0, 255] with 128 == logit 0.

Usage:
  # Verify architecture parameter count & MAC budget (no dataset required):
  python scripts/eye_search/train_r2lite_v14.py --inspect

  # Export weights_v14.h from an existing PyTorch checkpoint:
  python scripts/eye_search/train_r2lite_v14.py --export-ckpt student_v14.pt --score 92 --out weights_v14.h

  # Train from a prepared .npz dataset (train_x: [N,40,40] uint8, train_t: [N,2,10,10] float32,
  # train_y: [N,4,2] float32, val_x: [M,40,40] uint8, val_y: [M,4,2] float32):
  python scripts/eye_search/train_r2lite_v14.py --dataset dataset_40x40.npz --out weights_v14.h
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F


def conv_block(ci: int, co: int, k: int, stride: int = 1, groups: int = 1) -> nn.Sequential:
    return nn.Sequential(
        nn.Conv2d(ci, co, k, stride=stride, padding=k // 2, groups=groups, bias=False),
        nn.BatchNorm2d(co),
        nn.ReLU6(inplace=True),
    )


def build_architecture() -> nn.Sequential:
    """Exact 11-layer R2 Lite architecture (1,456 weights, 134 biases, 161,800 MACs)."""
    return nn.Sequential(
        conv_block(1, 6, 3, 2),
        conv_block(6, 6, 3, 2, groups=6),
        conv_block(6, 12, 1),
        conv_block(12, 12, 3, 1, groups=12),
        conv_block(12, 16, 1),
        conv_block(16, 16, 3, 1, groups=16),
        conv_block(16, 16, 1),
        conv_block(16, 16, 3, 1, groups=16),
        conv_block(16, 16, 1),
        conv_block(16, 16, 3, 1, groups=16),
        nn.Conv2d(16, 2, 1),
    )


def fold_and_quantize(net: nn.Sequential):
    """Fold BN and quantize each output channel with a power-of-two shift matching tiny.inc."""
    groups = []
    for index, module in enumerate(net.eval()):
        last = isinstance(module, nn.Conv2d)
        conv = module if last else torch.nn.utils.fusion.fuse_conv_bn_eval(module[0], module[1])
        w = conv.weight.detach().cpu().numpy().astype(np.float64)
        bias = conv.bias.detach().cpu().numpy().astype(np.float64)
        if index == 0:
            # Source pixels centered around 128 vs hidden activations scaled by 16
            w = w / 8.0
        shifts = np.clip(
            np.floor(np.log2(127.0 / np.maximum(np.abs(w).max((1, 2, 3)), 1e-8))),
            0, 18,
        ).astype(np.int32)
        scale = 2.0 ** shifts
        qw = np.rint(w * scale[:, None, None, None]).clip(-127, 127).astype(np.int8)
        qb = np.rint((16.0 * bias + (128.0 if last else 0.0)) * scale).astype(np.int64)
        if index == 0:
            qb -= 128 * qw.astype(np.int64).sum((1, 2, 3))
        qb += np.where(shifts > 0, (1 << shifts) // 2, 0)
        assert np.all(np.abs(qb) + np.abs(qw.astype(np.int64)).sum((1, 2, 3)) * 255 < (1 << 31) - 1)
        groups.append((qw, qb.astype(np.int32), shifts, conv.stride[0], conv.groups))
    return groups


def quant_forward(groups, x_u8: np.ndarray) -> torch.Tensor:
    """Bit-exact integer oracle matching tiny.inc infer40()."""
    z = torch.as_tensor(x_u8, dtype=torch.float64)
    for i, (qw, qb, s, stride, g) in enumerate(groups):
        if qw.shape[2] == 3:
            z = F.pad(z, (1, 1, 1, 1), value=128 if i == 0 else 0)
        z = F.conv2d(z, torch.tensor(qw, dtype=z.dtype), torch.tensor(qb, dtype=z.dtype), stride, 0, 1, g)
        z = (z / torch.tensor(2.0 ** s, dtype=z.dtype)[None, :, None, None]).floor().clamp(
            0, 255 if i == len(groups) - 1 else 96
        )
    return z.to(torch.uint8)


def export_weights_header(groups, score_cut: int, out_path: Path) -> dict:
    weights, bias, shift, layers = [], [], [], []
    mac, n = 0, 40
    for w, b, s, step, g in groups:
        co, ci, k, _ = w.shape
        layers.append('{%d,%d,%d,%d,%d,%d}' % (len(weights), len(bias), co, k, step, int(g > 1)))
        weights.extend(int(x) for x in w.ravel())
        bias.extend(int(x) for x in b)
        shift.extend(int(x) for x in s)
        n //= step
        mac += n * n * w.size

    def fmt(dt: str, name: str, vals) -> str:
        return f'static const {dt} {name}[] = {{' + ','.join(map(str, vals)) + '};\n'

    text = (
        f'#define NL {len(layers)}\n'
        f'#define SCORE {score_cut}\n'
        + fmt('Layer', 'layers', layers)
        + fmt('i8', 'weights', weights)
        + fmt('i32', 'bias', bias)
        + fmt('u8', 'shifts', shift)
    )
    out_path.write_text(text, encoding='ascii')
    big_bias = [(i, b) for i, b in enumerate(bias) if b < -32768 or b > 32767]
    return dict(
        layers=len(layers),
        weights=len(weights),
        biases=len(bias),
        mac=mac,
        cut=score_cut,
        big_bias=big_bias,
        sha256=hashlib.sha256(text.encode('ascii')).hexdigest(),
    )


def make_hard_lighting_val(v_u8: np.ndarray) -> dict[str, np.ndarray]:
    """Deterministic hard-lighting copies of the validation set (same ground-truth landmarks)."""
    f = v_u8.astype(np.float32)
    return dict(
        clean=v_u8,
        bright=np.clip(f * 1.45 + 35.0, 0, 255).astype(np.uint8),
        hc=np.clip((f - 100.0) * 1.8 + 130.0, 0, 255).astype(np.uint8),
        backlit=(np.clip(np.power(np.clip(f / 255.0, 0, 1), 0.55) * 1.25, 0, 1.0) * 255.0).astype(np.uint8),
        dark=np.clip(f * 0.55, 0, 255).astype(np.uint8),
    )


def point_scores(logits: torch.Tensor, y: np.ndarray):
    scores, idx = logits.flatten(2).max(2)
    x = (idx % 10) * 9.6 + 4.3
    yy = (idx // 10) * 9.6 + 4.3
    p = torch.stack([x, yy], 2).cpu().numpy()
    h = y[:, 3, 0]
    pos = h > 0
    bg = ~pos
    err = np.linalg.norm(p[:, 1, None] - y[:, 1:3], axis=2).min(1)
    good = (err <= h * 0.12) & (np.linalg.norm(p[:, 0] - y[:, 0], axis=1) <= h * 0.25) & pos
    q = torch.clamp((scores * 16 + 128).round(), 0, 255).to(torch.int).cpu().numpy()
    return pos, bg, good, np.minimum(q[:, 0], q[:, 1])


def eval_quant_multi(groups, val_sets: dict[str, np.ndarray], vy: np.ndarray) -> dict:
    per = {}
    all_pos, all_bg, all_good, all_score = [], [], [], []
    for name, arr in val_sets.items():
        out = quant_forward(groups, arr)
        stats = point_scores((out.float() - 128.0) / 16.0, vy)
        per[name] = stats
        for _ in range(2 if name == 'clean' else 1):
            all_pos.append(stats[0])
            all_bg.append(stats[1])
            all_good.append(stats[2])
            all_score.append(stats[3])
    pos, bg = np.concatenate(all_pos), np.concatenate(all_bg)
    good, score = np.concatenate(all_good), np.concatenate(all_score)
    best = None
    for k in range(72, 136, 2):
        pred = score >= k
        tp = int((pred & good).sum())
        fp = int((pred & pos & ~good).sum())
        neg = int((pred & bg).sum())
        obj = (tp - fp * 0.60) / pos.sum() - 0.85 * neg / bg.sum()
        cand = dict(q=k, objective=float(obj), hits=tp, wrong=fp, bg=neg)
        if best is None or (cand['objective'], cand['q']) > (best['objective'], best['q']):
            best = cand
    q = best['q']
    best['breakdown'] = {
        name: dict(
            hits=int(((s0 >= q) & g0).sum()),
            total_pos=int(p0.sum()),
            wrong=int(((s0 >= q) & p0 & ~g0).sum()),
            bg=int(((s0 >= q) & b0).sum()),
            total_bg=int(b0.sum()),
        )
        for name, (p0, b0, g0, s0) in per.items()
    }
    return best


def train_v14(dataset_path: Path, out_header: Path, init_ckpt: Path | None, epochs: int, seed: int) -> None:
    torch.manual_seed(seed)
    np.random.seed(seed)
    dev = 'cuda' if torch.cuda.is_available() else 'cpu'
    data = np.load(dataset_path)
    X40 = torch.tensor(data['train_x'][:, None], device=dev)
    T = torch.tensor(data['train_t'], dtype=torch.float32, device=dev)
    Y_gpu = torch.tensor(data['train_y'], dtype=torch.float32, device=dev)
    val_sets = make_hard_lighting_val(data['val_x'][:, None])
    vy = data['val_y']

    net = build_architecture().to(dev, memory_format=torch.channels_last)
    if init_ckpt is not None:
        net.load_state_dict(torch.load(init_ckpt, map_location=dev, weights_only=True))
    else:
        net[-1].bias.data.fill_(-2.0)

    grid = torch.linspace(-1, 1, 40, device=dev)
    gx, gy = grid.view(1, 1, 1, -1), grid.view(1, 1, -1, 1)
    bs = 160
    opt = torch.optim.AdamW(net.parameters(), lr=2.5e-3, weight_decay=1.5e-4)
    sch = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=4.5e-3, epochs=epochs, steps_per_epoch=math.ceil(len(X40) / bs), pct_start=0.12,
    )

    best_obj, pick, best_state = -1e9, None, None
    for epoch in range(epochs):
        net.train()
        for idx in torch.randperm(len(X40), device=dev).split(bs):
            b = len(idx)
            im = X40[idx].float() / 255.0
            target = T[idx]
            land = Y_gpu[idx]

            def r():
                return torch.rand(b, 1, 1, 1, device=dev)

            # 1) 50% horizontal flip so single-pass upright inference is left/right symmetric
            flip = r() < 0.5
            im = torch.where(flip, im.flip(3), im)
            target = torch.where(flip, target.flip(3), target)

            # 2) Anti-high-contrast / bright-clip / backlit / side-shadow photometric augmentation
            gamma = 0.38 + 1.72 * r()
            im = torch.where(r() < 0.70, im.clamp(1e-4, 1.0).pow(gamma), im)
            im = (im - 0.5) * (0.55 + 1.65 * r()) + 0.5 + (r() - 0.42) * 0.65
            im = torch.where(r() < 0.30, im * (1.25 + 0.55 * r()) + 0.12 * r(), im)
            im = im + 0.42 * (r() - 0.5) * gx + 0.30 * (r() - 0.5) * gy
            im = torch.where(r() < 0.25, F.avg_pool2d(im, 3, 1, 1, count_include_pad=False), im)

            eye_pick = torch.randint(1, 3, (b,), device=dev)
            ex = land[torch.arange(b, device=dev), eye_pick, 0] / 47.5 - 1.0
            ey = land[torch.arange(b, device=dev), eye_pick, 1] / 47.5 - 1.0
            ex = torch.where(flip.view(-1), -ex, ex)
            shade = (r() < 0.22) & ((gx - ex.view(b, 1, 1, 1)).abs() < 0.12 + 0.14 * r()) & (
                (gy - ey.view(b, 1, 1, 1)).abs() < 0.05 + 0.08 * r()
            )
            im = torch.where(shade, im * (0.20 + 0.50 * r()), im)
            im = (im + 0.035 * r() * torch.randn_like(im)).clamp(0.0, 1.0)
            inp = (im * 2.0 - 1.0).contiguous(memory_format=torch.channels_last)

            # 3) QAT activation rounding to /16 grid in final epochs
            if epoch >= epochs // 2:
                out = inp
                for mod in net[:-1]:
                    out = mod(out)
                    out = out + ((out * 16.0).round() / 16.0 - out).detach()
                pred = net[-1](out).sigmoid()
            else:
                pred = net(inp).sigmoid()

            loss = ((pred - target).square() * (1.0 + 24.0 * target)).mean() + \
                   0.14 * (pred - target).relu().square().flatten(2).topk(3, dim=2).values.mean()
            if epoch >= 16 and (epoch % 2 == 0):
                pred_f = net(inp.flip(3)).sigmoid().flip(3)
                loss = loss + 0.08 * (pred - pred_f.detach()).square().mean()

            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
            sch.step()

        net.eval()
        with torch.no_grad():
            if epoch >= 8:
                groups = fold_and_quantize(net)
                res = eval_quant_multi(groups, val_sets, vy)
                if res['objective'] > best_obj:
                    best_obj, pick = res['objective'], res
                    best_state = {k: v.cpu().clone() for k, v in net.state_dict().items()}

    net.load_state_dict(best_state)
    info = export_weights_header(fold_and_quantize(net), pick['q'], out_header)
    print(json.dumps(dict(pick=pick, export=info), indent=2))


def main() -> None:
    ap = argparse.ArgumentParser(description='R2 Lite V1.4/V1.5 training and INT8 quantization tool.')
    ap.add_argument('--inspect', action='store_true', help='Print architecture weight/MAC stats and test quantization export')
    ap.add_argument('--export-ckpt', type=Path, default=None, help='Export weights_v14.h from a saved PyTorch state_dict')
    ap.add_argument('--score', type=int, default=92, help='SCORE threshold written to header for --export-ckpt')
    ap.add_argument('--dataset', type=Path, default=None, help='Prepared .npz dataset for full training')
    ap.add_argument('--init-ckpt', type=Path, default=None, help='Optional warm-start PyTorch checkpoint')
    ap.add_argument('--epochs', type=int, default=64)
    ap.add_argument('--seed', type=int, default=20261222)
    ap.add_argument('--out', type=Path, default=Path('weights_v14.h'))
    args = ap.parse_args()

    if args.inspect:
        net = build_architecture().eval()
        groups = fold_and_quantize(net)
        mac, n, n_w, n_b = 0, 40, 0, 0
        for w, b, _, step, _ in groups:
            n //= step
            mac += n * n * w.size
            n_w += w.size
            n_b += b.size
        dummy = np.full((1, 1, 40, 40), 128, dtype=np.uint8)
        out = quant_forward(groups, dummy)
        print(json.dumps(dict(layers=len(groups), weights=n_w, biases=n_b, mac=mac, output_shape=list(out.shape)), indent=2))
        return

    if args.export_ckpt is not None:
        net = build_architecture()
        net.load_state_dict(torch.load(args.export_ckpt, map_location='cpu', weights_only=True))
        info = export_weights_header(fold_and_quantize(net), args.score, args.out)
        print(json.dumps(info, indent=2))
        return

    if args.dataset is not None:
        train_v14(args.dataset, args.out, args.init_ckpt, args.epochs, args.seed)
        return

    ap.print_help()


if __name__ == '__main__':
    main()
