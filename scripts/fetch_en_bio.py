#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量抓取英文维基正文（导语），为驾鹤集外国人补中英对照。

背景
----
中文维基许多外国人物条目只有 200 字导语（如勒内·卡森），英文维基 7769 字。
VPN 后 en.wikipedia API 可达。本脚本按批量 titles 抓取 exintro 正文，
只取中文正文短（<阈值）且有拉丁英文名者，落盘 data/en_bio.json 作本地真源，
前端 file:// 离线消费。

用法：
    python3 scripts/fetch_en_bio.py --probe          # 前 3 批验证
    python3 scripts/fetch_en_bio.py --workers 3      # 全量（断点续跑）
    python3 scripts/fetch_en_bio.py --threshold 300  # 自定义中文正文阈值
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "jiaheji.db"
WD = ROOT / "data" / "wikidata_extra.json"
CACHE = ROOT / "data" / "en_bio_cache"
OUT = ROOT / "data" / "en_bio.json"
API = "https://en.wikipedia.org/w/api.php"
BATCH = 20


def need_names(threshold: int) -> list[tuple[str, str]]:
    """(中文名, 英文名)：中文正文 < threshold 且英文名含拉丁字母。"""
    w = json.loads(WD.read_text(encoding="utf-8"))
    en = w["en"]
    c = sqlite3.connect(str(DB))
    cc: dict[str, int] = {}
    for n, ch in c.execute(
        "SELECT p.name_zh, r.char_count FROM person p JOIN raw r ON r.person_id=p.id "
        "WHERE p.excluded=0"
    ):
        cc[n] = max(cc.get(n, 0), ch or 0)
    c.close()
    out = []
    for n, e in en.items():
        if re.search(r"[A-Za-z]", e) and cc.get(n, 0) < threshold:
            out.append((n, e))
    # 短者优先，保证中断时先补最需要的
    out.sort(key=lambda x: cc.get(x[0], 0))
    return out


def fetch_batch(items: list[tuple[str, str]]) -> dict:
    """批量查英文维基导语正文；返回 {中文名: {title,en,bio}}。"""
    titles = "|".join(e for _, e in items)
    data = urllib.parse.urlencode({
        "action": "query", "format": "json", "prop": "extracts",
        "explaintext": 1, "exintro": 1, "exlimit": str(BATCH),
        "titles": titles,
    }).encode("utf-8")
    p = subprocess.run(
        ["curl", "-sS", "-m", "60", "-A", "JiahejiBioCollector/1.0 (offline reader research)",
         "-X", "POST", "-H", "Content-Type: application/x-www-form-urlencoded",
         "--data-binary", "@-", API],
        input=data, capture_output=True)
    if p.returncode:
        raise RuntimeError("curl: " + p.stderr.decode("utf-8", "ignore")[:120])
    raw = p.stdout.decode("utf-8", "ignore").strip()
    if raw.lower().startswith("you are making too many requests") or "429" in raw[:80]:
        raise RuntimeError("RATE_LIMIT")
    if not raw.startswith("{"):
        raise RuntimeError("EMPTY_RESPONSE: " + raw[:60])
    d = json.loads(raw)
    # en_title -> extract
    by_en = {}
    for v in d.get("query", {}).get("pages", {}).values():
        t = v.get("title", "")
        ext = v.get("extract", "")
        if t and ext:
            by_en[t] = ext
    out = {}
    for zh, e in items:
        if e in by_en:
            out[zh] = {"title": e, "en": e, "bio": by_en[e]}
    return out


def run_batch(bi: int, items: list[tuple[str, str]]) -> str:
    fp = CACHE / ("b-%04d.json" % bi)
    if fp.exists():
        return "CACHED"
    last = ""
    for attempt in range(6):
        try:
            got = fetch_batch(items)
            fp.write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
            time.sleep(1.2)  # 限速：每批间隔，避免 429
            return "OK %d/%d" % (len(got), len(items))
        except Exception as e:
            last = str(e)[:100]
            # 429 需长退避；普通错误短退避
            wait = (20 * (attempt + 1)) if "RATE_LIMIT" in last else (2 * (2 ** attempt))
            time.sleep(wait)
    return "FAIL " + last


def aggregate() -> None:
    merged = {}
    for f in sorted(CACHE.glob("b-*.json")):
        merged.update(json.loads(f.read_text(encoding="utf-8")))
    out = {
        "source": "en.wikipedia.org API (exintro)",
        "built": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "count": len(merged),
        "bio": merged,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("[done] %s  %d 人  %.2f MB" %
          (OUT, len(merged), OUT.stat().st_size / 1e6), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--threshold", type=int, default=300)
    ap.add_argument("--batch", type=int, default=BATCH)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--aggregate", action="store_true")
    args = ap.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    if args.aggregate:
        aggregate()
        return

    pairs = need_names(args.threshold)
    batches = [pairs[i:i + args.batch] for i in range(0, len(pairs), args.batch)]
    if args.probe:
        batches = batches[:3]
    print("[fetch] %d 人 → %d 批，并发 %d，阈值 <%d 字" %
          (len(pairs), len(batches), args.workers, args.threshold), flush=True)
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(run_batch, bi, b): bi for bi, b in enumerate(batches)}
        done = 0
        for f in concurrent.futures.as_completed(futs):
            status = f.result()
            done += 1
            if done % 20 == 0 or done == len(batches) or status.startswith("FAIL"):
                print("[%d/%d] %s  %.0fs" % (done, len(batches), status, time.time() - t0), flush=True)
    aggregate()


if __name__ == "__main__":
    main()
