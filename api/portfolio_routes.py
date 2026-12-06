"""Portfolio management REST endpoints."""
from __future__ import annotations
import asyncio
from typing import Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from models import HoldingCreate, HoldingUpdate, HoldingResponse
from database import (
    get_all_holdings, get_holding, add_holding, update_holding, delete_holding,
    get_position_actions, add_position_action, update_position_action, delete_position_action,
    list_brokers,
    get_thesis, list_theses, set_thesis, delete_thesis,
)
from services.market_data import (
    quote_today_valid,
    get_realtime_quotes, get_stock_name, get_stock_sector, get_stock_sector_detail,
    normalize_stock_code, split_stock_code, get_fx_info, is_a_share,
)
from services.position_ledger import compute_position_state, ledger_state

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])


async def _broker_stock_fee(broker_name):
    """按券商 name 返回 (股票佣金费率, 最低). 找不到→默认券商. 都没有→(None,None) 用模块默认。"""
    brokers = await list_brokers()
    b = next((x for x in brokers if x["name"] == broker_name), None) if broker_name else None
    if b is None:
        b = next((x for x in brokers if x["is_default"]), None) or (brokers[0] if brokers else None)
    if b is None:
        return (None, None)
    return (b["stock_rate"], b["stock_min"])


class ActionCreate(BaseModel):
    action_type: str  # BUY / SELL / ADD / REDUCE / DIVIDEND / BONUS / SPLIT(港美股拆合股: price=比例, shares=0)
    price: float
    shares: float   # 美股可碎股; A 股/港股由 _check_shares 校验为整数
    trade_date: Optional[str] = None  # YYYY-MM-DD
    trade_time: Optional[str] = None  # HH:MM 成交时刻(可选, 留空则用录入时间)
    note: Optional[str] = ""
    fee: Optional[float] = None    # 手续费覆盖(原币: A 股人民币、港股港元、美股美元); None 让后端按券商费率自动算
    broker: Optional[str] = None   # 本笔券商(可选, 留空用持仓默认)
    fx_rate: Optional[float] = None  # 港美股成交日汇率(每 1 原币折人民币), 按结单填; 不填按成交日自动取


class ActionUpdate(BaseModel):
    action_type: Optional[str] = None
    price: Optional[float] = None
    shares: Optional[float] = None
    trade_date: Optional[str] = None
    trade_time: Optional[str] = None   # 成交时刻 HH:MM; None=不动, ""=清空, "HH:MM"=设值
    note: Optional[str] = None
    fee: Optional[float] = None
    fee_set: bool = False           # 显式标记"我要改 fee" (用于区分 fee=None=清空 还是 不动)
    broker: Optional[str] = None    # 本笔券商; None=不动, ""=清空(回退持仓默认), 名称=设值
    fx_rate: Optional[float] = None  # 港美股成交日汇率; None=不动(改了日期则按新日期重取), 0=按日期重取, 正数=设值


async def _default_broker_name():
    """配置里的默认券商名(is_default), 没有则第一个。用于显示回退(选"默认券商"时也能打 tag)。"""
    brokers = await list_brokers()
    d = next((x for x in brokers if x.get("is_default")), None) or (brokers[0] if brokers else None)
    return d["name"] if d else None


async def _broker_fee_resolver():
    """一次性读券商表, 返回 (name)->(rate,min) 解析器。实现在 position_ledger.broker_fee_resolver。"""
    from services.position_ledger import broker_fee_resolver
    return await broker_fee_resolver()


async def _attach_auto_fees(actions: list, stock_code: str, holding_broker, resolve=None, fee_overrides=None):
    """给每笔流水按自己的 broker(没有则用持仓券商)预算自动手续费 → a['_auto_fee']。
    实现在 position_ledger.attach_auto_fees(按委托合并最低佣金、港美股按券商收费方案)。"""
    from services.position_ledger import attach_auto_fees
    if fee_overrides is None:
        return await attach_auto_fees(actions, stock_code, holding_broker, resolve)
    return await attach_auto_fees(actions, stock_code, holding_broker, resolve, fee_overrides)


async def _trade_fx(stock_code: str, trade_date, given=None):
    """港美股流水要记的成交日汇率: 手填为准, 否则按成交日取(今天=实时, 过去=当日中间价)。A 股返回 None。"""
    if not str(stock_code or "").upper().startswith(("HK.", "US.")):
        return None
    if given is not None and given > 0:
        return float(given)
    from services.market_data import code_fx_on
    from datetime import date as _date
    return await asyncio.to_thread(code_fx_on, stock_code, str(trade_date or "")[:10] or _date.today().isoformat())


def _current_segment_brokers(actions: list, default_broker) -> list:
    """当前持仓段(最后一次清仓之后)实际用到的券商集合。
    每笔 broker 为空则回退持仓默认。用于主行显示真实券商, 而非陈旧的持仓级标签。"""
    acq, red = {"BUY", "ADD", "BONUS"}, {"SELL", "REDUCE"}
    sa = sorted(actions, key=lambda a: (a.get("trade_date") or a.get("created_at") or "", a.get("id") or 0))
    seg_start, sh = 0, 0
    for i, a in enumerate(sa):
        t = a.get("action_type")
        if t in acq:
            sh += float(a.get("shares") or 0)
        elif t == "SPLIT":
            from services.position_ledger import split_ratio
            sh = sh * (split_ratio(a) or 1)
        elif t in red:
            sh -= float(a.get("shares") or 0)
            if sh <= 1e-9:
                sh = 0
                seg_start = i + 1
    out = []
    for a in sa[seg_start:]:
        if a.get("action_type") in acq:
            b = a.get("broker") or default_broker
            if b and b not in out:
                out.append(b)
    return out


async def _recompute_holding(stock_code: str):
    """Rebuild holding shares/cost_price from FIFO ledger."""
    actions = await get_position_actions(stock_code, limit=500)
    h = await get_holding(stock_code)
    hb = (h or {}).get("broker")
    state = await ledger_state(stock_code, actions, hb, dilute=False)   # 每笔按各自券商费率
    if state["shares"] > 0:
        await update_holding(stock_code, shares=state["shares"], cost_price=state["cost_price"])
    else:
        # No shares left — keep holding row but set shares=0
        await update_holding(stock_code, shares=0, cost_price=0)


@router.get("")
async def list_holdings() -> list[HoldingResponse]:
    holdings = await get_all_holdings()
    if not holdings:
        return []

    codes = [h["stock_code"] for h in holdings]
    quotes = await get_realtime_quotes(codes)

    # 行业并行查 (24h cache, 首次会发外网请求)
    import asyncio
    sector_results = await asyncio.gather(
        *(get_stock_sector(c) for c in codes), return_exceptions=True,
    )
    sector_map = {}
    for code, sec in zip(codes, sector_results):
        sector_map[code] = sec if (isinstance(sec, str) and sec) else None

    fee_resolve = await _broker_fee_resolver()       # 券商费率解析器(一次性, 全持仓共用)
    default_broker_name = await _default_broker_name()
    from database import get_config
    fee_overrides = await get_config("fee_schedules")

    result = []
    for h in holdings:
        code = h["stock_code"]
        # 现算 shares/cost_price (而非读 holdings 表存的值): 综合成本法按"持仓段"
        # 计算, 清仓后复活会重置成本, 存量值可能是旧算法写的, 现算保证一致。
        hb = h.get("broker") or default_broker_name   # 持仓未设则回退配置默认, 让"默认券商"也有 tag
        broker_display = hb
        q = quotes.get(code)
        current_price = q["price"] if q else None
        change_pct = q["change_pct"] if q else None
        market = (q or {}).get("market") or split_stock_code(code)[0]
        currency = (q or {}).get("currency") or ("HKD" if market == "HK" else "USD" if market == "US" else "CNY")
        fx_info = {
            "rate": (q or {}).get("fx_rate") or 1.0,
            "source": (q or {}).get("fx_source") or ("CNY" if currency == "CNY" else ""),
            "time": (q or {}).get("fx_time") or "",
        }
        if currency != "CNY" and not (q or {}).get("fx_rate"):
            fx_info = get_fx_info(currency)
        fx_rate = float(fx_info.get("rate") or 1.0)
        cost_value_cny = None      # 港美股: 按各笔成交日汇率折的人民币成本(含本金汇兑)
        try:
            _acts = await get_position_actions(code, limit=500)
            if _acts:
                _st = await ledger_state(code, _acts, hb, resolve=fee_resolve, fee_overrides=fee_overrides,
                                         fx_now=fx_rate if currency != "CNY" else None)
                h["shares"] = _st["shares"]
                h["cost_price"] = _st["cost_price"]
                if currency != "CNY":
                    cost_value_cny = _st.get("cost_value_cny")
                if _st.get("div_per_share"):
                    h["div_per_share"] = _st["div_per_share"]
                # 主行券商: 显示当前持仓段实际用的(单一→该券商, 多个→"多券商")
                brs = _current_segment_brokers(_acts, hb)
                if brs:
                    broker_display = brs[0] if len(brs) == 1 else "多券商"
        except Exception:
            pass

        # Auto-fix empty stock name
        if not h["stock_name"] and q and q.get("stock_name"):
            await update_holding(code, stock_name=q["stock_name"])
            h["stock_name"] = q["stock_name"]

        unrealized_pnl = None
        pnl_pct = None
        market_value = None
        original_cost_value = round(h["cost_price"] * h["shares"], 2)
        original_market_value = None
        cost_value = round(original_cost_value * fx_rate, 2)
        fx_pnl = None
        if cost_value_cny is not None and h["shares"]:
            # 成本按成交日汇率: 浮动盈亏 = 现市值(现汇率) − 人民币成本, 其中本金汇兑 = 原币成本 × 现汇率 − 人民币成本
            fx_pnl = round(cost_value - cost_value_cny, 2)
            cost_value = round(cost_value_cny, 2)
        if current_price and current_price > 0:
            original_market_value = round(current_price * h["shares"], 2)
            market_value = round(original_market_value * fx_rate, 2)
            unrealized_pnl = (round(market_value - cost_value, 2) if cost_value_cny is not None
                              else round((original_market_value - original_cost_value) * fx_rate, 2))
            if h["cost_price"] > 0:
                pnl_pct = round((current_price - h["cost_price"]) / h["cost_price"] * 100, 2)

        result.append(HoldingResponse(
            stock_code=code,
            stock_name=h["stock_name"] or (q["stock_name"] if q else ""),
            market=market,
            currency=currency,
            shares=h["shares"],
            cost_price=h["cost_price"],
            current_price=current_price,
            fx_rate=fx_rate,
            fx_time=fx_info.get("time") or "",
            fx_source=fx_info.get("source") or "",
            price_change_pct=change_pct,
            unrealized_pnl=unrealized_pnl,
            pnl_pct=pnl_pct,
            original_cost_value=original_cost_value,
            original_market_value=original_market_value,
            cost_value=cost_value,
            market_value=market_value,
            fx_pnl=fx_pnl,
            sector=sector_map.get(code),
            broker=broker_display,
            div_per_share=h.get("div_per_share"),
            today_valid=quote_today_valid(market, q),
        ))

    return result


