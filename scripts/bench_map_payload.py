"""veil-map 后端性能基线：地图载荷的归一化与序列化开销。

M6 的性能基线一直没落地。前端帧率必须在真浏览器里量，但**服务端每次写盘/
广播都要付的那部分**（把场景归一化 + 序列化成 JSON 推给房间）可以在这里量准：

    python scripts/bench_map_payload.py
    python scripts/bench_map_payload.py --tokens 60 --lights 40 --repeat 50

输出三列：一次 ``_normalize_map`` 耗时、序列化后字节数、以及 5 人房间里一次
广播需要的总序列化时间（每人一份，迷雾开启时按观察者裁剪后会天然乘上人数）。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "data" / "plugins" / "veil-map" / "entry.py"


def _load_plugin():
    if str(ROOT / "backend") not in sys.path:
        sys.path.insert(0, str(ROOT / "backend"))
    spec = importlib.util.spec_from_file_location("veil_map_entry_bench", ENTRY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_state(tokens: int, lights: int) -> dict:
    """一份「40 光源 + 多棋子」的房间状态（结构与落盘的分片一致）。"""
    token_rows = []
    for index in range(tokens):
        row = {
            "id": f"token-{index:03d}",
            "name": f"棋子 {index}",
            "cell_x": (index * 3) % 40,
            "cell_y": (index * 2) % 30,
            "w": 1 + index % 2,
            "h": 1,
            "kind": "npc" if index % 3 else "pc",
            "color": ["#c8a35a", "#7aa6c2", "#a2c27a", "#c27a9a"][index % 4],
            "vision_cells": 6 if index % 5 == 0 else 0,
        }
        if index % 4 == 0:
            row["light"] = {
                "bright_cells": 4,
                "dim_cells": 8,
                "color": "#ffaa00",
                "intensity": 1.0,
                "enabled": True,
            }
        token_rows.append(row)
    light_rows = [
        {
            "id": f"light-{index:02d}",
            "x": 150.0 + (index % 10) * 300.0,
            "y": 150.0 + (index // 10) * 300.0,
            "bright_cells": 4,
            "dim_cells": 9,
            "color": ["#ffaa00", "#88ccff", "#ff8866"][index % 3],
            "intensity": 0.8,
            "enabled": True,
            "angle": 360,
            "rotation": 0,
            "shadows": True,
        }
        for index in range(lights)
    ]
    return {
        "scene_id": "bench",
        "title": "性能基线",
        "grid_size": 100,
        "grid_offset": {"x": 0, "y": 0},
        "bounds_cells": 40,
        "background": "/assets/scenarios/bench/assets/scene.png",
        "tokens": token_rows,
        "lights": light_rows,
        "walls": [],
        "fog": {"enabled": True},
        "revision": 7,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokens", type=int, default=24, help="棋子数量（默认 24）")
    parser.add_argument("--lights", type=int, default=40, help="场景光源数量（默认 40）")
    parser.add_argument("--repeat", type=int, default=30, help="计时重复次数（默认 30）")
    parser.add_argument("--members", type=int, default=5, help="房间成员数，用于估算广播成本")
    args = parser.parse_args(argv)

    module = _load_plugin()
    state = build_state(args.tokens, args.lights)

    normalize_ms: list[float] = []
    payload_bytes = 0
    for _ in range(max(1, args.repeat)):
        started = time.perf_counter()
        normalized = module._normalize_map(dict(state))
        normalize_ms.append((time.perf_counter() - started) * 1000.0)
        payload_bytes = len(json.dumps(normalized, ensure_ascii=False).encode("utf-8"))

    dump_ms: list[float] = []
    payload = module._normalize_map(dict(state))
    for _ in range(max(1, args.repeat)):
        started = time.perf_counter()
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        dump_ms.append((time.perf_counter() - started) * 1000.0)

    print(f"棋子 {args.tokens} / 光源 {args.lights} / 重复 {args.repeat}")
    print(f"  normalize  中位 {statistics.median(normalize_ms):7.2f} ms   "
          f"p95 {sorted(normalize_ms)[int(len(normalize_ms) * 0.95) - 1]:7.2f} ms")
    print(f"  json.dumps 中位 {statistics.median(dump_ms):7.2f} ms")
    print(f"  单份载荷 {payload_bytes / 1024.0:.1f} KB")
    broadcast = statistics.median(dump_ms) * args.members
    print(f"  {args.members} 人房间一次广播（每人一份） ≈ {broadcast:.2f} ms 序列化")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
