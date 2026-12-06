"""复盘全景: 把每天的盘后复盘串成一条固定流程, 每一步留下判定, 票在各层之间怎么流动看得见。

八步: 环境 → 情绪 → 主线 → 范围 → 扫描 → 消息 → 选择 → 计划。
  · 环境/情绪/主线/消息: 系统按固定口径给标签, 用户确认或改写, 改写后存档。
  · 范围/扫描: 由现成数据自动生成(归类层股池、成交额前 100、分析插件清单、自选)。
  · 选择: 用户把票放进「激进 / 低吸 / 波段」三条道。
  · 计划: 按用户自己设的仓位规则, 由已确认的环境与情绪推出每条道明日的仓位上限;
          没设规则就显示未设。规则完全由用户定义, 系统只做查表。

一天一行存在 panorama_day(date, data JSON); 仓位规则存在 date='_rules' 那一行。
标签与上限都是用户规则下的客观推导, 不构成买卖建议。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import Counter

from database import get_db

STEPS = [
    {"key": "env", "title": "环境", "kind": "confirm", "options": ["强势", "震荡", "弱势"]},
    {"key": "mood", "title": "情绪", "kind": "confirm", "options": ["情绪高潮", "回暖/进攻", "分歧/震荡", "退潮/亏钱效应"]},
    {"key": "theme", "title": "主线", "kind": "confirm", "options": []},
    {"key": "scope", "title": "范围", "kind": "auto"},
    {"key": "scan", "title": "扫描", "kind": "auto"},
    {"key": "news", "title": "消息", "kind": "confirm", "options": ["偏暖", "中性", "偏冷"]},
    {"key": "pick", "title": "选择", "kind": "pick"},
    {"key": "plan", "title": "计划", "kind": "plan"},
]
LANES = [{"key": "aggr", "title": "激进"}, {"key": "dip", "title": "低吸"}, {"key": "swing", "title": "波段"}]
_LANE_KEYS = {x["key"] for x in LANES}

_DDL = ("CREATE TABLE IF NOT EXISTS panorama_day ("
        " date TEXT PRIMARY KEY, data TEXT NOT NULL DEFAULT '{}', updated_at REAL)")


# ---------------------------------------------------------------- 存储
async def _load(key: str) -> dict:
    db = await get_db()
    try:
        await db.execute(_DDL)
        cur = await db.execute("SELECT data FROM panorama_day WHERE date = ?", (key,))
        row = await cur.fetchone()
        return json.loads(row[0]) if row else {}
    finally:
        await db.close()


async def _save(key: str, data: dict) -> None:
    db = await get_db()
    try:
        await db.execute(_DDL)
        await db.execute("INSERT INTO panorama_day(date, data, updated_at) VALUES(?,?,?) "
                         "ON CONFLICT(date) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
                         (key, json.dumps(data, ensure_ascii=False), time.time()))
        await db.commit()
    finally:
        await db.close()


async def saved_dates(limit: int = 60) -> list[dict]:
    db = await get_db()
    try:
        await db.execute(_DDL)
        cur = await db.execute("SELECT date, data FROM panorama_day WHERE date != '_rules' "
                               "ORDER BY date DESC LIMIT ?", (limit,))
        out = []
        for d, raw in await cur.fetchall():
            data = json.loads(raw or "{}")
            steps = data.get("steps") or {}
            out.append({"date": d, "confirmed": sum(1 for v in steps.values() if v.get("label")),
                        "picks": sum(1 for v in (data.get("picks") or {}).values() if v.get("lane"))})
        return out
    finally:
        await db.close()


# ---------------------------------------------------------------- 系统标签(固定口径)
def env_label(closes: list[float]) -> tuple[str, list[str]]:
    """上证收盘对 20/60 日线的位置 + 20 日线方向。三者同向才给强势/弱势, 其余震荡。"""
    if len(closes) < 61:
        return "", ["指数历史不足 61 天, 没法判"]
    c = closes[-1]
    ma20 = sum(closes[-20:]) / 20
    ma60 = sum(closes[-60:]) / 60
    ma20_prev = sum(closes[-25:-5]) / 20
    up = ma20 > ma20_prev
    facts = [f"上证 {c:.0f}，20 日线 {ma20:.0f}，60 日线 {ma60:.0f}",
             f"20 日线较 5 日前{'上行' if up else '下行'}"]
    if c > ma20 > ma60 and up:
        return "强势", facts
    if c < ma20 < ma60 and not up:
        return "弱势", facts
    return "震荡", facts


def mood_label(money_effect, max_lb) -> str:
    """与情绪温度计同一套阈值: 看上一交易日涨停股今天的平均涨幅(赚钱效应)与最高连板。"""
    if money_effect is None:
        return ""
    if money_effect >= 3 and (max_lb or 0) >= 4:
        return "情绪高潮"
    if money_effect >= 1:
        return "回暖/进攻"
    if money_effect > -1:
        return "分歧/震荡"
    return "退潮/亏钱效应"


def _concepts(s: str) -> list[str]:
    return [x.strip() for x in re.split(r"[、,，/;；]", s or "") if x.strip()]


def theme_label(zt_rows: list[dict], top: int = 3) -> tuple[list[str], list[str]]:
    """当天涨停股里出现最多的题材。宽概念(如「芯片概念」「人工智能」)会天然偏多, 所以只当初稿。"""
    cnt = Counter()
    for r in zt_rows:
        for c in _concepts(r.get("theme") or r.get("industry") or ""):
            cnt[c] += 1
    best = [k for k, n in cnt.most_common(top) if n >= 2]
    return best, [f"{k} {n} 只" for k, n in cnt.most_common(8)]


def in_themes(theme: str, industry: str, themes: list[str]) -> bool:
    text = f"{theme or ''}、{industry or ''}"
    return any(t and (t in text or any(t in c or c in t for c in _concepts(text) if len(c) >= 2)) for t in themes)


# ---------------------------------------------------------------- 仓位规则
def lane_caps(rules: list[dict], env: str, mood: str) -> dict:
    """按顺序找第一条匹配的规则(环境、情绪可写 *), 给出三条道的上限%。没有匹配就全是 None。"""
    for i, r in enumerate(rules or []):
        if r.get("env", "*") in ("*", "", env) and r.get("mood", "*") in ("*", "", mood):
            return {"rule": i + 1, **{k: r.get(k) for k in _LANE_KEYS}}
    return {"rule": None, **{k: None for k in _LANE_KEYS}}


async def get_rules() -> list[dict]:
    return (await _load("_rules")).get("rules") or []


async def set_rules(rules: list[dict]) -> list[dict]:
    clean = []
    for r in rules or []:
        row = {"env": str(r.get("env") or "*"), "mood": str(r.get("mood") or "*")}
        for k in _LANE_KEYS:
            v = r.get(k)
            row[k] = None if v in (None, "") else max(0, min(100, float(v)))
        clean.append(row)
    await _save("_rules", {"rules": clean})
    return clean


# ---------------------------------------------------------------- 取数
async def _index_closes(day: str) -> list[float]:
    from services.market_data import fetch_index_history
    df = await asyncio.to_thread(fetch_index_history, "sh000001", 140)
    return [float(c) for d, c in zip(df["date"], df["close"]) if str(d)[:10] <= day]


async def _sentiment(day: str) -> dict:
    from services.sentiment_history import sentiment_series
    s = await sentiment_series(30)
    return next((r for r in s.get("series") or [] if r.get("date") == day), {})


async def _news() -> list[str]:
    try:
        from services.stock_agent import _tool_market_news
        r = await _tool_market_news(40)
        seen, out = set(), []
        # 政策面与重要快讯在前, 其余要闻补足
        for x in (r.get("policy_news") or []) + (r.get("important_flash") or []) + (r.get("headlines") or []):
            t = str(x.get("title") or "").strip()
            if t and t not in seen:
                seen.add(t)
                out.append(f"{x.get('time') or ''} {t}".strip()[:90])
        return out[:12]
    except Exception:
        return []


_LIST_MAX = 120   # 超过这个只数的清单是全量底表, 只用来给票补档位/雷区, 不当一个范围来源


def _analyzer_rows() -> list[tuple[str | None, dict]]:
    """分析插件的每日清单。返回 (来源名或 None, 行); None = 底表行, 只补字段。"""
    from services import analyzers as az
    out = []
    for lst in az.daily_lists_all():
        if lst.get("kind") == "stats":
            continue
        rows = [r for r in lst.get("rows") or [] if r.get("code")]
        name = f"{lst.get('display_name') or lst.get('analyzer') or '清单'}·{lst.get('title') or lst.get('id')}"
        for r in rows:
            out.append((name if len(rows) <= _LIST_MAX else None, r))
    return out


async def _auto(day: str) -> dict:
    """当天的自动部分: 三个标签的初稿和依据, 以及范围内的票。"""
    from database import get_stock_tags, list_watchlist
    tags, closes, senti = await asyncio.gather(get_stock_tags(day), _index_closes(day), _sentiment(day))
    zt = [r for r in tags if r.get("lb_count")]
    env, env_facts = env_label(closes)
    mood = mood_label(senti.get("money_effect"), senti.get("max_lb"))
    mood_facts = ([f"涨停 {senti.get('n_zt')}，跌停 {senti.get('n_dt')}，炸板率 {senti.get('zbl_rate')}%",
                   f"昨日涨停今日平均 {senti.get('money_effect'):+.2f}%，最高 {senti.get('max_lb')} 连板"]
                  if senti.get("money_effect") is not None else ["当天情绪档案还没有"])
    themes, theme_facts = theme_label(zt)

    stocks: dict = {}

    def add(code, name, source, **kw):
        s = stocks.setdefault(code, {"code": code, "name": name or code, "sources": [], "theme": "",
                                     "industry": "", "lb": 0, "jj": "", "decile": None, "leiqu": ""})
        if source not in s["sources"]:
            s["sources"].append(source)
        for k, v in kw.items():
            if v not in (None, "", 0) and not s.get(k):
                s[k] = v

    for r in tags:
        kw = dict(theme=r.get("theme") or "", industry=r.get("industry") or "", lb=r.get("lb_count") or 0,
                  jj=(f'{r["jj_days"]}天{r["jj_boards"]}板' if r.get("jj_days") and not r.get("jj_partial") else ""))
        if r.get("lb_count"):
            src = "连板" if r["lb_count"] >= 2 else ("首板" if (r.get("jj_boards") or 0) <= 1 else "反复板")
            add(r["stock_code"], r["name"], src, **kw)
        if r.get("amt_rank"):
            add(r["stock_code"], r["name"], "成交额前100", **kw)
    for w in await list_watchlist():
        add(w["stock_code"], w.get("stock_name"), "自选")
    try:
        rows = await asyncio.to_thread(_analyzer_rows)
    except Exception:
        rows = []
    for title, r in rows:
        if title:
            add(str(r["code"]), r.get("name"), title, industry=r.get("industry") or "",
                decile=r.get("decile"), leiqu=r.get("leiqu") or "")
    for title, r in rows:                       # 底表: 只给已在范围里的票补档位与雷区
        s = stocks.get(str(r["code"]))
        if s is not None and not title:
            s["decile"] = s.get("decile") or r.get("decile")
            s["leiqu"] = s.get("leiqu") or (r.get("leiqu") or "")
            s["industry"] = s.get("industry") or (r.get("industry") or "")
    return {"env": {"label": env, "facts": env_facts},
            "mood": {"label": mood, "facts": mood_facts},
            "theme": {"label": themes, "facts": theme_facts},
            "stocks": list(stocks.values()), "built_at": time.time()}


# ---------------------------------------------------------------- 组装
_SOURCE_ORDER = ["连板", "首板", "反复板", "成交额前100", "自选"]


def _primary_source(sources: list[str]) -> str:
    for s in _SOURCE_ORDER:
        if s in sources:
            return s
    return sources[0] if sources else "其他"


def _scan_bucket(s: dict, themes: list[str]) -> tuple[str, list[str]]:
    why = []
    risky = bool(s.get("leiqu")) or "ST" in (s.get("name") or "").upper()
    if s.get("leiqu"):
        why.append(f"雷区标记: {s['leiqu']}")
    if "ST" in (s.get("name") or "").upper():
        why.append("ST")
    main = in_themes(s.get("theme"), s.get("industry"), themes) if themes else False
    why.append("属于已确认主线" if main else ("不在已确认主线" if themes else "主线未确认"))
    if s.get("decile"):
        why.append(f"趋势清单第 {s['decile']} 档")
    if s.get("lb", 0) >= 3:
        why.append(f"{s['lb']} 连板, 高位")
    return ("雷区标记" if risky else ("主线内" if main else "非主线")), why


def assemble(day: str, auto: dict, saved: dict, rules: list[dict], plans: list[dict], news: list[str]) -> dict:
    """把自动部分、用户存档、规则、计划拼成页面要的一整份。纯函数, 便于测试。"""
    us = saved.get("steps") or {}
    picks = saved.get("picks") or {}

    def chosen(key):
        v = (us.get(key) or {}).get("label")
        return v if v not in (None, "", []) else None

    env = chosen("env") or auto["env"]["label"]
    mood = chosen("mood") or auto["mood"]["label"]
    themes = chosen("theme") or auto["theme"]["label"] or []
    planned = {p["code"] for p in plans}

    stocks = []
    for s in auto["stocks"]:
        bucket, why = _scan_bucket(s, themes)
        p = picks.get(s["code"]) or {}
        lane = p.get("lane") if p.get("lane") in _LANE_KEYS else None
        stocks.append({**s, "source": _primary_source(s["sources"]), "scan": bucket, "why": why,
                       "lane": lane, "pick_note": p.get("note", ""), "planned": s["code"] in planned})
    # 选了但已不在范围里的(比如手动加的), 也保留
    known = {s["code"] for s in stocks}
    for code, p in picks.items():
        if code not in known and p.get("lane") in _LANE_KEYS:
            stocks.append({"code": code, "name": p.get("name") or code, "sources": ["手动"], "source": "手动",
                           "scan": "非主线", "why": ["手动加入"], "lane": p["lane"], "pick_note": p.get("note", ""),
                           "planned": code in planned, "theme": "", "industry": "", "lb": 0, "jj": "",
                           "decile": None, "leiqu": ""})

    lane_title = {x["key"]: x["title"] for x in LANES}
    cols = [
        ("范围", lambda s: s["source"]),
        ("扫描", lambda s: s["scan"]),
        # 只有主线内的票进「选择」列(待选); 非主线、雷区标记停在扫描列。已放进三条道的不论出处都进。
        ("选择", lambda s: lane_title.get(s["lane"]) or ("待选" if s["scan"] == "主线内" else None)),
        ("计划", lambda s: ("已建计划" if s["planned"] else "未建计划") if s["lane"] else None),
    ]
    nodes, links = {}, Counter()
    for s in stocks:
        path = [(c, f(s)) for c, f in cols]
        path = [(c, n) for c, n in path if n]
        s["path"] = [n for _, n in path]
        for c, n in path:
            nodes.setdefault((c, n), []).append(s["code"])
        for (c1, n1), (c2, n2) in zip(path, path[1:]):
            links[((c1, n1), (c2, n2))] += 1
    node_list = [{"id": f"{c}:{n}", "col": c, "name": n, "count": len(v), "codes": v}
                 for (c, n), v in nodes.items()]
    link_list = [{"from": f"{a[0]}:{a[1]}", "to": f"{b[0]}:{b[1]}", "count": n} for (a, b), n in links.items()]

    caps = lane_caps(rules, env, mood)
    n_pick = sum(1 for s in stocks if s["lane"])
    steps = []
    for st in STEPS:
        k = st["key"]
        row = {**st}
        if st["kind"] == "confirm":
            a = auto.get(k) or {"label": "" if k != "theme" else [], "facts": []}
            if k == "news":
                a = {"label": "", "facts": news}
            u = us.get(k) or {}
            row.update(auto=a["label"], facts=a["facts"], label=u.get("label"), note=u.get("note", ""))
            row["status"] = ("已改写" if u.get("label") and u.get("label") != a["label"] else "已确认") \
                if u.get("label") else "待确认"
        elif k == "scope":
            c = Counter(s["source"] for s in stocks)
            row.update(status="已生成", facts=[f"{n} {v} 只" for n, v in c.most_common()])
        elif k == "scan":
            c = Counter(s["scan"] for s in stocks)
            row.update(status="已生成", facts=[f"{n} {v} 只" for n, v in c.most_common()]
                       + ["主线内的票进入「选择」列待选; 非主线与雷区标记停在这一列, 点节点仍可查看与手动放进三条道"])
        elif k == "pick":
            c = Counter(lane_title[s["lane"]] for s in stocks if s["lane"])
            row.update(status=f"已选 {n_pick}" if n_pick else "未选",
                       facts=[f"{n} {v} 只" for n, v in c.items()] or ["在漏斗里点票, 放进三条道"])
        elif k == "plan":
            n_planned = sum(1 for s in stocks if s["lane"] and s["planned"])
            row.update(status="规则未设" if caps["rule"] is None else f"命中规则 {caps['rule']}",
                       facts=[f"已选 {n_pick} 只, 其中 {n_planned} 只建了计划"])
        steps.append(row)

    return {"date": day, "steps": steps, "lanes": LANES, "env": env, "mood": mood, "themes": themes,
            "caps": caps, "rules": rules, "nodes": node_list, "links": link_list,
            "stocks": {s["code"]: s for s in stocks},
            "note": "标签按固定口径生成, 仓位上限按你设的规则查表, 均为客观推导, 不构成买卖建议。"}


async def latest_day() -> str | None:
    from database import get_tag_dates
    ds = await get_tag_dates(limit=10000)
    return ds[-1] if ds else None


async def build(day: str | None = None, refresh: bool = False) -> dict:
    day = day or await latest_day()
    if not day:
        return {"error": "还没有归类数据"}
    saved = await _load(day)
    auto = saved.get("auto")
    # 自动部分算一次就存档: 回看历史时看到的是当天的样子, 不随之后的数据漂移
    if not auto or refresh:
        auto = await _auto(day)
        saved["auto"] = auto
        await _save(day, saved)
    from services import trade_plan as tp
    plans = await tp.list_plans(tp.next_trading_day(day))
    news = saved.get("news")
    if news is None and day == await latest_day():   # 只在最近一个复盘日抓当下快讯; 更早的日子没存就空着
        news = await _news()
        saved["news"] = news
        await _save(day, saved)
    return assemble(day, auto, saved, await get_rules(), plans, news or [])


async def set_step(day: str, key: str, label, note: str = "") -> dict:
    if key not in {s["key"] for s in STEPS if s["kind"] == "confirm"}:
        raise ValueError(f"步骤 {key} 不需要确认")
    saved = await _load(day)
    saved.setdefault("steps", {})[key] = {"label": label, "note": note or "", "at": time.time()}
    await _save(day, saved)
    return await build(day)


async def set_pick(day: str, code: str, lane: str | None, note: str = "", name: str = "") -> dict:
    if lane not in (None, "", *_LANE_KEYS):
        raise ValueError("lane 只能是 aggr / dip / swing 或空")
    saved = await _load(day)
    picks = saved.setdefault("picks", {})
    if lane:
        picks[code] = {"lane": lane, "note": note or "", "name": name}
    else:
        picks.pop(code, None)
    await _save(day, saved)
    return await build(day)