@router.get("/realized")
async def realized_pnl():
    """Per-stock 已实现盈亏 (含已清仓 + 部分减仓), 从 position_actions 计算.

    返回每只股票的 realized_pnl 以及 grand total. 已清仓股票 stock_name
    从 quote 缓存补 (holdings 行可能已删).
    """
    from database import get_db
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT DISTINCT stock_code FROM position_actions ORDER BY stock_code"
        )
        rows = await cursor.fetchall()
        codes = [r[0] for r in rows]
    finally:
        await db.close()

    holdings_map = {h["stock_code"]: h for h in await get_all_holdings()}
    from database import get_config
    from services.market_data import code_currency, code_fx
    resolve = await _broker_fee_resolver()
    fee_overrides = await get_config("fee_schedules")
    items: list[dict] = []
    total = 0.0
    total_carry = 0.0
    for code in codes:
        actions = await get_position_actions(code, limit=500)
        if not actions:
            continue
        # 账本按原币记(港股 HKD、美股 USD); 人民币口径每笔按自己的成交日汇率(fx_rate, 没记的按当前汇率),
        # 所以已实现里含本金的汇兑损益(fx_pnl 单列)。费用与看板同一口径(每笔券商 + fee_schedules 覆盖)。
        foreign = code_currency(code) != "CNY"
        fx = await asyncio.to_thread(code_fx, code) if foreign else 1.0
        state = await ledger_state(code, actions, (holdings_map.get(code) or {}).get("broker"),
                                   resolve=resolve, fee_overrides=fee_overrides, dilute=False,
                                   fx_now=fx if foreign else None)
        rp_native = float(state.get("realized_pnl") or 0)
        rp = float(state.get("realized_pnl_cny") or 0) if foreign else rp_native
        # carry = 不在当前浮动里的已实现 (已平仓段 + 分红). 当前持仓段的已实现已被
        # 综合成本法摊进浮动盈亏, 顶部总盈亏只能加 carry, 否则重复算。
        carry = float(state.get("realized_carry_cny") or 0) if foreign else float(state.get("realized_carry") or 0)
        total += rp
        total_carry += carry
        h = holdings_map.get(code) or {}
        name = h.get("stock_name") or ""
        # 已清仓股票 holdings 行可能已删 → 用 quote 缓存或 akshare 补名字
        if not name:
            try:
                name = await get_stock_name(code) or ""
            except Exception:
                name = ""
        items.append({
            "stock_code": code,
            "stock_name": name,
            "realized_pnl": rp,
            "realized_carry": round(carry, 2),
            "currency": code_currency(code), "realized_pnl_native": rp_native, "fx_rate": fx,
            "fx_pnl": float(state.get("realized_fx_pnl") or 0),
            "still_holding": (state.get("shares") or 0) > 0,
        })
    items.sort(key=lambda x: x["realized_pnl"])
    return {
        "items": items,
        "total_realized_pnl": round(total, 2),
        "total_realized_carry": round(total_carry, 2),
        "count": len(items),
    }


@router.get("/entry-review")
async def entry_review(force: int = 0):
    """买点回看: 每笔主动买入按买入前一日的状态分组(价格位置 / 量价形态 / 暴跌风险档), 统计之后 5/20 日的实际结果。"""
    from services.entry_review import build
    return await build(force=bool(force))


@router.get("/period-review")
async def period_review(period: str = ""):
    """期间复盘: period=YYYY 或 YYYY-MM(留空取最近有成交的年份)。交易与换手、费用、持有期分布、买点之后的结果。"""
    from services.period_review import build
    return await build(period)


@router.get("/risk")
async def portfolio_risk(force: int = 0):
    """组合风险: 下一个交易日 / 5 个交易日 95% 最坏亏损(元) + 各持仓贡献 + 回测突破率。"""
    from services.portfolio_risk import build
    return await build(force=bool(force))


@router.get("/entry-mirror/{stock_code}")
async def entry_mirror(stock_code: str):
    """买入前的镜子: 这只票现在的状态下, 你历史上同类买入之后的实际结果。"""
    from services.entry_review import mirror
    return await mirror(normalize_stock_code(stock_code).split(".")[-1])


@router.get("/trade-review")
async def trade_review():
    """A 股交易复盘报告 (纯客观, 不给建议): 用 position_actions 算每只的
    已实现/浮动/全周期盈亏 + 买卖次数(做T频率) + 持有天数, 再汇总胜率/盈亏榜/做T榜。"""
    from database import get_db
    from services.position_ledger import ACQUIRE, RELEASE
    from services.market_data import get_realtime_quotes

    db = await get_db()
    try:
        cursor = await db.execute("SELECT DISTINCT stock_code FROM position_actions ORDER BY stock_code")
        codes = [r[0] for r in await cursor.fetchall()]
    finally:
        await db.close()

    holdings_map = {h["stock_code"]: h for h in await get_all_holdings()}
    from database import get_config
    from services.market_data import code_currency as _code_cur
    resolve = await _broker_fee_resolver()
    fee_overrides = await get_config("fee_schedules")
    stats = []
    for code in codes:
        actions = await get_position_actions(code, limit=500)
        if not actions:
            continue
        state = await ledger_state(code, actions, (holdings_map.get(code) or {}).get("broker"),
                                   resolve=resolve, fee_overrides=fee_overrides, dilute=False)
        foreign = _code_cur(code) != "CNY"
        # 买卖次数按"决策"数而不是成交笔数: 一次委托分两笔成交(实测中国长城 200@34.93 +
        # 100@34.94, 同一分钟)会把做T频率凭空翻倍, 复盘就据此说人家"反复操作"
        from services.trade_fills import merge_fills
        _acts = []
        for a in actions:
            at = (a.get("action_type") or "").upper()
            k = "buy" if at in ACQUIRE else ("sell" if at in RELEASE else None)
            if not k or float(a.get("price") or 0) <= 0:
                continue
            _acts.append({"date": (a.get("trade_date") or "")[:10], "code": code, "kind": k,
                          "price": float(a["price"]), "shares": float(a.get("shares") or 0),
                          "time": a.get("trade_time"), "asset_class": "stock"})
        _decisions = merge_fills(_acts)
        n_buy = sum(1 for t in _decisions if t["kind"] == "buy")
        n_sell = sum(1 for t in _decisions if t["kind"] == "sell")
        name = (holdings_map.get(code) or {}).get("stock_name") or ""
        if not name:
            try:
                name = await get_stock_name(code) or code
            except Exception:
                name = code
        stats.append({
            "code": code, "name": name,
            # 港美股已实现直接用人民币口径(各笔成交日汇率), 浮动用人民币成本 —— 下面不再乘当前汇率
            "realized": round(float(state.get("realized_pnl_cny" if foreign else "realized_pnl") or 0), 2),
            "shares": float(state.get("shares") or 0),
            "cost_price": float(state.get("cost_price") or 0),
            "hold_days": int(state.get("weighted_days") or 0),
            "n_buy": n_buy, "n_sell": n_sell,
            "_cost_cny": float(state.get("cost_value_cny") or 0) if foreign else None,
        })

    # 浮动 (在持仓的): 实时价 - 成本
    held = [s for s in stats if s["shares"] > 0]
    quotes = await get_realtime_quotes([s["code"] for s in held]) if held else {}
    from services.market_data import code_fx as _code_fx
    for s in stats:
        floating = 0.0
        cost_cny = s.pop("_cost_cny", None)
        if s["shares"] > 0:
            price = (quotes.get(s["code"]) or {}).get("price") or 0
            if price:
                if cost_cny is not None:      # 港美股: 现市值(当前汇率) − 人民币成本(成交日汇率)
                    fx = await asyncio.to_thread(_code_fx, s["code"])
                    floating = price * s["shares"] * fx - cost_cny
                else:
                    floating = (price - s["cost_price"]) * s["shares"]
        s["floating"] = round(floating, 2)
        s["total_pnl"] = round(s["realized"] + floating, 2)

    # 场内ETF/场外基金(外部资产账本)也是交易, 并进统计: 胜率/做T/持有天数与个股同口径。
    # floating 用 lot 口径(=摊薄盈亏-周期内已实现), realized 用全量已实现, 两者相加=全周期真实盈亏,
    # 与个股'综合成本法 realized+浮动'同一约定。
    try:
        from api.assets_routes import list_assets as _list_assets
        from database import list_external_actions as _lea
        _ACQ, _REL = {"BUY", "ADD", "DEPOSIT"}, {"REDEEM", "WITHDRAW"}
        from datetime import date as _date
        for a in (await _list_assets()).get("assets") or []:
            if a.get("asset_type") != "FUND":
                continue
            acts = [x for x in await _lea(a["id"]) if (x.get("status") or "confirmed") == "confirmed"]
            n_buy = sum(1 for x in acts if (x.get("action_type") or "").upper() in _ACQ)
            n_sell = sum(1 for x in acts if (x.get("action_type") or "").upper() in _REL)
            if not (n_buy or n_sell):
                continue
            realized = float(a.get("realized_pnl") or 0)
            floating = round(float(a.get("pnl") or 0) - float(a.get("cycle_realized") or 0), 2)
            shares = float(a.get("shares") or 0)
            dcost = a.get("diluted_cost")
            # 持有天数: 最早一笔未平买入至今
            hold_days = 0
            if shares > 0:
                buy_dates = sorted(str(x.get("trade_date") or x.get("created_at") or "")[:10]
                                   for x in acts if (x.get("action_type") or "").upper() in _ACQ)
                if buy_dates and buy_dates[0]:
                    try:
                        hold_days = (_date.today() - _date.fromisoformat(buy_dates[0])).days
                    except ValueError:
                        pass
            stats.append({
                "code": str(a.get("code") or ""), "name": a.get("name") or "",
                "realized": round(realized, 2), "shares": shares,
                "cost_price": round(float(dcost) / shares, 4) if dcost and shares > 0 else 0,
                "hold_days": hold_days, "n_buy": n_buy, "n_sell": n_sell,
                "floating": floating, "total_pnl": round(realized + floating, 2),
                "asset_class": "基金/ETF",
            })
    except Exception as e:
        print(f"[trade-review] fund stats merge failed: {e}")

    n = len(stats)
    n_win = sum(1 for s in stats if s["total_pnl"] > 0)
    n_loss = sum(1 for s in stats if s["total_pnl"] < 0)
    by_real = sorted(stats, key=lambda s: s["realized"])
    best = [{"name": s["name"], "realized": s["realized"]} for s in reversed(by_real[-3:]) if s["realized"] > 0]
    worst = [{"name": s["name"], "realized": s["realized"]} for s in by_real[:3] if s["realized"] < 0]
    active = sorted([s for s in stats if s["n_sell"] > 0], key=lambda s: -(s["n_buy"] + s["n_sell"]))[:5]
    active_t = [{"name": s["name"], "n_buy": s["n_buy"], "n_sell": s["n_sell"], "realized": s["realized"]} for s in active]
    held_days = [s["hold_days"] for s in stats if s["shares"] > 0 and s["hold_days"]]
    avg_hold = round(sum(held_days) / len(held_days)) if held_days else 0

    obs = []
    if n:
        obs.append(f"交易过 {n} 只 · {n_win} 赚 {n_loss} 亏 · 胜率 {round(n_win / n * 100)}%")
    if active_t:
        a0 = active_t[0]
        tone = "净赚" if a0["realized"] >= 0 else "净亏"
        obs.append(f"做T最频繁: {a0['name']} ({a0['n_buy']}买{a0['n_sell']}卖), 这只{tone} {abs(a0['realized']):.0f}")
    losers_active = [a for a in active_t if a["realized"] < 0]
    if active_t:
        winners_active = len(active_t) - len(losers_active)
        obs.append(f"做T(反复买卖)的票里 {len(losers_active)} 只净亏、{winners_active} 只净赚")
    if avg_hold and avg_hold <= 15:
        obs.append(f"当前持仓平均才拿 {avg_hold} 天 — 偏短线")

    return {
        "overview": {
            "n_stocks": n, "n_win": n_win, "n_loss": n_loss,
            "win_rate": round(n_win / n, 3) if n else 0,
            "total_realized": round(sum(s["realized"] for s in stats), 2),
            "avg_hold_days": avg_hold,
        },
        "best": best, "worst": worst, "active_t": active_t,
        "observations": obs,
        "stats": stats,  # per-stock 全量 (held=shares>0 / closed): AI 复盘要区分死扛 vs 已止损
    }


