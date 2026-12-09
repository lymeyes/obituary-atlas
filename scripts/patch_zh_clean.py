#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用维基 API explaintext 干净全文，补齐指定人物的 DB raw + 前端中文分片。

背景：DB raw 是早期 FTS 抓取，含空括号（）、数字脚注残留；部分人物（如李小龙）
完全没抓到。维基 API prop=extracts&explaintext 返回干净全文。

数据源：/tmp/zh_clean_*.json  {人名: 中文全文}
用法：
  python3 scripts/patch_zh_clean.py /tmp/zh_clean_2.json
  python3 scripts/patch_zh_clean.py /tmp/zh_clean_2.json --write
默认 dry-run，加 --write 才落盘（自动备份）。
"""
from __future__ import annotations

import argparse, json, re, shutil, sqlite3, sys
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
SENT_END = re.compile(r"[。！？；：，、,.!?;:]$")


def to_md(text: str) -> str:
    text = STOP_RE.split(text.replace("\r", ""))[0].strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    out = []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            out.append(""); continue
        if re.match(r"^#{2,4}\s", s):
            out.append(s); continue
        if len(s) <= 16 and not SENT_END.search(s):
            out.append("## " + s)
        else:
            out.append(s)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out).strip())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    clean = json.loads(args.src.read_text(encoding="utf-8"))
    s = IDX.read_text(encoding="utf-8")
    idx = json.loads(s[s.index("=") + 1:].rstrip().rstrip(";"))
    pos = {nm: i for i, nm in enumerate(idx["name"])}

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    con = sqlite3.connect(DB)
    changed_db = 0; changed_shard = 0
    shard_cache = {}

    for nm, txt in clean.items():
        if not txt:
            print(f"[skip] {nm}: 空文本"); continue
        gi = pos.get(nm)
        if gi is None:
            print(f"[skip] {nm}: 不在索引"); continue
        bio = to_md(txt)
        # DB
        row = con.execute("SELECT id FROM person WHERE name_zh=?", (nm,)).fetchone()
        if row:
            print(f"[{nm}] idx={gi} raw {len(txt)}字 -> bio {len(bio)}字")
            if args.write:
                con.execute("UPDATE raw SET zh_text=?,char_count=?,fetched_at=? WHERE person_id=?",
                            (txt, len(txt), datetime.now().isoformat(timespec="seconds"), row[0]))
                changed_db += 1
        # 前端分片
        sh = gi // 2000; off = gi % 2000
        if sh not in shard_cache:
            f = DATA / f"jh.s{sh:03d}.js"
            t = f.read_text(encoding="utf-8")
            m = re.search(r"\[(\d+)\]=(.*)", t, re.S)
            shard_cache[sh] = (f, json.loads(m.group(2).rstrip(";").strip()))
        f, arr = shard_cache[sh]
        print(f"      分片 {f.name}[{off}] 旧bio={len(arr[off].get('bio',''))}字 -> 新={len(bio)}字")
        if args.write:
            arr[off]["bio"] = bio
            arr[off]["tr"] = 1 if len(bio) > 12000 else 0
            changed_shard += 1

    if args.write:
        con.commit(); con.close()
        for sh, (f, arr) in shard_cache.items():
            shutil.copy2(f, ROOT / f"data/{f.name}.bak-{stamp}")
            f.write_text(f"(window.JHT=window.JHT||{{}})[{sh}]=" +
                         json.dumps(arr, ensure_ascii=False, separators=(",", ":")) + ";",
                         encoding="utf-8")
        print(f"[done] DB={changed_db}条 分片={changed_shard}条 备份后缀={stamp}")
    else:
        con.close()
        print("[dry-run] 未写盘，加 --write 生效")


if __name__ == "__main__":
    main()
