#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""驾鹤集 · 生成前端增强数据 data/jh.extra.js

把本地真源按索引位对齐，产出前端可直接加载的补充包：
  1. jiaheji.db          → 死因原文/归类、地区、职业（occupation.wiki分类）、name_en
  2. wikidata_extra.json → 英文名（补全 db 缺失）、死因/职业/国籍（Wikidata 中文标签）
  3. 已有 jh.idx.js      → 索引位对齐依据（姓名 + 逝世年）

输出：~/Obsidian/Bookshelf/驾鹤集/data/jh.extra.js
      window.JHEXTRA=[ {en,cause,ccat,region,occ,wdcause,wdocc,wdcountry}, ... ]
      与 idx 同序，缺失字段为空串/空数组。前端 file:// 零联网。

用法：
    python3 scripts/build_extra.py              # 全量
    python3 scripts/build_extra.py --out PATH   # 指定输出
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "jiaheji.db"
WD = ROOT / "data" / "wikidata_extra.json"
SHELF = Path.home() / "Obsidian" / "Bookshelf" / "驾鹤集"
IDX = SHELF / "data" / "jh.idx.js"
DEFAULT_OUT = SHELF / "data" / "jh.extra.js"


def occ_list(raw: str) -> list[str]:
    """occupation 列是 JSON：{"wiki分类":[...]} → 取前 6 个。"""
    if not raw or raw == "[]":
        return []
    try:
        d = json.loads(raw)
        xs = d.get("wiki分类", []) if isinstance(d, dict) else (d if isinstance(d, list) else [])
        return [str(x) for x in xs[:6]]
    except (ValueError, TypeError):
        return []


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    s = IDX.read_text(encoding="utf-8")
    idx = json.loads(s[s.index("=") + 1:].rstrip().rstrip(";"))
    names, dys, n = idx["name"], idx["dy"], idx["n"]

    # db: (name_zh, 逝世年) → 结构化字段；同年同名取信息最全的一条
    c = sqlite3.connect(str(DB))
    dbmap: dict[tuple, dict] = {}
    for name, dy, cause, ccat, region, occ, en in c.execute(
        """SELECT name_zh, CAST(strftime('%Y',died_date) AS INTEGER),
                  cause_raw, cause_cat, region, occupation, name_en
           FROM person WHERE excluded=0"""
    ):
        rec = {
            "cause": (cause or "").strip() if (cause or "") not in ("未详", "未知") else "",
            "ccat": (ccat or "").strip() if (ccat or "") != "未知" else "",
            "region": (region or "").strip(),
            "occ": occ_list(occ),
            "en": (en or "").strip(),
        }
        key = (name, dy)
        old = dbmap.get(key)
        if old is None or len(json.dumps(rec, ensure_ascii=False)) > len(json.dumps(old, ensure_ascii=False)):
            dbmap[key] = rec
    c.close()

    # wikidata 补全（按姓名，未消歧；有 db 值时 db 优先）
    wd_en, wd_struct = {}, {}
    if WD.exists():
        w = json.loads(WD.read_text(encoding="utf-8"))
        wd_en = w.get("en", {})
        wd_struct = w.get("struct", {})

    out = []
    hit_db = hit_wd = 0
    for i in range(n):
        name, dy = names[i], dys[i]
        db = dbmap.get((name, dy), {})
        st = wd_struct.get(name, {})
        w_en = wd_en.get(name, "")
        rec = {
            "en": db.get("en") or w_en or "",
            "cause": db.get("cause", ""),
            "ccat": db.get("ccat", ""),
            "region": db.get("region", ""),
            "occ": db.get("occ", []),
            "wdcause": st.get("cause", [])[:3],
            "wdocc": st.get("occ", [])[:4],
            "wdcountry": st.get("country", [])[:2],
        }
        if db:
            hit_db += 1
        if w_en or st:
            hit_wd += 1
        out.append(rec)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        f.write("window.JHEXTRA=")
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";")
    print("[done] %s  n=%d  db命中=%d(%.1f%%)  wd命中=%d(%.1f%%)  %.2f MB"
          % (args.out, n, hit_db, hit_db / n * 100, hit_wd, hit_wd / n * 100,
             args.out.stat().st_size / 1e6))


if __name__ == "__main__":
    main()
