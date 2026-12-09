#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""巴菲特全文补丁：把联网抓取的中英文全文写入三处真源 + 前端。

- DB raw.zh_text          中文全文（后续 rebuild 复用）
- data/en_bio.json        英文全文（后续 build_en_bio_js 复用）
- 前端 jh.s024.js / jh.enbio.js  立即生效
数据源：/tmp/buffett_full.json（fetch_en 抓取，含 fetched 时间）
"""
import json, re, shutil, sqlite3, sys, time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "jiaheji.db"
ENBIO = ROOT / "data" / "en_bio.json"
SHELF = Path.home() / "Obsidian" / "Bookshelf" / "驾鹤集"
DATA = SHELF / "data"
SRC = Path("/tmp/buffett_full.json")
NAME = "沃伦·巴菲特"
IDX_GLOBAL = 49113
SHARD = IDX_GLOBAL // 2000
OFF = IDX_GLOBAL % 2000

STOP_RE = re.compile(
    r"^(参考资料|參考資料|外部連結|外部链接|参考文献|參考文獻|註釋|注释|"
    r"延伸阅读|延伸閱讀|参见|參見|参考|參考)\s*$", re.M)
SENT_END = re.compile(r"[。！？；：，、,.!?;:]$")


def to_md(text):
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
    d = json.loads(SRC.read_text(encoding="utf-8"))
    zh, en = d["zh"], d["en"]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"[patch] {NAME}: zh={len(zh)} en={len(en)} fetched={d['fetched']}")

    # 1) DB raw
    con = sqlite3.connect(DB)
    pid = con.execute("SELECT id FROM person WHERE name_zh=?", (NAME,)).fetchone()[0]
    con.execute("UPDATE raw SET zh_text=?, char_count=?, fetched_at=? WHERE person_id=?",
                (zh, len(zh), datetime.now().isoformat(timespec="seconds"), pid))
    con.commit(); con.close()
    print("[patch] DB raw 更新")

    # 2) en_bio.json
    eb = json.loads(ENBIO.read_text(encoding="utf-8"))
    rec = eb["bio"].setdefault(NAME, {})
    rec["en"] = "Warren Buffett"
    rec["bio"] = en
    eb["built"] = datetime.now().isoformat(timespec="seconds")
    shutil.copy2(ENBIO, ROOT / f"data/en_bio.json.bak-{stamp}")
    ENBIO.write_text(json.dumps(eb, ensure_ascii=False), encoding="utf-8")
    print("[patch] en_bio.json 更新")

    # 3) 前端中文分片
    f = DATA / f"jh.s{SHARD:03d}.js"
    shutil.copy2(f, ROOT / f"data/jh.s{SHARD:03d}.js.bak-{stamp}")
    txt = f.read_text(encoding="utf-8")
    m = re.search(r"\[(\d+)\]=(.*)", txt, re.S)
    arr = json.loads(m.group(2).rstrip(";").strip())
    arr[OFF]["bio"] = to_md(zh)
    arr[OFF]["tr"] = 0
    f.write_text(f"(window.JHT=window.JHT||{{}})[{SHARD}]=" +
                 json.dumps(arr, ensure_ascii=False, separators=(",", ":")) + ";",
                 encoding="utf-8")
    print(f"[patch] {f.name} 更新 bio={len(arr[OFF]['bio'])}字")

    # 4) 前端英文分片（按索引位对齐）
    ef = DATA / "jh.enbio.js"
    shutil.copy2(ef, ROOT / f"data/jh.enbio.js.bak-{stamp}")
    et = ef.read_text(encoding="utf-8")
    em = re.search(r"JHENBIO=(\[.*\]);?\s*$", et, re.S)
    earr = json.loads(em.group(1))
    earr[IDX_GLOBAL] = en
    ef.write_text("window.JHENBIO=" + json.dumps(earr, ensure_ascii=False, separators=(",", ":")) + ";",
                  encoding="utf-8")
    print(f"[patch] jh.enbio.js 更新 bio={len(en)}字")


if __name__ == "__main__":
    main()
