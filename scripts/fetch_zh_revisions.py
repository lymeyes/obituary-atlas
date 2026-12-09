#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全量重抓中文维基正文（走 revisions 批量接口，绕开 extracts 限流）。

背景：prop=extracts&explaintext 全文每次仅返回1条且易触发 429 IP 限流；
prop=revisions&rvprop=content 批量每次可返回 50 条完整 wikitext（约8秒），
本地用 mwparserfromhell 转纯文本，再用 person 表结构化日期回填模板丢失的
生卒括号，质量与服务端 explaintext 相当。

输出 data/zh_clean_all.jsonl（与 fetch_zh_clean_all.py 同格式）：
  每行 {n:人名, t:纯文本, s:状态, len:字数}
断点续跑：已在缓存的名字自动跳过；--retry-fail 补失败项。

用法：
  python3 scripts/fetch_zh_revisions.py --limit 100            # 探测
  python3 scripts/fetch_zh_revisions.py                        # 全量
  python3 scripts/fetch_zh_revisions.py --retry-fail           # 补失败
"""
from __future__ import annotations

import argparse, json, random, re, sqlite3, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

import mwparserfromhell

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "jiaheji.db"
OUT = ROOT / "data" / "zh_clean_all.jsonl"
API = "https://zh.wikipedia.org/w/api.php"
UA = "JHReader/1.0 (offline bookshelf fulltext rebuild; contact: local research)"

# 正文里整块删除的模板（信息框/维护标记/引用）
SKIP_TPL = (
    "infobox", "艺人", "officeholder", "not", "other uses", "noteTA",
    "citation", "cite ", "reflist", "reference", "导航", "distinguish",
    "redirect", "pp-", "protection", "cleanup", "unreferenced", "about",
    "roleum", "vari", "short description", "short description with logo",
    "multiple issues", "advert", "copyedit", "tone", "primary sources",
)


def cn_date(s: str) -> str:
    """YYYY-MM-DD → YYYY年M月D日；容错到年月。"""
    if not s:
        return ""
    parts = s.split("-")
    try:
        y = int(parts[0])
    except ValueError:
        return s
    out = f"{y}年"
    if len(parts) > 1 and parts[1]:
        out += f"{int(parts[1])}月"
        if len(parts) > 2 and parts[2]:
            out += f"{int(parts[2])}日"
    return out


def wt2text(wt: str, born: str = "", died: str = "", en: str = "") -> str:
    code = mwparserfromhell.parse(wt)
    # 删信息框/维护模板
    for t in list(code.filter_templates(recursive=False)):
        name = str(t.name).strip()
        low = name.lower()
        if any(k.lower() in low for k in SKIP_TPL) or low.startswith("not") or low.startswith("note"):
            try:
                code.remove(t)
            except Exception:
                pass
    # 删引用标签（含内容）
    for tag in list(code.filter_tags(recursive=True)):
        if tag.tag.lower() in ("ref", "references"):
            try:
                code.remove(tag)
            except Exception:
                pass
    txt = code.strip_code(normalize=True, collapse=True)
    txt = re.sub(r"\n{3,}", "\n\n", txt).strip()

    # 用结构化日期回填模板丢失的生卒括号
    datestr = cn_date(born)
    if datestr and died:
        datestr += "—" + cn_date(died)
    if datestr:
        # 形态1: 完全空括号 （）
        if "（）" in txt[:200]:
            txt = txt.replace("（）", "（" + datestr + "）", 1)
        # 形态2: 只有逗号 （，） / (，) —— 英文模板被删
        m = re.search(r"[（(]\s*，\s*[）)]", txt[:200])
        if m:
            inner = (f"英語：{en}，" if en else "") + datestr
            txt = txt[:m.start()] + "（" + inner + "）" + txt[m.end():]
    # 清理孤立脚注数字行（4-5位纯数字独立成行）
    txt = re.sub(r"\n[ \t]*\d{3,5}[ \t]*\n", "\n", txt)
    return txt.strip()


def load_meta():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT name_zh, wiki_zh_title, born_date, died_date, name_en FROM person"
    ).fetchall()
    con.close()
    return rows


def load_done():
    done = set()
    if OUT.exists():
        with OUT.open(encoding="utf-8") as f:
            for line in f:
                try:
                    done.add(json.loads(line)["n"])
                except Exception:
                    pass
    return done


def fetch_batch(items):
    """items: [(name, title, born, died, en)] → [(name, text, status, len)]"""
    titles = [it[1] or it[0] for it in items]
    params = urllib.parse.urlencode({
        "action": "query", "prop": "revisions", "rvprop": "content",
        "rvslots": "main", "format": "json", "titles": "|".join(titles),
        "redirects": "1",
    })
    url = API + "?" + params
    last_err = None
    for attempt in range(6):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=40) as r:
                d = json.load(r)
            pages = d.get("query", {}).get("pages", {})
            # 标题可能经规范化/重定向，用 normalized/redirects 映射回原名
            norm = {x["from"]: x["to"] for x in d.get("query", {}).get("normalized", [])}
            redir = {x["from"]: x["to"] for x in d.get("query", {}).get("redirects", [])}
            by_title = {}
            for p in pages.values():
                revs = p.get("revisions")
                if not revs:
                    continue
                wt = revs[0].get("slots", {}).get("main", {}).get("*", "")
                by_title[p.get("title", "")] = wt
            out = []
            for name, title, born, died, en in items:
                t = norm.get(title, title)
                t = redir.get(t, t)
                wt = by_title.get(t, "")
                if not wt:
                    out.append((name, "", "empty"))
                else:
                    text = wt2text(wt, born, died, en)
                    out.append((name, text, "ok" if text else "empty"))
            return out
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504):
                wait = min(120, (2 ** attempt) * 5) + random.uniform(0, 3)
                time.sleep(wait)
                continue
            return [(it[0], "", f"err{e.code}") for it in items]
        except Exception as e:
            # 网络中断（VPN 掉线等）：原地等待恢复后重试当前批，不浪费整批数据
            last_err = e
            if isinstance(e, (urllib.error.URLError, TimeoutError, OSError)):
                for w in range(20):  # 最多等约 5 分钟
                    time.sleep(15)
                    if probe_network():
                        break
                else:
                    return [(it[0], "", "fail:" + type(last_err).__name__) for it in items]
                continue
            time.sleep(min(90, (2 ** attempt) * 3) + random.uniform(0, 2))
    return [(it[0], "", "fail:" + type(last_err).__name__) for it in items]


def probe_network() -> bool:
    """轻量探测维基 API 是否可达。"""
    try:
        req = urllib.request.Request(
            API + "?" + urllib.parse.urlencode({"action": "query", "format": "json", "meta": "siteinfo"}),
            headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            json.load(r)
        return True
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=50)
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少个名字")
    ap.add_argument("--retry-fail", action="store_true")
    ap.add_argument("--sleep", type=float, default=2.0, help="每批间隔秒")
    args = ap.parse_args()

    meta = load_meta()
    done = load_done()
    todo = []
    for name, title, born, died, en in meta:
        if name in done:
            continue
        todo.append((name, title, born, died, en))
    if args.limit:
        todo = todo[:args.limit]
    print(f"[fetch-rev] total={len(meta)} cached={len(done)} todo={len(todo)} "
          f"batch={args.batch} sleep={args.sleep}", flush=True)

    t0 = time.time()
    ok = empty = err = 0
    with OUT.open("a", encoding="utf-8") as f:
        for bi in range(0, len(todo), args.batch):
            chunk = todo[bi:bi + args.batch]
            res = fetch_batch(chunk)
            for name, text, status in res:
                if status == "ok":
                    ok += 1
                elif status == "empty":
                    empty += 1
                else:
                    err += 1
                f.write(json.dumps({"n": name, "t": text, "s": status, "len": len(text)},
                                   ensure_ascii=False) + "\n")
            f.flush()
            done_n = bi + len(chunk)
            if done_n % 200 == 0 or done_n == len(todo):
                el = time.time() - t0
                rate = done_n / el if el else 0
                eta = (len(todo) - done_n) / rate if rate else 0
                print(f"[{done_n}/{len(todo)}] ok={ok} empty={empty} err={err} "
                      f"{el:.0f}s {rate:.1f}/s ETA {eta/60:.0f}min", flush=True)
            time.sleep(args.sleep)
    print(f"[done] ok={ok} empty={empty} err={err} total={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