@router.get("/trade-journal")
async def trade_journal(limit: int = 80):
    """逐笔交易复盘: 每笔买/卖对照现价, 标命中(买便宜了/卖高了)。
    买入命中 = 现价 > 买入价 (这笔买在低位); 卖出命中 = 现价 < 卖出价 (卖完躲过下跌)。"""
    from database import get_db
    from services.position_ledger import ACQUIRE, RELEASE
    from services.market_data import get_realtime_quotes

    db = await get_db()
    try:
        cursor = await db.execute("SELECT DISTINCT stock_code FROM position_actions")
        codes = [r[0] for r in await cursor.fetchall()]
    finally:
        await db.close()

    holdings_map = {h["stock_code"]: h for h in await get_all_holdings()}
    quotes = await get_realtime_quotes(codes) if codes else {}
    name_cache = {}
    trades = []
    for code in codes:
        cur = (quotes.get(code) or {}).get("price") or 0
        if not cur:
            continue
        name = (holdings_map.get(code) or {}).get("stock_name") or name_cache.get(code)
        if not name:
            try:
                name = await get_stock_name(code) or code
            except Exception:
                name = code
            name_cache[code] = name
        _acts = await get_position_actions(code, limit=500)
        # 港美股拆合股: 拆分前的成交价÷比例、股数×比例, 与现价同标度(否则 1 拆 4 前的买入显示 -75%)
        from services.position_ledger import split_ratio
        _splits = [((x.get("trade_date") or "")[:10], split_ratio(x)) for x in _acts
                   if (x.get("action_type") or "").upper() == "SPLIT" and split_ratio(x) > 0]
        for a in _acts:
            t = (a.get("action_type") or "").upper()
            kind = "buy" if t in ACQUIRE else ("sell" if t in RELEASE else None)
            price = float(a.get("price") or 0)
            if not kind or price <= 0:
                continue
            fac = 1.0
            for sd, sf in _splits:
                if (a.get("trade_date") or "")[:10] < sd:
                    fac *= sf
            price /= fac
            pct = round((cur - price) / price * 100, 2)   # 买/卖后股价至今涨跌
            hit = (cur > price) if kind == "buy" else (cur < price)
            trades.append({
                "date": (a.get("trade_date") or "")[:10], "code": code, "name": name,
                "kind": kind, "price": round(price, 3), "shares": float(a.get("shares") or 0) * fac,
                "current": round(cur, 3), "pct": pct, "hit": hit, "asset_class": "stock",
                "time": (a.get("trade_time") or None),   # 合并分笔成交要用它判"是不是连着的"
            })

    # ---- 基金/ETF 交易 (external_asset_actions): 场内ETF 当个股看, 场外基金当定投看 ----
    from database import list_external_assets, list_external_actions
    from services.external_assets import get_fund_quote, _is_onchain_etf
    for a in await list_external_assets():
        if a.get("asset_type") != "FUND":
            continue
        fcode = str(a.get("code") or "")
        fname = a.get("name") or fcode
        cls = "etf" if _is_onchain_etf(fcode) else "fund"   # 场内ETF / 场外基金
        try:
            fq = await get_fund_quote(fcode)
        except Exception:
            fq = None
        fcur = float((fq or {}).get("nav") or (fq or {}).get("est_nav") or 0)
        acts = [x for x in await list_external_actions(a["id"])
                if (x.get("status") or "confirmed") == "confirmed"]
        # 份额拆分调整: 每笔成交按其后所有拆分 价格÷F/份额×F, 与现价同标度 ——
        # 否则拆分前买入对现价会算出 -70% 假回撤喂给 AI 复盘, 轮次份额也对不上
        fsplits = [(str(x.get("trade_date") or "")[:10], float(x.get("shares") or 0))
                   for x in acts if (x.get("action_type") or "").upper() == "SPLIT"
                   and float(x.get("shares") or 0) > 0]

        def _split_factor_after(d: str) -> float:
            f = 1.0
            for sd, sf in fsplits:
                if d < sd:
                    f *= sf
            return f

        for act in acts:
            at = (act.get("action_type") or "").upper()
            kind = "buy" if at in ("BUY", "ADD") else ("sell" if at == "REDEEM" else None)
            price = float(act.get("unit_price") or 0)
            if not kind or price <= 0:
                continue
            d = (act.get("trade_date") or "")[:10]
            fac = _split_factor_after(d)
            price = price / fac
            shares = abs(float(act.get("shares") or 0)) * fac
            pct = round((fcur - price) / price * 100, 2) if fcur else None
            hit = ((fcur > price) if kind == "buy" else (fcur < price)) if fcur else None
            trades.append({
                "date": d, "code": fcode, "name": fname,
                "kind": kind, "price": round(price, 4), "shares": shares,
                "current": round(fcur, 4) if fcur else None, "pct": pct, "hit": hit,
                "asset_class": cls, "amount": round(float(act.get("amount") or 0), 2),
            })

    # 同一次决策的分笔成交合成一笔(均价×总量)。不合的话, 一次委托成交两笔在复盘里就是
    # 两次决策 —— 实测被点评成"一次决策被拆成两下手", 而且会把"反复补仓"的计数顶上去。
    from services.trade_fills import merge_fills
    trades = merge_fills(trades)
    trades.sort(key=lambda x: x["date"], reverse=True)
    # 命中率统计保持 A 股口径 (基金定投不适用"买在低位"这套), 只统计个股
    stock_trades = [t for t in trades if t.get("asset_class") == "stock"]
    buys = [t for t in stock_trades if t["kind"] == "buy"]
    sells = [t for t in stock_trades if t["kind"] == "sell"]
    return {
        "trades": trades[:limit],
        "buy_count": len(buys),
        "buy_hit": sum(1 for t in buys if t["hit"]),
        "buy_hit_rate": round(sum(1 for t in buys if t["hit"]) / len(buys), 3) if buys else 0,
        "sell_count": len(sells),
        "sell_hit": sum(1 for t in sells if t["hit"]),
        "sell_hit_rate": round(sum(1 for t in sells if t["hit"]) / len(sells), 3) if sells else 0,
        "total": len(trades),
    }


_ai_review_cache: dict = {}
_AI_REVIEW_TTL = 1800  # 30min, LLM 调用贵


def _handbook_prompt() -> str:
    """本机接了交易纪律手册时, 给复盘提示词的对照清单; 没接返回空串, 用提示词里的内置原则。"""
    try:
        from services import trade_handbook
        text = trade_handbook.digest_text(40)
    except Exception:
        return ""
    if not text:
        return ""
    return ("【交易纪律手册对照】下面是一本短线交易纪律手册里多篇文章反复强调的规则(格式: 规则标题——做法)。"
            "从中挑出与他这段交易直接相关的 3-6 条, 写进 binchuan 数组: principle 字段原样照抄规则标题, "
            "verdict 填契合或违背, detail 用他的真实数据对照。只挑他的交易里确有对应行为的规则; "
            "手册以短线题材打法为背景, 对照的是背后的纪律(计划、止损、仓位、情绪), 对基金定投与长线持仓只取适用的部分。"
            "不点名出处。\n" + text + "\n")


def _attach_handbook_source(items: list) -> list:
    """binchuan 每条若对上手册规则标题, 附上出处篇数与年份, 前端显示「N 篇 · 年份」。"""
    try:
        from services import trade_handbook
    except Exception:
        return items
    for b in items:
        if isinstance(b, dict):
            r = trade_handbook.lookup(b.get("principle", ""))
            if r:
                b["source"] = {"articles": r["n_articles"], "span": r["span"], "chapter": r["chapter"]}
    return items


def _parse_llm_json(raw):
    import json, re
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(json)?", "", txt).strip()
        if txt.endswith("```"):
            txt = txt[:-3].strip()
    try:
        return json.loads(txt)
    except Exception:
        pass
    # 截断救援: narrative/字段被 max_tokens 切断时, 试着补齐闭合符再解析
    for tail in ['"}', '"]}', '"}]}', '}', ']}', '"}}', '"]}}']:
        try:
            return json.loads(txt + tail)
        except Exception:
            continue
    # 仍失败: 正则尽量抠出已完整的字段, 绝不把原始 JSON 当 narrative 倒出来
    out = {"summary": "", "good": [], "discipline": [], "binchuan": [], "narrative": ""}
    m = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)"', txt)
    if m:
        out["summary"] = m.group(1)
    return out


