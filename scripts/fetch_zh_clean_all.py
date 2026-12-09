#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全量重抓中文维基干净全文（断点续跑）。

从 jh.idx.js 的 50082 个名字逐条抓 explaintext 全文（服务端已清理模板/脚注）。
输出 data/zh_clean_all.jsonl，每行 {n:人名, t:全文, s:状态, len:字数}。
已在缓存中的名字自动跳过；--retry-fail 可重抓失败项。

维基 API 限制：explaintext 全文每次请求只返回 1 条（exlimit>1 仅对 exintro 生效），
故必须逐条抓。用并发 + 429/5xx 退避压缩总耗时。

用法：
  python3 scripts/fetch_zh_clean_all.py --limit 30 --workers 4 --delay 0.8   # 探测
  python3 scripts/fetch_zh_clean_all.py --workers 4 --delay 0.8              # 全量
  python3 scripts/fetch_zh_clean_all.py --retry-fail                         # 补失败
"""
from __future__ import annotations

import argparse, json, random, time, threading, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IDX = Path.home() / "Obsidian" / "Bookshelf" / "驾鹤集" / "data" / "jh.idx.js"
OUT = ROOT / "data" / "zh_clean_all.jsonl"
API = "https://zh.wikipedia.org/w/api.php"
UA = "JHReader/1.0 (obituary-atlas fulltext rebuild; offline bookshelf)"
LOCK = threading.Lock()


def load_names():
    s = IDX.read_text(encoding="utf-8")
    obj = json.loads(s[s.index("=") + 1:].rstrip().rstrip(";"))
    return obj["name"]


def load_done():
    done = {}
    if OUT.exists():
        with OUT.open(encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    done[d["n"]] = d
                except Exception:
                    pass
    return done


def fetch_one(name, delay, max_retry=6):
    params = urllib.parse.urlencode({
        "action": "query", "prop": "extracts", "explaintext": 1,
        "format": "json", "titles": name, "redirects": 1,
    })
    url = API + "?" + params
    for attempt in range(max_retry):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
            pages = data.get("query", {}).get("pages", {})
            text = ""
            for p in pages.values():
                text = p.get("extract", "") or ""
                break
            time.sleep(delay)
            return name, text, "ok"
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                # 尊重 Retry-After；无则指数退避 + 随机抖动，避免并发惊群
                retry_after = e.headers.get("Retry-After")
                try:
                    wait = float(retry_after) if retry_after else min(120, (2 ** attempt) * 5)
                except (ValueError, TypeError):
                    wait = min(120, (2 ** attempt) * 5)
                wait = min(120, wait) + random.uniform(0, 2)
                time.sleep(wait)
                continue
            time.sleep(delay)
            return name, "", f"err{e.code}"
        except Exception as e:
            if attempt == max_retry - 1:
                return name, "", "fail:" + type(e).__name__
            time.sleep((2 ** attempt) * 3)
    return name, "", "fail:retry-exhausted"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--delay", type=float, default=1.5)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--retry-fail", action="store_true")
    args = ap.parse_args()

    names = load_names()
    done = load_done()
    todo = [n for n in names
            if n not in done or (args.retry_fail and done[n].get("s") != "ok" and not done[n].get("t"))]
    if args.limit:
        todo = todo[:args.limit]
    print(f"[fetch] total={len(names)} cached={len(done)} todo={len(todo)} "
          f"workers={args.workers} delay={args.delay}", flush=True)

    t0 = time.time()
    ok = empty = err = 0
    with OUT.open("a", encoding="utf-8") as f, \
         ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one, n, args.delay): n for n in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            n, text, status = fut.result()
            if status == "ok" and text:
                ok += 1
            elif status == "ok":
                empty += 1
            else:
                err += 1
            with LOCK:
                f.write(json.dumps({"n": n, "t": text, "s": status, "len": len(text)},
                                   ensure_ascii=False) + "\n")
            if i % 100 == 0:
                f.flush()
                el = time.time() - t0
                rate = i / el if el else 0
                eta = (len(todo) - i) / rate if rate else 0
                print(f"[{i}/{len(todo)}] ok={ok} empty={empty} err={err} "
                      f"{el:.0f}s  {rate:.1f}/s  ETA {eta/60:.0f}min", flush=True)
    print(f"[done] ok={ok} empty={empty} err={err} total={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
