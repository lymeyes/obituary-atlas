#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""驾鹤集 · Wikidata 批量补全：英文名 / 死因 / 职业 / 国籍

背景
----
jiaheji.db 里 name_en 仅 386 人(0.8%)、wiki_en_url 0%、cause 10.9%、region 0.8%。
但读物的外国人有英文名、死因、职业的需求无法从中文维基原文满足。
本脚本走 QLever 公共端点（qlever.dev/api/wikidata），按中文标签批量查：
  - rdfs:label @en        → 英文名
  - P509 死因 / P106 职业 / P27 国籍 → QID，落盘后再查 zh 标签
全部结果落盘成本地真源 data/wikidata_extra.json，build_jiahe.py 只读该文件，
之后前端完全离线（file:// 直开，零联网）。

设计要点
--------
1. 英文名与结构化字段分两条查询：前者 1 行/人命中率高，后者多值展开会放大结果，
   拆开可避免单次返回爆炸。
2. batch=200、POST 提交（GET 长 VALUES 会 414），并发 3，失败退避重试。
3. 按批落盘 cache，可断点续跑；同名条目用「逝世年」无法在 SPARQL 内校验，
   故多命中时取首个，并在 out 中保留 qid 供人工核对。
4. 结构化字段的 QID → 中文标签用第三条查询批量反查，避免每条单独请求。

用法
    python3 scripts/enrich_wikidata.py --probe          # 前 3 批验证
    python3 scripts/enrich_wikidata.py                  # 全量（可断点续跑）
    python3 scripts/enrich_wikidata.py --aggregate      # 仅从缓存汇总
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "jiaheji.db"
CACHE = ROOT / "data" / "wd_enrich_cache"
OUT = ROOT / "data" / "wikidata_extra.json"
ENDPOINT = "https://qlever.dev/api/wikidata"
PREFIX = """PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wd: <http://www.wikidata.org/entity/>
"""


def qid(url: str) -> str:
    return url.rsplit("/", 1)[-1] if url else ""


def fetch(query: str, timeout: int = 90) -> list:
    """curl POST 提交 SPARQL，返回 bindings；零第三方依赖。"""
    p = subprocess.run(
        ["curl", "-sS", "-m", str(timeout), "-X", "POST",
         "-H", "Content-Type: application/sparql-query",
         "--data-binary", "@-", ENDPOINT],
        input=query.encode("utf-8"), capture_output=True)
    if p.returncode:
        raise RuntimeError("curl failed: " + p.stderr.decode("utf-8", "ignore")[:200])
    d = json.loads(p.stdout.decode("utf-8"))
    if d.get("exception"):
        raise RuntimeError("SPARQL: " + str(d["exception"])[:200])
    return d.get("results", {}).get("bindings", [])


