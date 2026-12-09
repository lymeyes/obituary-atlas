#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把全量重抓的维基干净全文写回 DB raw + 前端分片（一次性回填）。

数据源：data/zh_clean_all.jsonl（fetch_zh_clean_all.py 产出）
每行 {n:人名, t:全文, s:状态, len:字数}；同名取最后一条（断点续跑会重复追加）。

策略：
- 只覆盖 s=ok 且正文有效（>=200字）的条目；空/失败条目跳过，保留原样。
- 排版用与 rebuild_bio_fulltext.py 相同的 to_md_bio（段落保留、短标题补 ## 、砍参考资料）。
- 只改 bio 和 tr 字段，分片其他字段/顺序完全不动；DB 只改 raw.zh_text/char_count/fetched_at。
- 写前整目录备份到 data/bak_zhclean_<stamp>/（gitignore 已排除 bak_*）。

用法：
  python3 scripts/apply_zh_clean_all.py --dry       # 只统计
  python3 scripts/apply_zh_clean_all.py             # 备份后回填
"""
from __future__ import annotations

import argparse, json, re, shutil, sqlite3, time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "jiaheji.db"
SHELF = Path.home() / "Obsidian" / "Bookshelf" / "驾鹤集"
DATA = SHELF / "data"
IDX = DATA / "jh.idx.js"
CACHE = ROOT / "data" / "zh_clean_all.jsonl"

STOP_RE = re.compile(
    r"^(参考资料|參考資料|外部連結|外部链接|参考文献|參考文獻|註釋|注释|"
    r"延伸阅读|延伸閱讀|参见|參見|参考|參考)\s*$", re.M)
HEAD_CLEAN = re.compile(r"^[　\s]*([^#\n]{2,16})[　\s]*$")
SENT_END = re.compile(r"[。！？；：，、,.!?;:]$")

# 正文开头的图片/模板残渣：wikitext 的 [[File:...|thumb|说明]] 转文本后
# 会留下 "## thumb"、"## 缩略图|230px|幼年时期" 这类假小标题。
ARTIFACT_HEAD = re.compile(
    r"^(thumb|thumbnail|缩略图|缩圖|frame|frameless|border|upright|none|"
    r"right|left|center|右|左|居中|\d+px|thumb\s*[|｜]|[|｜]|\{\{|-\{H)", re.I)

# 同一批残渣在未加 "## " 时是无前缀的裸行，形如 "thumb"、"缩略图|230px|幼年时期"
ARTIFACT_BARE = re.compile(
    r"^(thumb|thumbnail|缩略图|缩圖|frame|frameless|border|upright|none|"
    r"right|left|center|右|左|居中|\d+px)(\s*[|｜].*)?$"
    r"|^-\{H.*|^[|｜].*=.*|^[|｜]?\}.*|^__FORCETOC__$|^alt=.*|^Code snippet$", re.I)


def strip_lead(text: str, name: str = "") -> str:
    """删掉正文最前面连续的图片/模板/列表残渣行（真文章一定先有导语段）。"""
    lines = text.replace("\r", "").split("\n")
    i = 0
    while i < len(lines) and i < 12:
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        m = re.match(r"^#{2,4}\s*(.*)$", s)
        if m:
            body = m.group(1).strip()
            if not body or ARTIFACT_HEAD.match(body) or (name and body.startswith(name[:4])):
                i += 1
                continue
        elif (s.startswith("+ ") or s.startswith("- ")
              or ARTIFACT_BARE.match(s) or s.startswith("{{")):
            i += 1
            continue
        break
    return "\n".join(lines[i:]).strip()


def to_md_bio(text: str, name: str = "") -> tuple[str, int]:
    if not text:
        return "", 0
    text = strip_lead(text, name)
    text = STOP_RE.split(text.replace("\r", ""))[0].strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    out, nhead = [], 0
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            out.append(""); continue
        if re.match(r"^#{2,4}\s", s):
            out.append(s); nhead += 1; continue
        if (len(s) <= 16 and not SENT_END.search(s) and HEAD_CLEAN.match(s)
                and not s.endswith(("（", "(", "｜", "|"))):
            out.append("## " + s); nhead += 1
        else:
            out.append(s)
    bio = re.sub(r"\n{3,}", "\n\n", "\n".join(out).strip())
    return bio, nhead


def load_clean():
    """读 jsonl，同名取最后一条，只留有效全文。"""
    clean = {}
    if not CACHE.exists():
        return clean
    with CACHE.open(encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("s") == "ok" and len(d.get("t", "")) >= 200:
                clean[d["n"]] = d["t"]
    return clean


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--min-gain", type=int, default=0,
                    help="仅当新正文比旧正文长至少 N 字才覆盖（默认0=只要不同就覆盖）")
    args = ap.parse_args()

    clean = load_clean()
    s = IDX.read_text(encoding="utf-8")
    names = json.loads(s[s.index("=") + 1:].rstrip().rstrip(";"))["name"]
    pos = {nm: i for i, nm in enumerate(names)}

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    con = sqlite3.connect(DB)
    now = datetime.now().isoformat(timespec="seconds")
    changed_db = changed_shard = head_total = 0
    dirty_shards = {}
    t0 = time.time()

    # 先处理 DB（按名字批量更新）
    db_done = 0
    for nm, txt in clean.items():
        gi = pos.get(nm)
        if gi is None:
            continue
        row = con.execute("SELECT id FROM person WHERE name_zh=?", (nm,)).fetchone()
        if not row:
            continue
        if args.dry:
            db_done += 1
            continue
        clean_txt = strip_lead(txt, nm)
        con.execute("UPDATE raw SET zh_text=?,char_count=?,fetched_at=? WHERE person_id=?",
                    (clean_txt, len(clean_txt), now, row[0]))
        changed_db += 1
    if not args.dry:
        con.commit()
    con.close()

    # 再处理前端分片（逐片读写，避免全内存）
    shards = sorted(DATA.glob("jh.s*.js"))
    scanned = 0
    for f in shards:
        m = re.search(r"\[(\d+)\]=(.*)", f.read_text(encoding="utf-8"), re.S)
        sn = int(m.group(1))
        arr = json.loads(m.group(2).rstrip(";").strip())
        dirty = False
        for j, rec in enumerate(arr):
            gi = sn * 2000 + j
            if gi >= len(names):
                break
            txt = clean.get(names[gi])
            if not txt:
                continue
            bio, nh = to_md_bio(txt, names[gi])
            if not bio or bio == rec.get("bio"):
                continue
            if args.min_gain and len(bio) - len(rec.get("bio", "")) < args.min_gain:
                continue
            rec["bio"] = bio
            rec["tr"] = 1 if len(bio) > 12000 else 0
            dirty = True
            changed_shard += 1
            head_total += nh
        scanned += len(arr)
        if dirty and not args.dry:
            dirty_shards[sn] = (f, arr)

    # 备份 + 写盘（目录只需建一次）
    if not args.dry and dirty_shards:
        bak = ROOT / f"data/bak_zhclean_{stamp}"
        bak.mkdir(parents=True, exist_ok=True)
        for sn, (f, arr) in dirty_shards.items():
            shutil.copy2(f, bak / f.name)
            f.write_text(f"(window.JHT=window.JHT||{{}})[{sn}]=" +
                         json.dumps(arr, ensure_ascii=False, separators=(",", ":")),
                         encoding="utf-8")

    mode = "DRY " if args.dry else ""
    print(f"[zhclean] {mode}缓存有效={len(clean)} 扫描={scanned} "
          f"DB改写={changed_db if not args.dry else db_done} 分片改写={changed_shard} "
          f"小标题={head_total} 用时={time.time()-t0:.1f}s")
    if not args.dry and dirty_shards:
        print(f"[zhclean] 备份=data/bak_zhclean_{stamp}/ ({len(dirty_shards)}片)")


if __name__ == "__main__":
    main()