@router.get("/trade-review-ai")
async def trade_review_ai(period: str = "all", force: int = 0):
    """LLM 交易纪律复盘。period: all(全周期总览) / day(当日) / week(本周) / month(本月)。
    纯客观举证, 严禁任何未来买卖建议。"""
    import time, asyncio, json, datetime as _dt
    from services import llm_client

    period = period if period in ("all", "day", "week", "month") else "all"
    ck = f"trade_review_ai_{period}"
    if not force:
        c = _ai_review_cache.get(ck)
        if c and time.time() - c[1] < _AI_REVIEW_TTL:
            return c[0]

    # ---- 日/周/月: 只复盘该时间窗内实际发生的买卖动作 ----
    if period != "all":
        journal = await trade_journal(limit=1000)
        trades_all = journal.get("trades", [])
        today = (_dt.datetime.utcnow() + _dt.timedelta(hours=8)).date()
        if period == "day":
            dates = [t["date"] for t in trades_all if t["date"]]
            anchor = max(dates) if dates else today.isoformat()
            start, label, win = anchor, f"{anchor} 当日", lambda t: t["date"] == anchor
        elif period == "week":
            monday = (today - _dt.timedelta(days=today.weekday())).isoformat()
            start, label, win = monday, f"本周({monday}起)", lambda t: t["date"] and t["date"] >= monday
        else:  # month
            first = today.replace(day=1).isoformat()
            start, label, win = first, f"本月({first}起)", lambda t: t["date"] and t["date"] >= first
        ptrades = sorted([t for t in trades_all if win(t)], key=lambda x: x["date"])
        if not ptrades:
            result = {"period": period, "period_label": label, "empty": True,
                      "summary": f"{label}没有交易记录", "good": [], "discipline": [],
                      "binchuan": [], "narrative": "", "generated_at": time.time()}
            _ai_review_cache[ck] = (result, time.time())
            return result
        nb = sum(1 for t in ptrades if t["kind"] == "buy")
        ns = sum(1 for t in ptrades if t["kind"] == "sell")
        _cls_tag = {"stock": "个股", "etf": "场内ETF", "fund": "场外基金"}
        lines = [f"{label} 共 {len(ptrades)} 笔: {nb} 买 {ns} 卖", ""]
        for t in ptrades:
            kd = "买" if t["kind"] == "buy" else "卖"
            tag = _cls_tag.get(t.get("asset_class", "stock"), "个股")
            sh = t.get("shares") or 0
            sh_s = f"{sh:.0f}" if sh == int(sh) else f"{sh:.2f}"
            # '至今%'是标的从该笔成交价到现价的涨跌(择时参考), 不是用户收益; 买卖分别标注语义, 防被当成赚了多少
            if t.get("current") and t.get("pct") is not None:
                if t["kind"] == "buy":
                    tail = f" (现价{t['current']}, 成交后该标的至今{t['pct']:+.1f}%·仅择时参考非你的收益)"
                else:
                    tail = f" (现价{t['current']}, 卖出后该标的至今{t['pct']:+.1f}%·正=卖飞少赚/负=躲过下跌)"
            else:
                tail = ""
            amt = f" 约¥{t['amount']:.0f}" if t.get("amount") else ""
            # 分笔成交已合成一笔: 明说它是一次决策, 否则模型看见两行就点评"拆单/两次下手"
            from services.trade_fills import fills_note
            fn = fills_note(t)
            fn = f" [{fn}, 已按一次决策合并]" if fn else ""
            lines.append(f"  [{tag}] {t['date']} {kd} {t['name']} @{t['price']}×{sh_s}{amt}{fn}{tail}")
        # 补每只标的的"真实盈亏"(已实现+浮盈, 来自综合成本法账本), 让 LLM 报收益时有准数, 而不是误用'至今%'
        try:
            _rv = await trade_review()
            _smap = {s.get("name"): s for s in (_rv.get("stats") or [])}
            _traded = []
            for nm in dict.fromkeys(t["name"] for t in ptrades):   # 去重保序
                s = _smap.get(nm)
                if not s:
                    continue
                if (s.get("shares") or 0) > 0:
                    _traded.append(f"  {nm}: 持仓中, 已落袋(realized){s.get('realized', 0):+.0f}元 + 当前浮盈{s.get('floating', 0):+.0f}元")
                else:
                    _traded.append(f"  {nm}: 已清仓, 实际落袋(realized){s.get('realized', 0):+.0f}元")
            if _traded:
                lines += ["", "【这些标的你的真实盈亏——报收益只看这里, 不是上面的'至今%'】"] + _traded
        except Exception:
            pass
        # 当天的同源结构(穿透后按行业归): 复盘"我这两笔其实是在动同一块风险吗"要靠它。
        # 必须按 as_of 回看 —— 当下的敞口里已经没有那天清掉的票了(实测 8-25 清掉黄金+山金后,
        # 现在的穿透里那块 39% 的贵金属一点痕迹都没有)。
        if period == "day":
            try:
                from services.exposure import look_through
                _ex = await look_through(as_of=anchor)
                _inds = [g for g in (_ex.get("industries") or [])
                         if g.get("pct", 0) >= 10 and not str(g["industry"]).startswith("海外")
                         and g["industry"] != "未知行业"][:4] if not _ex.get("error") else []
                if _inds:
                    lines += ["", f"【{anchor} 当天的同源结构(基金拆到季报前十大, 再按行业归并)】"]
                    for g in _inds:
                        who = "、".join(h.get("name", "") for h in (g.get("holders") or [])[:5])
                        lines.append(f"  {g['industry']}: 占总资产 {g['pct']:.1f}% —— {who}")
                    lines.append("  (口径: 只穿透到季报前十大, 占基金净值约 25%~50%, 所以是下限; "
                                 "季报与行业表用的是现在这一份)")
            except Exception:
                pass
        # 当日复盘 + 复盘的就是今天的交易 → 注入今日市场画像, 对照"操作 vs 今天市场奖励的风格/主线"
        market_ctx = ""
        if period == "day" and anchor == today.isoformat():
            try:
                from services.market_review import scan_strong_stocks
                mr = await asyncio.to_thread(scan_strong_stocks)
                if "error" not in mr:
                    inds = "、".join(f"{b['行业']}({b['上榜数']})" for b in mr.get("板块扎堆", [])[:5])
                    cons = "、".join(b["概念"] for b in mr.get("概念扎堆", [])[:6])
                    sty = mr.get("风格", {})
                    small = sty.get("小盘(<50亿)占比%") or 0
                    style_tag = "小盘高换手/题材投机" if small > 40 else "中大盘赛道/趋势"
                    market_ctx = (f"\n\n【今日市场画像(对照你今天操作合不合市场风格, 客观非建议)】\n"
                                  f"涨停{mr.get('涨停数')}家、大涨(≥5%){mr.get('大涨数(≥5%)')}家; "
                                  f"板块扎堆: {inds}; 概念主线: {cons}; "
                                  f"强势股均换手{sty.get('强势股均换手%')}%、小盘占比{small}%/大盘{sty.get('大盘(>500亿)占比%')}% → {style_tag}风格。")
            except Exception:
                pass
        data_block = "\n".join(lines) + market_ctx
        system_prompt = (
            f"你是交易复盘教练。这是用户【{label}】这个时间窗内实际发生的买卖动作, 复盘他这一段的交易节奏和纪律。\n"
            "每笔前面标了资产类型, 不同类型用不同标准评, 别一套尺子量到底:\n"
            "  · [个股]/[场内ETF]: 可做T, 看有没有追高(越买越高)、同一标的反复买卖(频繁做T)、追涨杀跌、情绪化。\n"
            "  · [场外基金]: T+1 净值成交, 不能做T。小额规律买入是【定投】=策略, 不是追高/情绪化, 别拿做T那套骂它; "
            "    它该看的是: 定投有没有乱中断、是否在高位还大额追加、有没有恐慌赎回/追涨赎回。净值滞后, 别用单日表现判对错。\n"
            "【同源结构】给了【当天的同源结构】时: 它是把基金拆到季报前十大再按行业归并算出来的真实敞口, 不是按名字猜的板块。如果当天的买卖动作正好落在同一块结构里(比如同时清掉的两只票其实同属一块四成的敞口, 或者卖一只买一只但两边穿透后是同一条线), 客观点出来 —— 这是'分散了没有'的事实陈述, 不是让他怎么做。没给这一块时不要凭名字自己编。\n"
            "【口径·分笔成交】同一天同向、价格几乎一样又挨着的成交, 已经按一次决策合并成一行(标了'分N笔成交'的就是), "
            "价格是成交均价。那是一次委托拆出来的多笔成交(或分两次录入), 属于记录方式不是交易行为 —— "
            "评纪律时当**一笔**看, 不要说成'拆单/分两次下手/反复操作'。\n"
            "【关键·'至今X%'不是你的收益】'至今X%'是该标的从你成交价涨/跌到现价的幅度(只反映择时, 不反映你赚没赚)。"
            "你卖出后它再涨多少跟你无关——可能你早已亏着卖出, 它后来才大涨。报某只'给你赚了多少/收益X%'时, 一律用下方【真实盈亏】块的 realized(已落袋)+浮盈, "
            "严禁把'至今+X%'说成'这只给你赚了X%'。基金净值滞后, 更别用至今%下结论。\n"
            "客观、像老友点评; 该夸的夸(节奏克制/卖点干脆/定投坚持)该点的点(追高/频繁/恐慌操作)。\n"
            "可用进阶交易原则(不点名出处): 买前估空间、卖点纪律、克制贪念、别接最后一棒; "
            "资金形态与打法匹配——高波动/高风险打法(做T/短线/题材)用固定资金(每次投入固定、盈利移出战场, 输赢不改变下次投入), "
            "复利滚仓只配低回撤系统; 高风险打法越赢越加码属资金形态错配。\n"
            "另一组是概率思维(不点名出处): 单笔输赢只是系统的正常样本, 复盘评的是'这笔是既定打法内的动作, 还是打法外的冲动单', 而非单笔对错; "
            "一致性看整段——同类场景是否同样处理, 连续亏损后打法有没有变形(报复性交易/突然放大金额/该出手时不敢动); "
            "恐慌卖出或拿不住, 多半说明下单时没有预先接受这笔的风险(金额大到亏不起, 或压根没想过会亏); "
            "要求每笔都对是最普遍的心态漏洞——优势只在一串交易上兑现, 把自尊绑在单笔上是变形的起点。这组对照也写进 binchuan 数组。\n"
            + _handbook_prompt() +
            "【硬规则】严禁任何未来操作指令(该买/该卖/加减仓/止损位/目标价/现在适合), 只复盘已发生, 不编造数字。\n"
            "JSON 输出: {\"summary\":\"一句话点评这段\", \"good\":[\"做对的(用数据)\"], "
            "\"discipline\":[{\"problem\":\"问题\",\"evidence\":\"数据举证\",\"why\":\"什么习惯\"}], "
            "\"binchuan\":[{\"principle\":\"对照的交易原则\",\"verdict\":\"契合/违背\",\"detail\":\"对照\"}], "
            "\"market_fit\":\"你今天操作与今日市场风格/主线的客观对照(无市场画像时留空)\", "
            "\"narrative\":\"1-2段复盘正文\"}。只输出 JSON。"
        )
        if market_ctx:
            system_prompt += ("附了【今日市场画像】时, 客观对照'他今天买/卖的方向 vs 今天市场在奖励的风格与主线板块'是否合拍"
                              "(如市场奖励赛道趋势他却追小盘妖股, 或他买的正好在今日主线上), 写进 market_fit 字段; 这是客观对照不是操作建议。")
        user_prompt = f"复盘我{label}的交易:\n\n{data_block}"
        try:
            raw = await asyncio.to_thread(llm_client.call_claude, user_prompt, system_prompt, "claude-opus-5-5", 1800)
        except Exception as e:
            return {"period": period, "period_label": label, "error": str(e), "summary": "", "narrative": ""}
        parsed = _parse_llm_json(raw)
        result = {
            "period": period, "period_label": label, "empty": False,
            "summary": parsed.get("summary", ""),
            "good": parsed.get("good", []) if isinstance(parsed.get("good"), list) else [],
            "discipline": parsed.get("discipline", []) if isinstance(parsed.get("discipline"), list) else [],
            "binchuan": _attach_handbook_source(parsed.get("binchuan", []) if isinstance(parsed.get("binchuan"), list) else []),
            "market_fit": parsed.get("market_fit", "") if isinstance(parsed.get("market_fit"), str) else "",
            "narrative": parsed.get("narrative", ""),
            "n_buy": nb, "n_sell": ns, "n_trades": len(ptrades),
            "generated_at": time.time(),
        }
        _ai_review_cache[ck] = (result, time.time())
        return result

    # ---- all: 全周期总览 (完整纪律复盘) ----

    review = await trade_review()
    journal = await trade_journal(limit=400)
    o = review.get("overview") or {}
    stats = review.get("stats") or []
    if not o.get("n_stocks"):
        return {"narrative": "", "discipline": [], "summary": "", "generated_at": None}

    held = [s for s in stats if s["shares"] > 0]      # 还拿着的
    closed = [s for s in stats if s["shares"] <= 0]   # 已清仓(割了/卖了)
    held_names = {s["name"] for s in held}
    # 每只持仓真实总盈亏(浮动+已实现): 这才是判赚亏的唯一标准, 不是拿单笔买入价对现价的快照
    for s in held:
        s["total_now"] = round(s.get("floating", 0) + s.get("realized", 0), 1)
    held_win = [s for s in held if s["total_now"] > 0]    # 当前在赚的持仓(追高追对了也算)
    held_loss = [s for s in held if s["total_now"] < 0]   # 当前真亏的持仓(才轮得到说追高/套牢)
    loss_held_names = {s["name"] for s in held_loss}

    closed_win = [s for s in closed if s["realized"] > 0]
    closed_loss = [s for s in closed if s["realized"] < 0]
    closed_loss_sorted = sorted(closed_loss, key=lambda s: s["realized"])

    cur_by_code = {t["code"]: t["current"] for t in journal["trades"]}
    code_by_name = {s["name"]: s["code"] for s in stats}

    # 按"持仓轮次"切分每只票的买入: 期间卖到 0 即上一轮结束、新建仓算新一轮。
    # 只有当前未平那轮的买入才算"还套着"; 卖掉的旧仓买入不能再当套牢/加码(否则会把
    # '买→卖→后来重新买'误判成'越跌越加码',如华友钴业 @9.41买完已@9.11卖掉, @7.88是新仓)。
    def _buy_rounds(code):
        ts = sorted([t for t in journal["trades"] if t["code"] == code],
                    key=lambda x: (x["date"], 0 if x["kind"] == "buy" else 1))
        rounds, cur, bal = [], [], 0.0
        for t in ts:
            if t["kind"] == "buy":
                bal += t["shares"]; cur.append(t)
            else:
                bal -= t["shares"]
                if bal <= 1e-6:
                    if cur:
                        rounds.append(cur)
                    cur, bal = [], 0.0
        if cur:
            rounds.append(cur)
        return rounds

    # 当前真亏持仓: 取其"开放那一轮"的买入 (held_loss 一定还持有 → 最后一轮是开放的)
    cur_round_buys = {s["name"]: (_buy_rounds(s["code"])[-1] if _buy_rounds(s["code"]) else [])
                      for s in held_loss}
    # "套着的买入": 只取当前轮里现价低于买价的
    held_buys_under = sorted(
        [t for buys in cur_round_buys.values() for t in buys
         if t.get("current") and t.get("price") and t["current"] < t["price"]],
        key=lambda x: x["pct"])[:8]
    # 当前轮内 ≥3 笔买入才算反复补仓
    repeat_buys = {n: sorted(buys, key=lambda x: x["date"])
                   for n, buys in cur_round_buys.items() if len(buys) >= 3}

    # (b) 已清仓票"卷入周期"(首次买入→末次卖出): 看赚的拿多久 vs 亏的拿多久
    def _closed_span(code):
        ts = [t for t in journal["trades"] if t["code"] == code and t["date"]]
        bd = [t["date"] for t in ts if t["kind"] == "buy"]
        sd = [t["date"] for t in ts if t["kind"] == "sell"]
        if not bd or not sd:
            return None
        try:
            return max(0, (_dt.date.fromisoformat(max(sd)) - _dt.date.fromisoformat(min(bd))).days)
        except Exception:
            return None
    cw_spans = [x for x in (_closed_span(s["code"]) for s in closed_win) if x is not None]
    cl_spans = [x for x in (_closed_span(s["code"]) for s in closed_loss) if x is not None]
    avg_cw = round(sum(cw_spans) / len(cw_spans)) if cw_spans else None
    avg_cl = round(sum(cl_spans) / len(cl_spans)) if cl_spans else None

    # (c) 越跌越加码: 同股【同一持仓轮次内】多次买入价格下行但金额上行 = martingale。
    # 只看最终亏钱的票(当前真亏持仓 + 已清仓亏的); 按轮次评估, 不把跨轮的买→卖→再买当加码。
    loser_names = loss_held_names | {s["name"] for s in closed_loss}
    loser_codes = {code_by_name[n] for n in loser_names if n in code_by_name}
    escalation = []
    for code in loser_codes:
        for ts in _buy_rounds(code):              # 逐轮看, 取第一个构成加码的轮
            if len(ts) < 3:
                continue
            ts = sorted(ts, key=lambda x: x["date"])
            amts = [t["price"] * t["shares"] for t in ts]
            falling = ts[-1]["price"] < ts[0]["price"]
            growing = amts[-1] > amts[0] * 1.2
            nm = ts[0]["name"]
            seq = " → ".join(f"@{t['price']}×{t['shares']:g}={round(t['price']*t['shares'])}" for t in ts)
            flag = " [越跌越加码!]" if (falling and growing) else (" [越买越高]" if ts[-1]["price"] > ts[0]["price"] else "")
            escalation.append({"name": nm, "seq": seq, "flag": flag, "martingale": falling and growing})
            break

    # (d) 板块集中度(仍持有, 按市值)
    sector_val: dict = {}
    sector_names: dict = {}
    held_total = 0.0
    for s in held:
        val = (cur_by_code.get(s["code"]) or 0) * s["shares"]
        held_total += val
        try:
            sec = await get_stock_sector_detail(s["code"]) or "其他"  # 二级: 小金属/基本金属/贵金属…
        except Exception:
            sec = "其他"
        sector_val[sec] = sector_val.get(sec, 0) + val
        sector_names.setdefault(sec, []).append(s["name"])

    lines = [
        f"总览: 交易过 {o['n_stocks']} 只, 已实现合计 {o['total_realized']:.0f}, 当前持仓平均持有 {o['avg_hold_days']} 天",
        f"卖出命中率 {round(journal['sell_hit_rate']*100)}% ({journal['sell_hit']}/{journal['sell_count']} 笔卖完股价确实跌了) — 卖点把握",
        "",
        f"【仍持有 {len(held)} 只 — 以真实总盈亏(浮动+已实现)判赚亏, 不看单笔买入价对现价的快照】:",
    ]
    for s in held:
        tag = "✅赚" if s["total_now"] > 0 else ("❌亏" if s["total_now"] < 0 else "持平")
        lines.append(f"  {s['name']}: {tag} 总{s['total_now']:+.0f}(浮动{s.get('floating',0):+.0f}+已实现{s['realized']:+.0f}), "
                     f"持{s['shares']:.0f}股, {s['n_buy']}买{s['n_sell']}卖")
    if held_win:
        lines.append("  注: " + "/".join(s["name"] for s in held_win) + " 当前在赚 — 哪怕当初追高买的, 趋势走对了就是对的, 不许当追高错来骂")
    if held_buys_under:
        lines.append("  当前真亏持仓里套着的买入: " + "; ".join(
            f"{t['name']}@{t['price']}(现{t['current']},{t['pct']:+.1f}%)" for t in held_buys_under))
    for n, ts in list(repeat_buys.items())[:6]:
        seq = " → ".join(f"@{t['price']}" for t in ts)
        trend = "越买越高(追)" if ts[-1]["price"] > ts[0]["price"] else "越买越低(补)"
        lines.append(f"  {n} 多次买入: {seq} [{trend}]")
    lines += [
        "",
        f"【已清仓 {len(closed)} 只】(这些已经卖掉离场了, 亏的是已割肉止损, 不许说还在死扛/装死):",
        "  赚着出的: " + ("; ".join(f"{s['name']}+{s['realized']:.0f}" for s in sorted(closed_win, key=lambda x:-x['realized'])) or "无"),
        "  亏着割的: " + ("; ".join(f"{s['name']}{s['realized']:.0f}({s['n_buy']}买{s['n_sell']}卖)" for s in closed_loss_sorted) or "无"),
    ]
    if avg_cw is not None and avg_cl is not None:
        lines.append(f"  持有周期(首次买入→清仓): 赚钱的票平均 {avg_cw} 天清掉, 亏钱的票平均 {avg_cl} 天才割"
                     + (" — 亏的拿得比赚的久(让亏损奔跑/截断利润)" if avg_cl > avg_cw else ""))

    multi = [e for e in escalation if e["flag"]]
    if multi:
        lines += ["", "【同股多次买入·加码轨迹】(看每笔金额是否越亏越大):"]
        for e in multi[:6]:
            lines.append(f"  {e['name']}: {e['seq']}{e['flag']}")

    if sector_val and held_total > 0:
        top = sorted(sector_val.items(), key=lambda x: -x[1])
        lines += ["", "【持仓板块集中度·按市值】:"]
        lines.append("  " + "; ".join(
            f"{sec} {round(v/held_total*100)}%({'/'.join(sector_names[sec])})" for sec, v in top))

    # ---- 基金/ETF 交易聚合 (场外基金按定投评, 场内ETF按个股评; 不逐笔列 225 条定投) ----
    fund_trades = [t for t in journal["trades"] if t.get("asset_class") in ("fund", "etf")]
    fund_lines = []
    if fund_trades:
        grouped: dict = {}
        for t in fund_trades:
            grouped.setdefault((t["name"], t["asset_class"]), []).append(t)
        for (nm, cls), ts in sorted(grouped.items()):
            bs = [t for t in ts if t["kind"] == "buy"]
            ss = [t for t in ts if t["kind"] == "sell"]
            invested = sum((t.get("amount") or t["price"] * t["shares"]) for t in bs)
            redeemed = sum((t.get("amount") or t["price"] * t["shares"]) for t in ss)
            sh_buy = sum(t["shares"] for t in bs)
            avg_cost = (sum(t["price"] * t["shares"] for t in bs) / sh_buy) if sh_buy else 0
            cur = next((t["current"] for t in ts if t.get("current")), None)
            dts = sorted(t["date"] for t in ts if t["date"])
            small = sum(1 for t in bs if (t.get("amount") or 0) and t["amount"] <= 200)
            dca = " [多笔小额=定投]" if small >= 3 else ""
            label = "场内ETF" if cls == "etf" else "场外基金"
            ln = f"  [{label}] {nm}: {len(bs)}买{len(ss)}赎, 投入约¥{invested:.0f}"
            if redeemed:
                ln += f", 赎回约¥{redeemed:.0f}"
            if avg_cost and cur:
                ln += f", 均成本{avg_cost:.3f}→现价{cur:.3f}({(cur/avg_cost-1)*100:+.1f}%)"
            if dts:
                ln += f", {dts[0]}起"
            fund_lines.append(ln + dca)
    if fund_lines:
        lines += ["", "【基金/ETF 交易】(下面这些不是个股, 按各自逻辑评):"] + fund_lines

    # 净值口径(TWR, 出入金已剥离): 全周期定性落在真实收益率上, 而不只凭流水统计
    try:
        from services.portfolio_curve import build_curve
        cv = await build_curve(250)
        cm = cv.get("metrics") or {}
        if cm:
            lines += ["", "【组合净值口径(TWR·时间加权, 出入金已剥离, 与基金净值同口径)】",
                      f"  自{cm.get('起点')}以来: 区间收益 {cm.get('区间收益%')}%, 最大回撤 {cm.get('最大回撤%')}%, "
                      f"同期沪深300 {cm.get('基准收益%')}%, 超额 {cm.get('超额%')}%。"
                      "定性'整体做得怎么样/跑没跑赢大盘'以这组数为准(它剥离了出入金干扰)。"]
    except Exception:
        pass

    data_block = "\n".join(lines)
    _fund_rule = (
        "\n【基金/ETF 评判另一套尺子】数据末尾的'基金/ETF 交易'不是个股, 严禁套用上面个股的追高/做T/越跌加码那套:\n"
        "  · [场外基金]: T+1 净值成交, 根本不能做T。'多笔小额=定投'是纪律性策略, 越跌越买/逢高也买都是定投正常机制, 不是情绪化追高; "
        "    要评就评: 定投有没有乱中断、有没有在明显高位还大额一次性追加、有没有恐慌割在地板/追涨赎回。\n"
        "  · [场内ETF]: 可做T, 跟个股一个标准(追高/频繁做T 可点)。\n"
        "  对基金的肯定也要给(坚持定投/分批摊低成本/止盈干脆); 没有基金交易就忽略这段。\n"
        if fund_lines else ""
    )
    system_prompt = (
        "你是交易复盘教练。基于用户真实的 A 股交易流水, 复盘他的交易纪律, 像一面镜子照清楚他的习惯——"
        "该夸的夸、该点的点, 要平衡客观, 不是单纯挑刺骂人。\n"
        "【最重要·别冤枉他·两条铁律】\n"
        "(1) 仍持有的票, 赚亏只看'真实总盈亏(浮动+已实现)'。当前在赚的持仓(标✅赚), 哪怕当初追高买的、"
        "买入价比某天现价高过, 都算他做对了(追高 + 趋势走对 = 成功), 绝对不许拿单笔买入价对现价的快照说他'追高/套牢/接盘'。"
        "'追高/套着/浮亏'只能点【当前真亏(标❌亏)】的持仓。\n"
        "(2) 已清仓=他已卖掉离场, 亏损票=他割肉止损了, 这是执行纪律, 不许说'还在死扛/装死/越套越补/现在还亏着'。\n"
        "先认可做对的(在赚的持仓含追对的追高、已实现赚钱的票、卖出命中率高、亏了能割肉止损), 再指出真问题。可用维度: "
        "当前真亏持仓里越买越高/越跌越加码(金额越亏越大)=情绪化补仓上头; "
        "亏的票比赚的票拿得久=截断利润/让亏损奔跑; 板块集中度高=押注单一赛道。每条都用具体数据举证。\n"
        "【不要用】单日买入命中率快照判'追高对错'——它隔天就翻面、噪声大, 已从数据里剔除。\n"
        "【交易哲学对照】额外用一套成熟的游资交易哲学对照他的行为(只做客观对照, 不点名出处, 不是让他去打板):\n"
        "  · 大智=买前先估'这票空间/高度到哪', 没判断就别动手; 大勇=空间够才敢上, 但'一步到位/空间透支'的不碰\n"
        "  · 卖点纪律 > 买点: 他说'炒股最难是不会卖', 条件触发就走(不创新高/放量巨阴/反包失败)\n"
        "  · 容错+止损: 留两条命, 错了果断止损, 死扛是大忌\n"
        "  · 克制贪念、复利靠时间: 频繁交易/想一夜回本是反面\n"
        "  · 情绪周期: 氛围差只有小品种活, 高潮别接最后一棒\n"
        "  · 资金形态匹配打法: 高收益高风险打法用固定资金增值(单次投入固定、盈利抽离), 复利资金增值留给低回撤系统; "
        "长久的交易是系统的艺术, 越赢越加码地把复利滚进高波动打法=资金形态错配\n"
        "  针对用户数据, 找出他哪些行为【契合】、哪些【违背】这些原则, 各用他的真实数据举证。\n"
        + _handbook_prompt() +
        "【硬规则】严禁任何面向未来的操作指令: 不许出现 该买/该卖/加仓/减仓/止损位/目标价/仓位建议/现在适合。"
        "只复盘已发生的行为, 不指挥下一步。不许编造给定数据里没有的票或数字。\n"
        "用 JSON 输出: {\"summary\":\"一句话客观定性(好坏都讲)\", "
        "\"good\":[\"做对的点(用数据)\", ...], "
        "\"discipline\":[{\"problem\":\"真实存在的问题\",\"evidence\":\"具体数据举证\",\"why\":\"暴露了什么习惯\"}], "
        "\"binchuan\":[{\"principle\":\"对照的交易原则(如:卖点纪律>买点)\",\"verdict\":\"契合\"或\"违背\",\"detail\":\"用他的真实数据对照\"}], "
        "\"narrative\":\"2-3段复盘正文, 先肯定再点问题\"}。只输出 JSON。"
        + _fund_rule
    )
    user_prompt = f"以下是我的真实交易数据(已分'仍持有'和'已清仓'), 平衡复盘我的交易纪律, 别把我已经割掉的票当成还在死扛:\n\n{data_block}"

    try:
        raw = await asyncio.to_thread(llm_client.call_claude, user_prompt, system_prompt, "claude-opus-5-5", 4096)
    except Exception as e:
        return {"narrative": "", "discipline": [], "summary": "", "error": str(e), "generated_at": None}

    parsed = _parse_llm_json(raw)

    result = {
        "period": "all", "period_label": "全周期", "empty": False,
        "summary": parsed.get("summary", ""),
        "good": parsed.get("good", []) if isinstance(parsed.get("good"), list) else [],
        "discipline": parsed.get("discipline", []) if isinstance(parsed.get("discipline"), list) else [],
        "binchuan": _attach_handbook_source(parsed.get("binchuan", []) if isinstance(parsed.get("binchuan"), list) else []),
        "narrative": parsed.get("narrative", ""),
        "stats": {
            "win_rate": o["win_rate"], "buy_hit_rate": journal["buy_hit_rate"],
            "sell_hit_rate": journal["sell_hit_rate"], "avg_hold_days": o["avg_hold_days"],
            "n_stocks": o["n_stocks"],
        },
        "generated_at": time.time(),
    }
    _ai_review_cache[ck] = (result, time.time())
    return result


