#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补全 Wikidata 无 en 标签人物的拉丁字母名。

背景：QLever 上 Q232873(勒内·卡森) 无 rdfs:label@en，只有 mul/fr="René Cassin"。
法语/德语/意语人物中此现象普遍。本脚本对英文名缺失者按 mul>fr>de>es>it>pt>nl
优先级补拉丁名，只填空、不覆盖已有 en，结果合并回 wikidata_extra.json。

断点续跑：按批落盘 cache/fb-XXXX.json，已落盘批次跳过。
用法：
    python3 scripts/enrich_en_fallback.py              # 全量缺失批次
    python3 scripts/enrich_en_fallback.py --merge      # 仅合并缓存到 OUT
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from enrich_wikidata import fetch, values, PREFIX, CACHE, OUT, all_names  # noqa: E402

PRIO = ["mul", "fr", "de", "es", "it", "pt", "nl"]
LANGS = ",".join('"%s"' % x for x in PRIO)


def query_fallback(names: list[str]) -> dict:
    q = PREFIX + """SELECT ?zh ?lang ?alt WHERE {
      VALUES ?zh { %s }
      ?item rdfs:label ?zh; rdfs:label ?alt.
      FILTER(LANG(?alt) IN (%s))
      BIND(LANG(?alt) AS ?lang)
    } LIMIT 8000""" % (values(names), LANGS)
    out: dict[str, tuple[int, str]] = {}
    for b in fetch(q):
        zh = b.get("zh", {}).get("value")
        lang = b.get("lang", {}).get("value")
        alt = b.get("alt", {}).get("value")
        if not (zh and lang and alt):
            continue
        rank = PRIO.index(lang) if lang in PRIO else 99
        cur = out.get(zh)
        if cur is None or rank < cur[0]:
            out[zh] = (rank, alt)
    return {k: v[1] for k, v in out.items()}


def run_batch(bi: int, names: list[str]) -> str:
    fp = CACHE / ("fb-%04d.json" % bi)
    if fp.exists():
        return "CACHED"
    last = ""
    for attempt in range(4):
        try:
            got = query_fallback(names)
            fp.write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
            return "OK %d" % len(got)
        except Exception as e:
            last = str(e)[:100]
            time.sleep(1.5 * (2 ** attempt))
    return "FAIL " + last


def merge() -> None:
    d = json.loads(OUT.read_text(encoding="utf-8"))
    en = d["en"]
    before = len(en)
    added = 0
    for f in sorted(CACHE.glob("fb-*.json")):
        for zh, alt in json.loads(f.read_text(encoding="utf-8")).items():
            if not en.get(zh) and alt and zh not in en:
                en[zh] = alt
                added += 1
    d["count"] = len(en)
    d["en_fallback_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    OUT.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("[merge] en %d -> %d (+%d)  %s" % (before, len(en), added, OUT))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--merge", action="store_true")
    ap.add_argument("--batch", type=int, default=200)
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    if args.merge:
        merge()
        return

    en = json.loads(OUT.read_text(encoding="utf-8"))["en"]
    missing = [n for n in all_names() if not en.get(n)]
    batches = [missing[i:i + args.batch] for i in range(0, len(missing), args.batch)]
    print("[fetch] 缺失英文名 %d 人 → %d 批，并发 %d" %
          (len(missing), len(batches), args.workers), flush=True)
    t0 = time.time()
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(run_batch, bi, b): bi for bi, b in enumerate(batches)}
        for f in concurrent.futures.as_completed(futs):
            status = f.result()
            done += 1
            if done % 10 == 0 or done == len(batches) or status.startswith("FAIL"):
                print("[%d/%d] %s  %.0fs" % (done, len(batches), status, time.time() - t0), flush=True)
    merge()


if __name__ == "__main__":
    main()
