#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 DB raw.zh_text 全量重建驾鹤集前端正文分片（jh.sNNN.js）的 bio 字段。

背景：前端分片 bio 来自 Obsidian 笔记的「## 生平」段，而笔记停留在 2026-10-29
的 600 字摘要版，从未用 2026-12-08 merge 进 DB 的维基全文重建，导致毛泽东等
大量人物正文只有 600 字且末尾截断。本脚本绕过笔记，直接按索引人名从 DB 取
raw.zh_text 全文回填，保持分片其他字段与顺序完全不变。

排版：保留原文段落结构；独立短行标题（生平/土地革命时期…）补 `## ` 前缀，
前端 app.js 已支持 `^#{2,4}` 渲染为 <h4>；砍掉参考资料/外部链接等收尾段。

用法：
  python3 scripts/rebuild_bio_fulltext.py --dry        # 只统计不写
  python3 scripts/rebuild_bio_fulltext.py              # 备份后重建
  python3 scripts/rebuild_bio_fulltext.py --restore    # 从最近备份还原
"""
from __future__ import annotations

import argparse, json, os, re, shutil, sqlite3, sys, time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "jiaheji.db"
SHELF = Path.home() / "Obsidian" / "Bookshelf" / "驾鹤集"
DATA = SHELF / "data"
IDX = DATA / "jh.idx.js"

STOP_RE = re.compile(
    r"^(参考资料|參考資料|外部連結|外部链接|参考文献|參考文獻|註釋|注释|"
    r"延伸阅读|延伸閱讀|参见|參見|参考|參考)\s*$", re.M)
# 独立成行的短标题：≤16 字、不以句读结尾、不含明显正文句式
HEAD_CLEAN = re.compile(r"^[　\s]*([^#\n]{2,16})[　\s]*$")
SENT_END = re.compile(r"[。！？；：，、,.!?;:]$")


def to_md_bio(text: str) -> tuple[str, int]:
    """维基纯文本 → 带段落/小标题的 Markdown；返回 (bio, 标题数)。"""
    if not text:
        return "", 0
    text = text.replace("\r", "")
    text = STOP_RE.split(text)[0].strip()
    text = re.sub(r"\n{3,}", "\n\n", text)

    out, nhead = [], 0
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            out.append("")
            continue
        # 原文已有 ## 标题
        if re.match(r"^#{2,4}\s", s):
            out.append(s); nhead += 1; continue
        # 独立短行标题 → 补 ## （排除以句读结尾的正文行）
        if len(s) <= 16 and not SENT_END.search(s) and HEAD_CLEAN.match(s):
            out.append("## " + s); nhead += 1
        else:
            out.append(s)
    bio = "\n".join(out).strip()
    bio = re.sub(r"\n{3,}", "\n\n", bio)
    return bio, nhead


def load_index():
    s = IDX.read_text(encoding="utf-8")
    obj = json.loads(s[s.index("=") + 1:].rstrip().rstrip(";"))
    return obj["name"], obj["n"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    shards = sorted(DATA.glob("jh.s*.js"))

    if args.restore:
        baks = sorted(ROOT.glob("data/bak_fulltext_*"))
        if not baks:
            sys.exit("无备份目录")
        src = baks[-1]
        print(f"[restore] 从 {src} 还原")
        for f in shards:
            shutil.copy2(src / f.name, DATA / f.name)
        print("[restore] 完成")
        return

    names, n = load_index()
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    # 人名 → 全文（DB 里 person 与 raw 关联）
    rows = con.execute(
        "SELECT p.name_zh AS nm, r.zh_text AS txt FROM person p "
        "JOIN raw r ON r.person_id=p.id"
    ).fetchall()
    full = {}
    for r in rows:
        if r["txt"] and len(r["txt"]) > 600:
            full[r["nm"]] = r["txt"]
    con.close()

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    bak = ROOT / f"data/bak_fulltext_{stamp}"
    if not args.dry:
        bak.mkdir(parents=True, exist_ok=True)

    changed = 0; head_total = 0; chars_gained = 0; done = 0
    t0 = time.time()
    for f in shards:
        m = re.search(r"\[(\d+)\]=(.*)", f.read_text(encoding="utf-8"), re.S)
        sn = int(m.group(1))
        arr = json.loads(m.group(2).rstrip(";").strip())
        dirty = False
        for j, rec in enumerate(arr):
            gi = sn * 2000 + j
            if gi >= len(names):
                break
            nm = names[gi]
            txt = full.get(nm)
            if not txt:
                continue
            bio, nh = to_md_bio(txt)
            if not bio or bio == rec.get("bio"):
                continue
            old_len = len(rec.get("bio", ""))
            rec["bio"] = bio
            rec["tr"] = 1 if len(bio) > 12000 else 0
            changed += 1
            head_total += nh
            chars_gained += len(bio) - old_len
            dirty = True
            if args.limit and changed >= args.limit:
                break
        done += len(arr)
        if dirty and not args.dry:
            shutil.copy2(f, bak / f.name)
            with f.open("w", encoding="utf-8") as fh:
                fh.write(f"(window.JHT=window.JHT||{{}})[{sn}]=")
                json.dump(arr, fh, ensure_ascii=False, separators=(",", ":"))
                fh.write(";")
        if args.limit and changed >= args.limit:
            break

    print(f"[fulltext] {'DRY ' if args.dry else ''}扫描={done} 改写={changed} "
          f"小标题={head_total} 净增字={chars_gained} 用时={time.time()-t0:.1f}s")
    if not args.dry:
        print(f"[fulltext] 备份={bak}")


if __name__ == "__main__":
    main()