async def _close_on_or_before(code: str, day: str) -> float | None:
    """个股在 day 当日或之前最近一个交易日的收盘价(前复权)。取不到返回 None。

    给「跑赢基准对照」的窗口档估期初持仓市值用。不能拿成本价代替 —— 那样窗口
    收益会把开窗前的浮盈浮亏也算进来。
    """
    try:
        from services.market_data import get_historical_data
        df = await get_historical_data(code, 400)
        if df is None or not len(df):
            return None
        last = None
        for _, r in df.iterrows():
            d = str(r.get("日期") or r.get("date") or "")[:10]
            if d and d <= day:
                last = float(r["收盘"])
            else:
                break
        return last
    except Exception:
        return None


@router.get("/benchmark")
async def benchmark_compare(symbol: str = "sh000300", days: int = 0):
    """跑赢基准对照: 假设你个股(A股/港美股)与场内 ETF 的每次买卖, 同金额同日期都买在基准上 (默认沪深300).

    模型: dollar-matched 等额对比 (避免 IRR 复杂度).
      - 你每次 BUY/ADD (含手续费):  bench_shares += amount/bench_close_当日
      - 你每次 SELL/REDUCE:         bench_shares -= amount/bench_close_当日
      - 你当前 mv  = Σ shares × current_price
      - 你的总收益 = current_mv + sell_total - buy_total
      - 基准总收益 = bench_shares × today_close + sell_total - buy_total
      - α = 你的总收益 - 基准总收益
    手续费已含 (cost_price 是 broker-style 综合成本, 但 action.price 是裸价 — 这里
    用 price × shares + estimate_fee 累入 buy_total, 跟综合成本口径一致).

    days=0 全部历史; 否则只看最近 N 天的 action.
    支持 symbol: sh000300 / sh000001 / sz399006 / sh000688; hkHSI(恒生) / gb_inx(标普500) / gb_ixic(纳指).

    一律按人民币对照: 港美股的金额按每笔成交汇率(fx_rate, 没记用当前)折人民币, 期初持仓按截止日汇率,
    现值按实时汇率 —— 与净值曲线同口径。港美股指数基准同理: 人民币按买入那天的汇率换成港币/美元
    买指数, 现值按实时汇率折回, 两边都吃到汇率涨跌。纯 A 股 + A 股指数时汇率恒为 1, 结果不变。
    """
    import asyncio as _asyncio
    from datetime import date, timedelta
    from services.market_data import (code_currency, code_fx, fetch_index_history, fx_rate_on,
                                      get_fx_rate, index_currency)
    from services.position_ledger import ACQUIRE, RELEASE

    # 1) 拿基准价格序列 (近 1200 个交易日, ~5 年)
    df = await _asyncio.to_thread(fetch_index_history, symbol, 1200)
    if df is None or df.empty:
        raise HTTPException(503, f"基准 {symbol} 数据加载失败")
    bench_by_date = {row["date"]: float(row["close"]) for _, row in df.iterrows()}
    bench_dates_sorted = sorted(bench_by_date.keys())
    bench_today = float(df.iloc[-1]["close"])
    bench_last_date = str(df.iloc[-1]["date"])

    def bench_close_on_or_after(d: str) -> float | None:
        if d in bench_by_date:
            return bench_by_date[d]
        for bd in bench_dates_sorted:
            if bd >= d:
                return bench_by_date[bd]
        # d 晚于基准最新数据(今天/最近几天指数日线还没更新): 用最后一个可得收盘兜底,
        # 否则这几天的买卖会被整笔跳过, 导致"已收回/投入"漏算出现假的巨额盈亏。
        return bench_by_date[bench_dates_sorted[-1]] if bench_dates_sorted else None

    # 外盘指数: 每份指数折人民币 = 收盘 × 那天汇率; A 股指数汇率恒 1
    bench_cur = index_currency(symbol)

    def bench_cny_on_or_after(d: str) -> float | None:
        c = bench_close_on_or_after(d)
        if c is None or bench_cur == "CNY":
            return c
        bd = next((x for x in bench_dates_sorted if x >= d), bench_dates_sorted[-1])
        return c * fx_rate_on(bench_cur, bd)

    bench_fx_now = 1.0 if bench_cur == "CNY" else get_fx_rate(bench_cur)

    def _is_fx(c: str) -> bool:
        return code_currency(c) != "CNY"

    def _shares(a: dict) -> float:
        # A 股按整股(与原口径一致), 港美股可能有碎股
        v = a.get("shares") or 0
        return float(v) if _is_fx(a.get("stock_code") or "") else int(v)

    _now_fx: dict[str, float] = {}

    def _trade_fx(a: dict) -> float:
        """港美股这笔折人民币的汇率: 记了用记的, 没记用当前(与净值曲线 day_flows 一致); A 股 1。"""
        c = a.get("stock_code") or ""
        if not _is_fx(c):
            return 1.0
        r = float(a.get("fx_rate") or 0)
        if r > 0:
            return r
        if c not in _now_fx:
            _now_fx[c] = code_fx(c)
        return _now_fx[c]

    # 2) 收集个股 actions(A股 + 港美股)
    from database import get_db
    db = await get_db()
    try:
        cursor = await db.execute("SELECT DISTINCT stock_code FROM position_actions")
        codes = [r[0] for r in await cursor.fetchall()]
    finally:
        await db.close()
    a_codes = [c for c in codes if c]

    all_actions: list[dict] = []
    for code in a_codes:
        all_actions.extend(await get_position_actions(code, limit=500))
    all_actions.sort(key=lambda a: (a.get("trade_date") or "", a.get("id") or 0))

    # 2b) 场内 ETF: 记在外部资产表里, 但买卖行为跟个股没有区别(实时市价、按手成交)。
    #     不并进来这张卡只覆盖两成仓位 —— 实测 A股 亏 6.3k 而场内 ETF 亏 23.5k,
    #     光看 A股 会把「跑输基准」的幅度严重低估。场外基金(定投/T+1 净值)、理财、
    #     现金、机器人不并: 那是另一种行为, 混进来对照不出「择时+选标的」这件事。
    from database import list_external_assets, list_external_actions
    from services.external_assets import _is_onchain_etf
    etf_assets = [x for x in await list_external_assets()
                  if (x.get("asset_type") or "") == "FUND"
                  and _is_onchain_etf(str(x.get("code") or ""))]
    etf_flows: list[dict] = []          # 归一成 {date, cash, sign} —— cash 一律正数
    etf_splits: dict[str, list] = {}    # code → [(date, factor)]; 份额折算是按标的的, 不能全局套
    for x in etf_assets:
        code_e = str(x.get("code") or "")
        for act in await list_external_actions(x["id"]):
            if (act.get("status") or "confirmed") != "confirmed":
                continue
            t_e = (act.get("action_type") or "").upper()
            td_e = (act.get("trade_date") or "")[:10]
            amt_e = float(act.get("amount") or 0)
            fee_e = float(act.get("fee") or 0)
            sh_e = float(act.get("shares") or 0)
            if t_e == "SPLIT":
                if sh_e > 0 and td_e:
                    etf_splits.setdefault(code_e, []).append((td_e, sh_e))
                continue
            if not td_e or amt_e <= 0:
                continue
            # 外部流水的 amount 语义: 买入已含手续费, 卖出是毛额需自减
            if t_e in ("BUY", "ADD"):
                etf_flows.append({"code": code_e, "trade_date": td_e, "cash": amt_e,
                                  "sign": 1, "shares": sh_e})
            elif t_e in ("REDEEM", "SELL", "REDUCE"):
                etf_flows.append({"code": code_e, "trade_date": td_e, "cash": amt_e - fee_e,
                                  "sign": -1, "shares": sh_e})
    etf_flows.sort(key=lambda f: f["trade_date"])

    # 2.5) 窗口档必须带上「期初持仓」, 否则窗口内卖掉的老仓位有「收回」没「投入」,
    #      凭空变成收益。实测 3 月档因此把 -4324 报成 +6675, 连正负号都是反的;
    #      基准份额也会被这些无源卖出扣穿(3月档 26.26 反而小于 1月档 31.99, 非单调)。
    #      正确口径: 期初持仓按截止日收盘估值当作一笔「投入」, 基准同额建仓。
    cutoff = None
    opening_mv = 0.0
    opening_detail: list[dict] = []
    if days > 0:
        cutoff = (date.today() - timedelta(days=days)).isoformat()
        prior = [a for a in all_actions if (a.get("trade_date") or "") < cutoff]
        all_actions = [a for a in all_actions if (a.get("trade_date") or "") >= cutoff]
        pos: dict[str, int] = {}
        from services.position_ledger import split_ratio
        fx_split_after: dict[str, float] = {}   # 港美股截止日之后的拆合股: 份额折到前复权价的现行标度
        for a in all_actions:
            c0 = a.get("stock_code") or ""
            if (a.get("action_type") or "") == "SPLIT" and _is_fx(c0) and split_ratio(a) > 0 \
                    and (a.get("trade_date") or "") >= cutoff:
                fx_split_after[c0] = fx_split_after.get(c0, 1.0) * split_ratio(a)
        for a in prior:
            t0 = a.get("action_type", "")
            s0 = _shares(a)
            c0 = a.get("stock_code") or ""
            if t0 in ACQUIRE:
                pos[c0] = pos.get(c0, 0) + s0
            elif t0 in RELEASE:
                pos[c0] = pos.get(c0, 0) - s0
            elif t0 == "SPLIT" and _is_fx(c0) and split_ratio(a) > 0:
                pos[c0] = pos.get(c0, 0) * split_ratio(a)
        for c0, sh0 in pos.items():
            if sh0 <= 0:
                continue
            px0 = await _close_on_or_before(c0, cutoff)
            if px0 and _is_fx(c0):
                sh0 = round(sh0 * fx_split_after.get(c0, 1.0), 4)
                fx0 = fx_rate_on(code_currency(c0), cutoff)
                opening_mv += sh0 * px0 * fx0
                opening_detail.append({"code": c0, "shares": sh0, "close": round(px0, 3),
                                       "fx_rate": round(fx0, 6)})
            elif px0:
                opening_mv += sh0 * px0
                opening_detail.append({"code": c0, "shares": sh0, "close": round(px0, 3)})
            else:
                # 价拉不到就如实标 null, 别拿成本价冒充市值 —— 前端据此提示口径不完整
                opening_detail.append({"code": c0, "shares": sh0, "close": None})

        # 场内 ETF 的期初持仓。份额要折算到现行标度: _close_on_or_before 取的是前复权价,
        # 而截止日之后若发生过份额折算(SPLIT), 当时的原始份额与前复权价不同标度,
        # 直接相乘会把市值算成 1/F。做法与 portfolio_curve.adjust_to_final_scale 一致。
        etf_pos: dict[str, float] = {}
        for f in etf_flows:
            if f["trade_date"] >= cutoff:
                continue
            etf_pos[f["code"]] = etf_pos.get(f["code"], 0.0) + f["sign"] * f["shares"]
        for c0, sh0 in etf_pos.items():
            if sh0 <= 0:
                continue
            for sd, fac in etf_splits.get(c0, []):
                if sd < cutoff:
                    sh0 *= fac          # 截止日之前的折算: 直接作用在余额上
            scale_after = 1.0
            for sd, fac in etf_splits.get(c0, []):
                if sd >= cutoff:
                    scale_after *= fac   # 截止日之后的折算: 折到现行标度与前复权价对齐
            sh_adj = sh0 * scale_after
            px0 = await _close_on_or_before(c0, cutoff)
            if px0:
                opening_mv += sh_adj * px0
                opening_detail.append({"code": c0, "shares": round(sh_adj, 2),
                                       "close": round(px0, 3), "kind": "ETF"})
            else:
                opening_detail.append({"code": c0, "shares": round(sh_adj, 2),
                                       "close": None, "kind": "ETF"})
        etf_flows = [f for f in etf_flows if f["trade_date"] >= cutoff]

    # 佣金 5 元起按「委托单」收一次 —— 逐笔各取一次会把分笔成交重复计费
    from services.position_ledger import allocate_trade_fees as _alloc_fees
    _bench_fees = _alloc_fees(all_actions)

    # 3) 累计现金流 + 基准等额份额
    buy_total = 0.0
    sell_total = 0.0
    bench_shares_total = 0.0
    skipped = 0
    first_action_date = None
    # 期初持仓 = 窗口起点就压在场上的钱, 两边同额起步
    if opening_mv > 0:
        buy_total += opening_mv
        c_cut = bench_cny_on_or_after(cutoff)
        if c_cut and c_cut > 0:
            bench_shares_total += opening_mv / c_cut
    for _ai, a in enumerate(all_actions):
        td = (a.get("trade_date") or "")[:10]
        if not td:
            skipped += 1; continue
        if first_action_date is None:
            first_action_date = td
        t = a.get("action_type", "")
        price = float(a.get("price") or 0)
        shares_i = _shares(a)
        amount = price * shares_i
        if amount <= 0:
            continue
        # 手续费 (override or estimate, 跟综合成本口径对齐)
        fee_override = a.get("fee")
        code = a.get("stock_code") or ""
        fee = float(fee_override) if fee_override is not None else (
            _bench_fees[_ai] if _ai < len(_bench_fees) else 0.0)
        if _is_fx(code):                # 港美股: 原币金额与费用按成交汇率折人民币
            tfx = _trade_fx(a)
            amount, fee = amount * tfx, fee * tfx
        close = bench_cny_on_or_after(td)
        if close is None or close <= 0:
            skipped += 1; continue
        if t in ACQUIRE:
            cash_out = amount + fee   # 买入实际付出
            buy_total += cash_out
            bench_shares_total += cash_out / close
        elif t in RELEASE:
            cash_in = amount - fee    # 卖出实际收回
            sell_total += cash_in
            bench_shares_total -= cash_in / close
        # 其他类型 (DIVIDEND etc) 暂忽略

    # 3b) 场内 ETF 的现金流(手续费已在 cash 里处理好, 见上面归一那段)
    for f in etf_flows:
        td = f["trade_date"]
        if first_action_date is None or td < first_action_date:
            first_action_date = td
        close = bench_cny_on_or_after(td)
        if close is None or close <= 0:
            skipped += 1; continue
        if f["sign"] > 0:
            buy_total += f["cash"]
            bench_shares_total += f["cash"] / close
        else:
            sell_total += f["cash"]
            bench_shares_total -= f["cash"] / close

    # 4) 用户当前个股市值(港美股按实时汇率折人民币)
    holdings = await get_all_holdings()
    a_holdings = [h for h in holdings if h.get("stock_code")]
    user_cur_mv = 0.0
    fx_cur_mv = 0.0
    if a_holdings:
        codes_now = [h["stock_code"] for h in a_holdings]
        try:
            quotes = await get_realtime_quotes(codes_now)
        except Exception:
            quotes = {}
        for h in a_holdings:
            c = h["stock_code"]
            q = quotes.get(c)
            price = float(q["price"]) if q and q.get("price") else 0.0
            if price > 0 and _is_fx(c):
                v = price * float(h.get("shares") or 0) * (float(q.get("fx_rate") or 0) or code_fx(c))
                user_cur_mv += v
                fx_cur_mv += v
            elif price > 0:
                user_cur_mv += price * float(h.get("shares") or 0)
    # 4b) 场内 ETF 现值。走看板同一套 enrich(份额已含 SPLIT 折算), 不自己再算一遍份额。
    etf_cur_mv = 0.0
    if etf_assets:
        try:
            from api.assets_routes import list_assets as _list_assets
            live = {a["id"]: a for a in ((await _list_assets()).get("assets") or [])}
            for x in etf_assets:
                v = live.get(x["id"], {}).get("current_value")
                if v:
                    etf_cur_mv += float(v)
        except Exception:
            pass
    user_cur_mv += etf_cur_mv

    # 5) 计算 (opening_mv 已计入 buy_total, 所以窗口档这里不用再单独减)
    user_pnl = user_cur_mv + sell_total - buy_total
    # 净卖出超过基准仓位价值时份额会转负。以前直接 max(0,·) 抹平, 数字静默失真;
    # 现在保留真值参与计算, 只把「穿仓」透出去让前端提示。
    bench_underwater = bench_shares_total < 0
    bench_cur_mv = bench_shares_total * bench_today * bench_fx_now
    bench_pnl = bench_cur_mv + sell_total - buy_total
    alpha_pnl = user_pnl - bench_pnl

    user_ret_pct = (user_pnl / buy_total * 100) if buy_total > 0 else 0.0
    bench_ret_pct = (bench_pnl / buy_total * 100) if buy_total > 0 else 0.0

    return {
        "symbol": symbol,
        "window_days": days,
        "cutoff_date": cutoff,
        "first_action_date": first_action_date,
        "last_bench_date": bench_last_date,
        "action_count": len(all_actions),
        "skipped": skipped,
        # 窗口档的期初持仓(按截止日收盘估值), 已并入 buy_total 当作一笔投入。
        # close 为 null 的条目表示价没拉到, 那部分市值缺口不在口径里。
        "opening": {
            "mv": round(opening_mv, 2),
            "positions": opening_detail,
            "priced_all": all(x["close"] is not None for x in opening_detail),
        } if days > 0 else None,
        "bench_underwater": bench_underwater,
        # 覆盖范围: A股个股 + 场内 ETF。场外基金/理财/现金/机器人不在内 —— 前端据此说明,
        # 免得再出现「顶栏 -3万 而这里只有 -6千」对不上的困惑。
        "scope": {
            "a_share_actions": sum(1 for a in all_actions if not _is_fx(a.get("stock_code") or "")),
            "fx_actions": sum(1 for a in all_actions if _is_fx(a.get("stock_code") or "")
                              and (a.get("action_type") or "") in ACQUIRE | RELEASE),
            "fx_current_mv": round(fx_cur_mv, 2),
            "etf_actions": len(etf_flows),
            "etf_codes": sorted({f["code"] for f in etf_flows}),
            "etf_current_mv": round(etf_cur_mv, 2),
        },
        "user": {
            "buy_total": round(buy_total, 2),
            "sell_total": round(sell_total, 2),
            "current_mv": round(user_cur_mv, 2),
            "pnl": round(user_pnl, 2),
            "return_pct": round(user_ret_pct, 2),
        },
        "benchmark": {
            "shares": round(bench_shares_total, 4),
            "today_close": round(bench_today, 2),
            "currency": bench_cur,
            "fx_rate": round(bench_fx_now, 6),
            "current_mv": round(bench_cur_mv, 2),
            "pnl": round(bench_pnl, 2),
            "return_pct": round(bench_ret_pct, 2),
        },
        "alpha": {
            "pnl_diff": round(alpha_pnl, 2),
            "pct_diff": round(user_ret_pct - bench_ret_pct, 2),
        },
    }