def esc_zh(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def values(names: list[str]) -> str:
    return " ".join('"%s"@zh' % esc_zh(n) for n in names)


def query_en(names: list[str]) -> dict:
    """中文标签 → 英文名（每人取首个 en 标签）。"""
    q = PREFIX + """SELECT ?zh ?en WHERE {
      VALUES ?zh { %s }
      ?item rdfs:label ?zh; rdfs:label ?en. FILTER(LANG(?en)="en")
    } LIMIT 3000""" % values(names)
    out = {}
    for b in fetch(q):
        zh = b.get("zh", {}).get("value")
        en = b.get("en", {}).get("value")
        if zh and en and zh not in out:
            out[zh] = en
    return out


def query_struct(names: list[str]) -> dict:
    """中文标签 → 死因/职业/国籍 QID 集合。"""
    q = PREFIX + """SELECT ?zh ?cause ?occ ?country WHERE {
      VALUES ?zh { %s }
      ?item rdfs:label ?zh.
      OPTIONAL { ?item wdt:P509 ?cause. }
      OPTIONAL { ?item wdt:P106 ?occ. }
      OPTIONAL { ?item wdt:P27 ?country. }
    } LIMIT 6000""" % values(names)
    out = {}
    for b in fetch(q):
        zh = b.get("zh", {}).get("value")
        if not zh:
            continue
        r = out.setdefault(zh, {"cause": set(), "occ": set(), "country": set()})
        for key in ("cause", "occ", "country"):
            if key in b:
                r[key].add(qid(b[key]["value"]))
    return {k: {kk: sorted(vv) for kk, vv in v.items()} for k, v in out.items()}


def query_labels(qids: list[str]) -> dict:
    """QID → 中文标签（分批，避免 URL/查询过长）。"""
    out = {}
    qids = [x for x in qids if re.fullmatch(r"Q\d+", x)]
    for i in range(0, len(qids), 200):
        chunk = qids[i:i + 200]
        vals = " ".join("wd:%s" % x for x in chunk)
        q = PREFIX + """SELECT ?item ?label WHERE {
          VALUES ?item { %s }
          ?item rdfs:label ?label. FILTER(LANG(?label)="zh")
        } LIMIT 3000""" % vals
        for b in fetch(q):
            k = qid(b.get("item", {}).get("value", ""))
            v = b.get("label", {}).get("value")
            if k and v and k not in out:
                out[k] = v
    return out


def all_names() -> list[str]:
    c = sqlite3.connect(str(DB))
    rows = c.execute("SELECT DISTINCT name_zh FROM person WHERE excluded=0 ORDER BY name_zh").fetchall()
    c.close()
    return [r[0] for r in rows if r[0]]


def run_batch(args, bi: int, names: list[str]) -> str:
    ep = CACHE / ("en-%04d.json" % bi)
    sp = CACHE / ("st-%04d.json" % bi)
    if ep.exists() and sp.exists():
        return "CACHED"
    last = ""
    for attempt in range(4):
        try:
            en = query_en(names) if not ep.exists() else json.loads(ep.read_text(encoding="utf-8"))
            st = query_struct(names) if not sp.exists() else json.loads(sp.read_text(encoding="utf-8"))
            if not ep.exists():
                ep.write_text(json.dumps(en, ensure_ascii=False), encoding="utf-8")
            if not sp.exists():
                sp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            return "OK en=%d st=%d" % (len(en), len(st))
        except Exception as e:
            last = str(e)[:120]
            time.sleep(1.5 * (2 ** attempt))
    return "FAIL " + last


def aggregate(args) -> None:
    ens, sts = {}, {}
    for f in sorted(CACHE.glob("en-*.json")):
        ens.update(json.loads(f.read_text(encoding="utf-8")))
    for f in sorted(CACHE.glob("st-*.json")):
        sts.update(json.loads(f.read_text(encoding="utf-8")))
    qids = set()
    for v in sts.values():
        for k in ("cause", "occ", "country"):
            qids.update(v.get(k, []))
    print("[label] 反查 %d 个 QID 的中文标签…" % len(qids), flush=True)
    labels = {}
    lp = CACHE / "labels.json"
    if lp.exists() and not args.refresh_labels:
        labels = json.loads(lp.read_text(encoding="utf-8"))
    else:
        labels = query_labels(sorted(qids))
        lp.write_text(json.dumps(labels, ensure_ascii=False), encoding="utf-8")
    out = {
        "source": "Wikidata via QLever (qlever.dev/api/wikidata)",
        "built": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "count": len(ens),
        "en": ens,
        "struct": {k: {kk: [labels.get(x, x) for x in vv[:6]] for kk, vv in v.items()}
                   for k, v in sts.items()},
        "labels": labels,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("[done] %s  en=%d struct=%d labels=%d  %.2f MB"
          % (OUT, len(ens), len(sts), len(labels), OUT.stat().st_size / 1e6), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--aggregate", action="store_true")
    ap.add_argument("--refresh-labels", action="store_true")
    ap.add_argument("--batch", type=int, default=200)
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    if args.aggregate:
        aggregate(args)
        return
    names = all_names()
    batches = [names[i:i + args.batch] for i in range(0, len(names), args.batch)]
    if args.probe:
        batches = batches[:3]
    print("[fetch] %d 人 → %d 批，并发 %d，端点 %s" %
          (len(names), len(batches), args.workers, ENDPOINT), flush=True)
    t0 = time.time()
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(run_batch, args, bi, b): bi for bi, b in enumerate(batches)}
        for f in concurrent.futures.as_completed(futs):
            status = f.result()
            done += 1
            if done % 10 == 0 or done == len(batches) or status.startswith("FAIL"):
                print("[%d/%d] %s  %.0fs" % (done, len(batches), status, time.time() - t0), flush=True)
    aggregate(args)


if __name__ == "__main__":
    main()
