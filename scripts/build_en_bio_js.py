#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成前端英文正文数据 data/jh.enbio.js

把 en_bio.json（英文维基导语）按 jh.idx.js 的索引位对齐，
产出 window.JHENBIO=[...]，与 idx 同序，缺失为 ''。
前端 file:// 零联网消费。

输出：~/Obsidian/Bookshelf/驾鹤集/data/jh.enbio.js
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIO = ROOT / "data" / "en_bio.json"
SHELF = Path.home() / "Obsidian" / "Bookshelf" / "驾鹤集"
IDX = SHELF / "data" / "jh.idx.js"
DEFAULT_OUT = SHELF / "data" / "jh.enbio.js"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    s = IDX.read_text(encoding="utf-8")
    idx = json.loads(s[s.index("=") + 1:].rstrip().rstrip(";"))
    names, n = idx["name"], idx["n"]

    bios = {}
    if BIO.exists():
        d = json.loads(BIO.read_text(encoding="utf-8"))
        bios = d.get("bio", {})

    out = [bios.get(nm, {}).get("bio", "") for nm in names]
    hit = sum(1 for x in out if x)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        f.write("window.JHENBIO=")
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";")
    print("[done] %s  n=%d  命中=%d(%.1f%%)  %.2f MB" %
          (args.out, n, hit, hit / n * 100, args.out.stat().st_size / 1e6))


if __name__ == "__main__":
    main()