@router.get("/concentration")
async def sector_concentration():
    """Compute per-sector market value concentration.

    Returns:
        {
            "total_value": ...,
            "sectors": [{"sector": "有色金属", "value": ..., "pct": 1.0, "stocks": ["000878","601168","601958"]}, ...],
            "max_concentration": 1.0,
            "level": "critical" | "warning" | "ok",
            "message": "..."
        }
    """
    holdings = await get_all_holdings()
    holdings = [h for h in holdings if is_a_share(h["stock_code"])]
    if not holdings:
        return {"total_value": 0, "sectors": [], "max_concentration": 0, "level": "ok", "message": ""}

    codes = [h["stock_code"] for h in holdings]
    quotes = await get_realtime_quotes(codes)

    # Look up sectors in parallel
    import asyncio
    sector_tasks = [get_stock_sector(c) for c in codes]
    sectors = await asyncio.gather(*sector_tasks, return_exceptions=True)
    sector_map = {}
    for code, sec in zip(codes, sectors):
        if isinstance(sec, Exception) or not sec:
            sec = "其他"
        sector_map[code] = sec

    total_value = 0.0
    by_sector: dict[str, dict] = {}
    for h in holdings:
        code = h["stock_code"]
        q = quotes.get(code)
        if not q or q["price"] <= 0:
            price = h["cost_price"]
        else:
            price = q["price"]
        mv = price * h["shares"]
        total_value += mv
        sec = sector_map[code]
        if sec not in by_sector:
            by_sector[sec] = {"sector": sec, "value": 0.0, "stocks": []}
        by_sector[sec]["value"] += mv
        by_sector[sec]["stocks"].append({
            "stock_code": code,
            "stock_name": h.get("stock_name", ""),
            "value": round(mv, 2),
        })

    sector_list = sorted(by_sector.values(), key=lambda x: -x["value"])
    for s in sector_list:
        s["pct"] = round(s["value"] / total_value, 4) if total_value > 0 else 0
        s["value"] = round(s["value"], 2)

    max_pct = sector_list[0]["pct"] if sector_list else 0

    if max_pct >= 0.80:
        level = "critical"
        top = sector_list[0]
        message = f"⚠️ {top['sector']} 占比 {int(top['pct']*100)}% — 组合=单一板块，加仓等同加杠杆"
    elif max_pct >= 0.50:
        level = "warning"
        top = sector_list[0]
        message = f"⚠️ {top['sector']} 占比 {int(top['pct']*100)}% — 集中度偏高，考虑分散到其他板块"
    else:
        level = "ok"
        message = ""

    return {
        "total_value": round(total_value, 2),
        "sectors": sector_list,
        "max_concentration": round(max_pct, 4),
        "level": level,
        "message": message,
    }


