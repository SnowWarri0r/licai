"""本地交易纪律手册: 可选接入, 供交易复盘对照与问答检索。

手册是一份 Markdown, 只放在本机(默认 ~/data/handbook.md, 环境变量 LICAI_HANDBOOK 可改), 不进仓库。格式:

    ## 章(如 心法 / 买点 / 卖点与止损风控)
    ### 小节
    #### 一条规则的一句话标题
    **情境**：…  **做法**：…  **理由**：…  **边界**：…
    **强度**：铁律（反复强调）          # 铁律/经验/观察; 「反复强调」= 多篇文章出现
    **来源**：2017-08-16 至 2019-07-09，7 篇，…
    **摘录**：
    - 「原文」（2017-08-17）

规则正文里出现【时代性 YYYY】的, 表示与当时制度绑定, 默认不进复盘对照。
标题为「一次性观察」的小节整节跳过。没有这个文件时各函数返回空, 调用方照旧工作。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_FIELDS = {"情境": "situation", "做法": "action", "理由": "reason", "边界": "boundary", "强度": "strength", "来源": "source"}
_cache = {"mtime": None, "rules": []}


def _path() -> Path:
    return Path(os.environ.get("LICAI_HANDBOOK") or Path.home() / "data" / "handbook.md").expanduser()


def _parse(text: str) -> list:
    rules, chapter, section, cur = [], "", "", None
    for line in text.splitlines():
        if line.startswith("#### "):
            cur = {"chapter": chapter, "section": section, "title": line[5:].strip(), "quotes": [], "_body": []}
            if section != "一次性观察":
                rules.append(cur)
            continue
        if line.startswith("### "):
            section, cur = line[4:].strip(), None
            continue
        if line.startswith("## "):
            chapter, section, cur = line[3:].strip(), "", None
            continue
        if cur is None:
            continue
        cur["_body"].append(line)
        m = re.match(r"\s*-?\s*\*\*(.+?)\*\*[：:]\s*(.*?)\s*$", line)
        if m and m.group(1) in _FIELDS:
            cur[_FIELDS[m.group(1)]] = m.group(2)
            continue
        # 摘录两种写法: - 「原文」（日期）  或  > 原文（日期，…）
        m = (re.match(r"\s*-\s*「(.+)」\s*[（(](\d{4}-\d{2}-\d{2})", line)
             or re.match(r"\s*>\s*(.+?)\s*[（(](\d{4}-\d{2}-\d{2})", line))
        if m:
            cur["quotes"].append({"text": m.group(1), "date": m.group(2)})
    for r in rules:
        body = "\n".join(r.pop("_body"))
        st = r.get("strength", "")
        r["repeated"] = "反复强调" in st
        r["level"] = next((k for k in ("铁律", "经验", "观察") if k in st), "")
        era = re.search(r"【时代性\s*([^】]*)】", body)
        r["era"] = era.group(1).strip() if era else ""
        src = r.get("source", "")
        n = re.search(r"(\d+)\s*篇", src)
        r["n_articles"] = int(n.group(1)) if n else 1
        ds = re.findall(r"\d{4}-\d{2}-\d{2}", src)
        r["span"] = f"{ds[0][:4]}-{ds[-1][:4]}" if ds and ds[0][:4] != ds[-1][:4] else (ds[0][:4] if ds else "")
    return rules


def rules() -> list:
    p = _path()
    try:
        mt = p.stat().st_mtime
    except OSError:
        return []
    if _cache["mtime"] != mt:
        _cache["rules"] = _parse(p.read_text(encoding="utf-8"))
        _cache["mtime"] = mt
    return _cache["rules"]


def available() -> bool:
    return bool(rules())


# 复盘对照用的章: 纪律、卖点、仓位、情绪; 选股/题材/盘面多是打法细节, 不拿来评用户的持仓行为
_REVIEW_CHAPTERS = ("心法", "卖点", "止损", "仓位", "复盘", "情绪", "买点")


# 只属于打板接力这一种打法的规则; 复盘对照面向的是一般持仓与交易行为, 这些留给检索
_TACTIC_WORDS = ("打板", "连板", "接力", "封板", "炸板", "一字", "龙回头", "反包", "跟风", "首板", "二板", "竞价")


def review_digest(limit: int = 36) -> list:
    """复盘对照清单: 多篇反复出现、与当时制度无关、不限于打板打法的规则, 铁律在前, 篇数多的在前。"""
    pool = [r for r in rules() if r["repeated"] and not r["era"]
            and any(k in r["chapter"] for k in _REVIEW_CHAPTERS)
            and not any(w in r["title"] + r.get("situation", "") for w in _TACTIC_WORDS)]
    pool.sort(key=lambda r: (r["level"] != "铁律", -r["n_articles"]))
    return pool[:limit]


def digest_text(limit: int = 36) -> str:
    out = []
    for r in review_digest(limit):
        act = r.get("action", "")
        out.append(f"  · {r['title']}——{act[:90]}{'…' if len(act) > 90 else ''}")
    return "\n".join(out)


def lookup(title: str) -> dict | None:
    t = (title or "").strip()
    for r in rules():
        if r["title"] == t:
            return r
    return None


def _grams(s: str) -> set:
    s = "".join(ch for ch in s if "一" <= ch <= "鿿" or ch.isalnum())
    return {s[i:i + 2] for i in range(len(s) - 1)} | set(s)


def search(query: str, chapter: str = "", limit: int = 6) -> list:
    """按关键词找规则: 标题命中权重最高, 其次情境与做法; 返回精简字段。"""
    q = _grams(query or "")
    if not q:
        return []
    scored = []
    for r in rules():
        if chapter and chapter not in r["chapter"]:
            continue
        s = 3 * len(q & _grams(r["title"])) + len(q & _grams(r.get("situation", "") + r.get("action", "")))
        if s:
            scored.append((s + (2 if r["repeated"] else 0), r))
    scored.sort(key=lambda x: -x[0])
    return [{"title": r["title"], "chapter": r["chapter"], "section": r["section"],
             "situation": r.get("situation", ""), "action": r.get("action", ""),
             "reason": r.get("reason", ""), "boundary": r.get("boundary", ""),
             "strength": r.get("strength", ""), "articles": r["n_articles"], "span": r["span"],
             "era": r["era"], "quotes": r["quotes"][:2]}
            for _, r in scored[:limit]]
