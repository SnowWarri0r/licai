"""本地交易规则库: 可选接入, 供问答按情境检索规则与原文。

规则库是一个目录, 只放在本机(默认 ~/data/rule-library, 环境变量 LICAI_RULE_LIBRARY 可改), 不进仓库。
目录里三样东西都可选, 有哪样用哪样:

    rules.json     规则列表, 每条 {id, system, kind, title, text, when?, indicators?, params?, confidence?, tags?}
                   system = 所属打法体系(aggressive 打板 / band 波段 / dip 低吸 / review 复盘 / common 通用)
    themes.json    主题卡片 {"taxonomy": [...], "cards": [{category, title, content, is_hard_rule?,
                   hypothesis?, falsify_cond?, evolution_2023_2026?, dates?, tags?}]}
    notes.sqlite   原文: 表 kb_note(doc_id, date, year, title, body) + FTS5 虚表 kb_note_fts(trigram, 按段落)

都没有时各函数返回空, 调用方照旧工作。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path

SYSTEMS = {"aggressive": "打板", "band": "波段", "dip": "低吸", "review": "复盘", "common": "通用", "theme": "主题卡片"}
_cache: dict = {"key": None, "rules": []}


def _dir() -> Path:
    return Path(os.environ.get("LICAI_RULE_LIBRARY") or Path.home() / "data" / "rule-library").expanduser()


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _load() -> list:
    d = _dir()
    rp, tp = d / "rules.json", d / "themes.json"
    key = (str(d), _mtime(rp), _mtime(tp))
    if _cache["key"] == key:
        return _cache["rules"]
    out = []
    if key[1]:
        try:
            for r in json.loads(rp.read_text(encoding="utf-8")):
                if r.get("title") and r.get("text"):
                    out.append({**r, "system": r.get("system") or "common"})
        except (OSError, ValueError):
            pass
    if key[2]:
        try:
            for i, c in enumerate(json.loads(tp.read_text(encoding="utf-8")).get("cards") or []):
                if c.get("title") and c.get("content"):
                    out.append({"id": f"card-{i}", "system": "theme", "kind": c.get("category", ""),
                                "title": c["title"], "text": c["content"], "tags": c.get("tags") or [],
                                "hard": bool(c.get("is_hard_rule")), "premise": c.get("hypothesis", ""),
                                "invalid_when": c.get("falsify_cond", ""),
                                "recent_change": c.get("evolution_2023_2026", ""), "dates": c.get("dates") or []})
        except (OSError, ValueError, AttributeError):
            pass
    _cache.update(key=key, rules=out)
    return out


def rules() -> list:
    return _load()


def _notes_db() -> Path | None:
    p = _dir() / "notes.sqlite"
    return p if p.exists() else None


def available() -> bool:
    return bool(rules()) or _notes_db() is not None


def stats() -> dict:
    by: dict = {}
    for r in rules():
        by[r["system"]] = by.get(r["system"], 0) + 1
    n = 0
    db = _notes_db()
    if db:
        try:
            with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as c:
                n = c.execute("select count(*) from kb_note").fetchone()[0]
        except sqlite3.Error:
            n = 0
    return {"rules": by, "notes": n}


def _grams(s: str) -> set:
    s = "".join(ch for ch in s if "一" <= ch <= "鿿" or ch.isalnum())
    return {s[i:i + 2] for i in range(len(s) - 1)} | set(s)


def _resolve_system(system: str) -> str:
    s = (system or "").strip()
    if not s:
        return ""
    for k, v in SYSTEMS.items():
        if s in (k, v):
            return k
    return s


def search(query: str, system: str = "", limit: int = 8) -> list:
    """按关键词找规则: 标题命中权重最高, 其次标签与正文; 可信度高、硬规则略加分。"""
    q = _grams(query or "")
    if not q:
        return []
    sys_key = _resolve_system(system)
    scored = []
    for r in rules():
        if sys_key and r["system"] != sys_key:
            continue
        s = (3 * len(q & _grams(r["title"])) + 2 * len(q & _grams(" ".join(r.get("tags") or [])))
             + len(q & _grams(r["text"])))
        if s:
            bonus = (2 if r.get("confidence") == "high" else 0) + (2 if r.get("hard") else 0)
            scored.append((s + bonus, r))
    scored.sort(key=lambda x: -x[0])
    out = []
    for _, r in scored[:limit]:
        item = {"id": r["id"], "system": SYSTEMS.get(r["system"], r["system"]), "kind": r.get("kind", ""),
                "title": r["title"], "text": r["text"]}
        for k in ("when", "indicators", "params", "confidence", "tags", "hard", "premise", "invalid_when",
                  "recent_change", "dates"):
            if r.get(k):
                item[k] = r[k]
        out.append(item)
    return out


def _fts_query(q: str) -> str:
    # trigram 分词: 每个词至少 3 个字才进索引; 短词留给 LIKE 兜底
    terms = [t for t in re.split(r"\s+", q.strip()) if t]
    return " AND ".join('"' + t.replace('"', '""') + '"' for t in terms if len(t) >= 3)


def search_notes(query: str, since: str = "", until: str = "", limit: int = 8) -> list:
    """在原文里全文检索, 返回命中段落的上下文(按日期新到旧)。空格分隔的多个词须同时出现在一段里。"""
    db = _notes_db()
    q = (query or "").strip()
    if not db or not q:
        return []
    where, args = [], []
    if since:
        where.append("date >= ?")
        args.append(since)
    if until:
        where.append("date <= ?")
        args.append(until)
    extra = (" AND " + " AND ".join(where)) if where else ""
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as c:
            fq = _fts_query(q)
            short = [t for t in re.split(r"\s+", q) if t and len(t) < 3]
            if fq:
                sql = (f"SELECT doc_id, date, title, snippet(kb_note_fts, 5, '【', '】', '…', 48) FROM kb_note_fts "
                       f"WHERE kb_note_fts MATCH ?{extra}" + "".join(" AND text LIKE ?" for _ in short)
                       + " ORDER BY date DESC LIMIT ?")
                rows = c.execute(sql, [fq, *args, *[f"%{t}%" for t in short], limit * 3]).fetchall()
            else:
                sql = (f"SELECT doc_id, date, title, text FROM kb_note_fts WHERE 1=1{extra}"
                       + "".join(" AND text LIKE ?" for _ in short) + " ORDER BY date DESC LIMIT ?")
                rows = c.execute(sql, [*args, *[f"%{t}%" for t in short], limit * 3]).fetchall()
    except sqlite3.Error:
        return []
    out, seen = [], set()
    for doc_id, date, title, text in rows:
        if doc_id in seen:
            continue
        seen.add(doc_id)
        if not fq:
            i = text.find(short[0]) if short else 0
            text = ("…" if i > 48 else "") + text[max(0, i - 48):i + 96] + "…"
        out.append({"doc_id": doc_id, "date": date, "title": title, "excerpt": text})
        if len(out) >= limit:
            break
    return out


def read_note(doc_id: str, max_chars: int = 6000) -> dict | None:
    db = _notes_db()
    if not db or not doc_id:
        return None
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as c:
            row = c.execute("SELECT doc_id, date, title, body FROM kb_note WHERE doc_id = ?", (doc_id,)).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    body = row[3]
    return {"doc_id": row[0], "date": row[1], "title": row[2], "body": body[:max_chars],
            "truncated": len(body) > max_chars}