def _check_shares(stock_code: str, shares) -> None:
    """股数校验: 美股可碎股(最多 4 位小数); A 股、港股只能是整数。"""
    if shares is None:
        return
    if shares < 0:
        raise HTTPException(400, "股数不能为负")
    if split_stock_code(stock_code)[0] == "US":
        if abs(shares * 10000 - round(shares * 10000)) > 1e-6:
            raise HTTPException(400, "美股碎股最多 4 位小数")
    elif abs(shares - round(shares)) > 1e-9:
        raise HTTPException(400, "A 股和港股的股数必须是整数, 只有美股支持碎股")


@router.post("")
async def create_holding(data: HoldingCreate):
    stock_code = normalize_stock_code(data.stock_code)
    _check_shares(stock_code, data.shares)
    existing = await get_holding(stock_code)
    # 还有持仓 → 真重复, 让用户走「加仓」。shares=0 的已清仓标的允许从这里重新建仓,
    # 复用原有交易历史 (FIFO 续上, 之前的已实现盈亏保留)。
    if existing and (existing.get("shares") or 0) > 0:
        raise HTTPException(400, f"持仓 {stock_code} 已存在，请用「加仓」补仓")

    name = data.stock_name or (existing.get("stock_name") if existing else None)
    if not name:
        name = await get_stock_name(stock_code)

    # 1) 建持仓行 (已清仓标的的行还在, 不重复 INSERT, 顺手更新名字)
    if existing:
        await update_holding(stock_code, stock_name=name)
    else:
        await add_holding(stock_code, name, data.shares, data.cost_price)
    # 1b) 如果前端传了券商, 在 recompute 之前写入, 这样 _recompute_holding 能用正确的费率
    if data.broker:
        await update_holding(stock_code, broker=data.broker)
    # 2) 写一笔 BUY action,然后重算综合成本 (会自动加佣金/印花税/过户费)
    await add_position_action(
        stock_code, "BUY", data.cost_price, data.shares,
        note="re-entry (auto)" if existing else "initial (auto)",
        trade_date=data.trade_date,
        trade_time=(data.trade_time or None),
        broker=(data.broker or None),
        fx_rate=await _trade_fx(stock_code, data.trade_date, data.fx_rate),
    )
    await _recompute_holding(stock_code)
    return {"message": "添加成功", "stock_code": stock_code, "stock_name": name}


@router.put("/{stock_code}")
async def modify_holding(stock_code: str, data: HoldingUpdate):
    stock_code = normalize_stock_code(stock_code)
    existing = await get_holding(stock_code)
    if not existing:
        raise HTTPException(404, f"持仓 {stock_code} 不存在")

    _check_shares(stock_code, data.shares)
    kwargs = {}
    if data.stock_name is not None:
        kwargs["stock_name"] = data.stock_name
    if data.shares is not None:
        kwargs["shares"] = data.shares
    if data.cost_price is not None:
        kwargs["cost_price"] = data.cost_price
    if data.broker is not None:
        kwargs["broker"] = data.broker

    await update_holding(stock_code, **kwargs)
    return {"message": "更新成功"}


@router.delete("/{stock_code}")
async def remove_holding(stock_code: str):
    stock_code = normalize_stock_code(stock_code)
    existing = await get_holding(stock_code)
    if not existing:
        raise HTTPException(404, f"持仓 {stock_code} 不存在")

    await delete_holding(stock_code)
    return {"message": "删除成功"}


# --- Position Actions (buy/sell history) ---

@router.get("/today-pnl")
async def today_pnl_api():
    """当日盈亏(券商口径): 含今日清仓的已实现, 今日新建仓以买入价为基准。

    必须放在 /{stock_code} 这类路径参数路由之前, 否则会被当成 stock_code 吃掉。
    """
    from services.today_pnl import today_pnl
    try:
        return await today_pnl()
    except Exception as e:
        return {"error": str(e), "total": None, "items": []}


@router.get("/{stock_code}/actions")
async def list_actions(stock_code: str):
    """List all buy/sell actions for a stock, chronologically.
    每条附加 fee_effective (override 或估算的实际值) 和 fee_auto (估算值, 用作 UI placeholder).
    """
    stock_code = normalize_stock_code(stock_code)
    from database import resolve_action_time
    actions = await get_position_actions(stock_code, limit=500)
    is_a = stock_code and not stock_code.upper().startswith(("HK.", "US."))
    h = await get_holding(stock_code)
    hb = (h or {}).get("broker") or await _default_broker_name()   # 未指定→持仓→配置默认, 让默认也有 tag
    resolve = await _broker_fee_resolver()
    # 估算费用走 _attach_auto_fees(内部按「委托单」合并 5 元最低佣金再分摊)。
    # 这里曾经自己逐笔调 estimate_trade_fee, 于是一张委托分两笔成交时列表显示
    # 各收一次 5 元 —— 账本那边早就合并了, 列表却还在按老口径显示, 两处对不上。
    await _attach_auto_fees(actions, stock_code, hb, resolve)   # 港美股按 services/market_fees 的收费方案(原币)
    div_rate = None
    if not is_a:
        from services.market_fees import dividend_tax_rate
        from services.market_data import split_stock_code as _ssc
        div_rate = dividend_tax_rate(_ssc(stock_code)[0], hb)
    for a in actions:
        a["at_time"] = resolve_action_time(a)    # 成交时刻(供分时图打点)
        a["broker_effective"] = a.get("broker") or hb   # 本笔实际券商(展示用)
        est = float(a.get("_auto_fee") or 0)
        if div_rate is not None and (a.get("action_type") or "").upper() == "DIVIDEND":
            # 港美股分红行: fee 字段记预扣税, 没填按默认税率估(美股 W-8BEN 10%, 港股 0)
            gross = float(a.get("amount") or 0) or float(a.get("price") or 0) * float(a.get("shares") or 0)
            est = gross * div_rate
        a["fee_auto"] = round(est, 2)
        a["fee_effective"] = round(float(a["fee"]) if a.get("fee") is not None else est, 2)
    return actions


@router.post("/{stock_code}/actions")
async def create_action(stock_code: str, data: ActionCreate):
    """Add a new buy/sell action. Recomputes holding aggregate.

    解套计划/加仓子弹池已退役: BUY/ADD 不再自动撮合 pending tranche,
    历史 tranche 数据冻结保留, 新 action 一律不写 tranche_id.
    """
    stock_code = normalize_stock_code(stock_code)
    holding = await get_holding(stock_code)
    if not holding:
        raise HTTPException(404, f"持仓 {stock_code} 不存在")
    _check_shares(stock_code, data.shares)
    is_split = (data.action_type or "").upper() == "SPLIT"
    if is_split and not (data.price and data.price > 0):
        raise HTTPException(400, "拆合股请在价格栏填比例(新股数/旧股数): 1 拆 4 填 4, 10 合 1 填 0.1")
    await add_position_action(
        stock_code=stock_code,
        action_type=data.action_type,
        price=data.price,
        shares=0 if is_split else data.shares,
        trade_date=data.trade_date,
        note=data.note or "",
        tranche_id=None,
        fee=data.fee,
        trade_time=(data.trade_time or None),
        broker=(data.broker or None),
        fx_rate=None if is_split else await _trade_fx(stock_code, data.trade_date, data.fx_rate),
    )
    await _recompute_holding(stock_code)
    return {"message": "记录已添加"}


@router.put("/actions/{action_id}")
async def modify_action(action_id: int, data: ActionUpdate):
    """Edit an existing action. Recomputes holding aggregate.
    fee_set=true 时显式写 fee (None 表示清空覆盖, 回退自动估算).
    港美股: fx_rate 给正数按它; 改了成交日 / 给 0 / 原来没记汇率 → 按(新)成交日重取。"""
    from database import get_db
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM position_actions WHERE id = ?", (action_id,))
        old = await cursor.fetchone()
    finally:
        await db.close()
    old = dict(old) if old else {}
    if old:
        _check_shares(old.get("stock_code") or "", data.shares)
    fx_new = None
    if old and (data.action_type or old.get("action_type") or "").upper() != "SPLIT":
        day = data.trade_date or old.get("trade_date") or str(old.get("created_at") or "")[:10]
        if data.fx_rate is not None and data.fx_rate > 0:
            fx_new = data.fx_rate
        elif (data.fx_rate is not None or not old.get("fx_rate")
              or (data.trade_date and data.trade_date[:10] != str(old.get("trade_date") or "")[:10])):
            fx_new = await _trade_fx(old.get("stock_code"), day)
    await update_position_action(
        action_id,
        action_type=data.action_type,
        price=data.price,
        shares=data.shares,
        trade_date=data.trade_date,
        note=data.note,
        fee=data.fee,
        fee_explicit=data.fee_set,
        trade_time=data.trade_time,
        broker=data.broker,
        fx_rate=fx_new,
    )
    if old:
        await _recompute_holding(old["stock_code"])
    return {"message": "已更新"}


@router.delete("/actions/{action_id}")
async def remove_action(action_id: int):
    """Delete an action. Recomputes holding aggregate."""
    from database import get_db
    db = await get_db()
    try:
        cursor = await db.execute("SELECT stock_code FROM position_actions WHERE id = ?", (action_id,))
        row = await cursor.fetchone()
    finally:
        await db.close()
    await delete_position_action(action_id)
    if row:
        await _recompute_holding(row["stock_code"])
    return {"message": "已删除"}


# ── 港美股分红识别: 只出待确认建议, 用户一键记入(可改金额/税)或忽略; 结单为准, 不自动写流水 ──
class DividendConfirm(BaseModel):
    ex_date: str
    per_share: Optional[float] = None   # 不填用识别值(原币: 港股港元、美股美元)
    shares: Optional[float] = None      # 不填用除净前一日收盘持股
    fee: Optional[float] = None         # 预扣税; 不填按收费方案默认税率估
    trade_date: Optional[str] = None    # 到账日; 不填用派息日(没有则除净日)
    fx_rate: Optional[float] = None


@router.get("/dividends/pending")
async def pending_dividends(code: str = ""):
    """港美股持仓里除净日已过、还没记 DIVIDEND 的现金分红建议。"""
    from services.dividends import scan_pending
    return await scan_pending(normalize_stock_code(code) if code else None)


@router.post("/{stock_code}/dividends/confirm")
async def confirm_dividend(stock_code: str, data: DividendConfirm):
    """把一条分红建议记成 DIVIDEND 流水(走 create_action, 汇率按到账日取)。已记过/不在建议里 → 409。"""
    from services.dividends import scan_pending
    stock_code = normalize_stock_code(stock_code)
    items = (await scan_pending(stock_code))["items"]
    it = next((x for x in items if x["ex_date"] == str(data.ex_date)[:10]), None)
    if not it:
        raise HTTPException(409, "这笔分红已记过, 或不在待确认列表里")
    ps = data.per_share if data.per_share is not None else it["per_share"]
    if not ps or ps <= 0:
        raise HTTPException(400, "缺每股金额, 请按结单填写")
    note = " ".join(x for x in ("分红识别", f"除净{it['ex_date']}", it.get("kind"), it.get("declared")) if x)
    await create_action(stock_code, ActionCreate(
        action_type="DIVIDEND", price=ps, shares=data.shares or it["shares"],
        trade_date=data.trade_date or it["trade_date"], note=note[:200], fee=data.fee, fx_rate=data.fx_rate))
    return {"message": "分红已记入"}


@router.post("/{stock_code}/dividends/dismiss")
async def dismiss_dividend(stock_code: str, data: DividendConfirm):
    """忽略一条分红建议(如结单确认没收到 / 选了以股代息)。"""
    from services.dividends import dismiss
    await dismiss(normalize_stock_code(stock_code), data.ex_date)
    return {"message": "已忽略"}


# ── 持仓逻辑 (thesis-tracker) ──
class ThesisIn(BaseModel):
    thesis: str
    name: str = ""


@router.get("/curve")
async def portfolio_curve(days: int = 120):
    """组合净值曲线: TWR(时间加权收益) + 沪深300 基准 + 区间收益/最大回撤。"""
    from services.portfolio_curve import build_curve
    return await build_curve(days)


@router.get("/correlation")
async def portfolio_correlation(days: int = 60):
    """在持标的日收益相关性矩阵(价格口径): 量化同源风险。"""
    from services.portfolio_curve import correlation_matrix
    return await correlation_matrix(days)


@router.get("/exposure")
async def portfolio_exposure(min_pct: float = 0.5, as_of: str = ""):
    """穿透敞口: 把基金拆到季报前十大, 算同一标的/同一行业的真实合计敞口。

    as_of=YYYY-MM-DD 回看那天的结构(复盘用): 当下的敞口里已经没有那天清掉的票了。

    与 /correlation 的分工: 这个是**结构**上的同源(底层就是同一批票), correlation 是
    **统计**上的同源(走势一起动)。两个都看才完整 —— 结构不重叠但高相关(同受美债利率
    影响)、结构重叠但低相关(权重太小)都真实存在。
    """
    from services.exposure import look_through
    return await look_through(min_pct=min_pct, as_of=(as_of or None))


@router.get("/eod-summary")
async def eod_summary(push: bool = False):
    """收盘持仓小结(交易日15:10自动推飞书的那份)。push=1 手动补推一次。"""
    if push:
        from services.eod_summary import push_eod_summary
        return await push_eod_summary()
    from services.eod_summary import build_eod_summary
    return await build_eod_summary()


@router.get("/thesis")
async def list_all_theses():
    """所有持仓逻辑记录(code→thesis), 前端一次拉全用于标记哪些已写。"""
    return await list_theses()


@router.get("/thesis/{code}")
async def read_thesis(code: str):
    bare = code.split(".")[-1]
    t = await get_thesis(bare)
    return t or {"code": bare, "thesis": "", "name": ""}


@router.put("/thesis/{code}")
async def write_thesis(code: str, data: ThesisIn):
    """保存买入逻辑。正文真的变了才追加一条修订, 并把**此刻**的客观事实一起存下来。

    快照必须在保存这一刻取: 事后再补只能拿到"后来的数字", 而漂移分析问的恰恰是"你写下这句话
    的时候, 事实是什么样"。取数失败就存空 —— 空在下游标成"判不了", 不冒充"没变化"。
    """
    import json
    bare = code.split(".")[-1]
    text = (data.thesis or "").strip()
    if not text:
        await delete_thesis(bare)
        return {"message": "已清空"}
    facts = ""
    cur = await get_thesis(bare)
    if not cur or (cur.get("thesis") or "").strip() != text:
        from services.thesis_drift import snapshot
        try:
            facts = json.dumps(await snapshot(bare), ensure_ascii=False)
        except Exception as e:
            print(f"[thesis] 事实快照取数失败 {bare}: {e}")
    r = await set_thesis(bare, text, data.name or "", facts)
    return {"message": "已保存", **r}


@router.get("/thesis/{code}/drift")
async def thesis_drift_report(code: str):
    """逻辑漂移: 改过几次、每次是跟着事实改的还是跟着股价改的、末版之后事实又变了什么。"""
    from services.thesis_drift import drift
    return await drift(code)
