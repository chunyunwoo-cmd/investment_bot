# -*- coding: utf-8 -*-
"""
보유종목(포트폴리오) 설정·수익률 계산·알림.

보유 수량·평단가 같은 개인 정보는 코드에 두지 않는다.
GitHub Actions Secret `PORTFOLIO_JSON`(또는 로컬 `portfolio.json`, 환경변수)으로 주입한다.

PORTFOLIO_JSON 예시 (값은 예시일 뿐):
{
  "positions": [
    {"ticker": "005930.KS", "name": "삼성전자", "qty": 10, "avg_cost": 70000,
     "target_price": 90000, "stop_price": 60000},
    {"ticker": "SOXL", "qty": 5, "avg_cost": 30.0, "target_pct": 20, "stop_pct": -12}
  ],
  "surge_pct": {"KR": 3.0, "US": 5.0}
}
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime

from botlib.market import currency_of, market_of, now_kst, session_date
from botlib.telegram import esc

DEFAULT_SURGE_PCT = {"KR": 3.0, "US": 5.0}

_POS_KEYS = {
    "ticker": ("ticker", "symbol", "code", "종목코드"),
    "name": ("name", "종목명"),
    "qty": ("qty", "quantity", "shares", "count", "보유수량", "수량"),
    "avg_cost": ("avg_cost", "avg_price", "average_cost", "avg", "평단가", "평균매수가"),
    "currency": ("currency", "통화"),
    "target_price": ("target_price", "target", "목표가"),
    "stop_price": ("stop_price", "stop", "손절가"),
    "target_pct": ("target_pct", "profit_pct", "목표수익률"),
    "stop_pct": ("stop_pct", "loss_pct", "손절률"),
}


def _pick(d: dict, keys):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def _num(v):
    try:
        f = float(str(v).replace(",", "").replace("$", "").replace("원", "").strip())
        return f if f == f else None  # NaN 제거
    except Exception:
        return None


@dataclass
class Position:
    ticker: str
    name: str
    qty: float
    avg_cost: float
    currency: str = "KRW"
    target_price: float | None = None
    stop_price: float | None = None
    target_pct: float | None = None
    stop_pct: float | None = None

    def resolved_target(self) -> float | None:
        if self.target_price is not None:
            return self.target_price
        if self.target_pct is not None:
            return self.avg_cost * (1 + self.target_pct / 100.0)
        return None

    def resolved_stop(self) -> float | None:
        if self.stop_price is not None:
            return self.stop_price
        if self.stop_pct is not None:
            return self.avg_cost * (1 + self.stop_pct / 100.0)
        return None


class Portfolio:
    def __init__(self, positions: list[Position] | None = None, surge_pct: dict | None = None):
        self.positions: list[Position] = positions or []
        self.surge_pct = {**DEFAULT_SURGE_PCT, **(surge_pct or {})}

    def __bool__(self) -> bool:
        return bool(self.positions)

    def get(self, ticker: str) -> Position | None:
        t = str(ticker).upper()
        for p in self.positions:
            if p.ticker.upper() == t:
                return p
        return None

    def tickers(self, market: str | None = None) -> list[str]:
        out = []
        for p in self.positions:
            if market is None or market_of(p.ticker) == market:
                out.append(p.ticker)
        return out


def _parse_positions(data) -> list[Position]:
    if isinstance(data, dict):
        items = data.get("positions") or data.get("holdings") or []
    elif isinstance(data, list):
        items = data
    else:
        items = []
    out: list[Position] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        ticker = _pick(item, _POS_KEYS["ticker"])
        qty = _num(_pick(item, _POS_KEYS["qty"]))
        avg = _num(_pick(item, _POS_KEYS["avg_cost"]))
        if not ticker or qty is None or avg is None or qty <= 0 or avg <= 0:
            print(f"[portfolio] {i + 1}번째 항목 형식 오류 — 건너뜀", flush=True)
            continue
        ticker = str(ticker).strip().upper()
        if ticker.isdigit() and len(ticker) == 6:
            ticker += ".KS"
        name = str(_pick(item, _POS_KEYS["name"]) or ticker)
        cur = str(_pick(item, _POS_KEYS["currency"]) or currency_of(ticker)).upper()
        out.append(Position(
            ticker=ticker, name=name, qty=qty, avg_cost=avg, currency=cur,
            target_price=_num(_pick(item, _POS_KEYS["target_price"])),
            stop_price=_num(_pick(item, _POS_KEYS["stop_price"])),
            target_pct=_num(_pick(item, _POS_KEYS["target_pct"])),
            stop_pct=_num(_pick(item, _POS_KEYS["stop_pct"])),
        ))
    return out


def load_portfolio(env_value: str | None = None, path: str = "portfolio.json") -> Portfolio:
    """PORTFOLIO_JSON 환경변수(우선) 또는 portfolio.json에서 보유종목 로드.

    형식이 잘못돼도 봇은 계속 동작한다(보유종목 기능만 비활성).
    원문 값은 로그에 찍지 않는다.
    """
    raw = env_value if env_value is not None else os.environ.get("PORTFOLIO_JSON", "")
    if not str(raw).strip() and path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                raw = f.read()
        except Exception:
            raw = ""
    raw = str(raw or "").lstrip("\ufeff").strip()
    if not raw:
        return Portfolio()
    try:
        data = json.loads(raw)
    except Exception:
        print("[portfolio] PORTFOLIO_JSON 파싱 실패 — 보유종목 기능 비활성", flush=True)
        return Portfolio()
    positions = _parse_positions(data)
    surge = {}
    if isinstance(data, dict) and isinstance(data.get("surge_pct"), dict):
        for k, v in data["surge_pct"].items():
            n = _num(v)
            if n is not None and n > 0:
                surge[str(k).upper()] = n
    print(f"[portfolio] 보유종목 {len(positions)}건 로드", flush=True)
    return Portfolio(positions, surge)


# ── 수익률 계산 ────────────────────────────────────────────
def position_metrics(pos: Position, price: float, change_pct: float | None = None) -> dict:
    price = float(price)
    cost = pos.avg_cost * pos.qty
    value = price * pos.qty
    pnl = value - cost
    pnl_pct = (price - pos.avg_cost) / pos.avg_cost * 100.0 if pos.avg_cost else 0.0
    prev_value = None
    day_pnl = None
    if change_pct is not None:
        try:
            prev_value = value / (1 + float(change_pct) / 100.0)
            day_pnl = value - prev_value
        except Exception:
            prev_value, day_pnl = None, None
    return {
        "price": price, "value": value, "cost": cost,
        "pnl": pnl, "pnl_pct": pnl_pct,
        "change_pct": change_pct, "day_pnl": day_pnl, "prev_value": prev_value,
    }


def fmt_price(v: float, currency: str = "KRW") -> str:
    if currency == "USD":
        return f"${v:,.2f}"
    return f"{v:,.0f}원"


def fmt_qty(q: float) -> str:
    return f"{q:,.0f}" if float(q).is_integer() else f"{q:,.4f}".rstrip("0").rstrip(".")


def signed_money(v: float, currency: str = "KRW") -> str:
    if currency == "USD":
        return f"{v:+,.2f}달러"
    return f"{v:+,.0f}원"


# ── 메시지 포맷 ────────────────────────────────────────────
def portfolio_summary_lines(portfolio: Portfolio, quotes: dict,
                            now: datetime | None = None,
                            title: str = "📊 내 보유종목 수익률") -> list[str]:
    kst = now_kst(now)
    lines = [f"<b>{esc(title)}</b> · {kst.strftime('%m/%d %H:%M')} KST"]
    totals: dict[str, dict] = {}

    for pos in portfolio.positions:
        q = quotes.get(pos.ticker)
        cur = pos.currency
        if not q or not q.get("price"):
            lines.append(f"⚠️ <b>{esc(pos.name)}</b> ({esc(pos.ticker)}) — 시세 없음")
            continue
        m = position_metrics(pos, q["price"], q.get("change_pct"))
        icon = "🟢" if m["pnl_pct"] > 0 else ("🔴" if m["pnl_pct"] < 0 else "⚪")
        chg = q.get("change_pct")
        chg_str = f" ({chg:+.2f}%)" if chg is not None else ""
        lines.append(f"{icon} <b>{esc(pos.name)}</b> {fmt_price(q['price'], cur)}{chg_str}")
        lines.append(
            f"    {fmt_qty(pos.qty)}주 · 평단 {fmt_price(pos.avg_cost, cur)} 대비 "
            f"<b>{m['pnl_pct']:+.2f}%</b> · 평가손익 {signed_money(m['pnl'], cur)}"
        )
        lv = []
        tgt = pos.resolved_target()
        stp = pos.resolved_stop()
        if tgt:
            lv.append(f"🎯 목표 {fmt_price(tgt, cur)} ({(tgt / pos.avg_cost - 1) * 100:+.1f}%)")
        if stp:
            lv.append(f"🛑 손절 {fmt_price(stp, cur)} ({(stp / pos.avg_cost - 1) * 100:+.1f}%)")
        if lv:
            lines.append("    " + " · ".join(lv))

        t = totals.setdefault(cur, {"value": 0.0, "cost": 0.0, "prev": 0.0, "has_prev": True})
        t["value"] += m["value"]
        t["cost"] += m["cost"]
        if m["prev_value"] is not None:
            t["prev"] += m["prev_value"]
        else:
            t["prev"] += m["value"]
            t["has_prev"] = False

    for cur, t in totals.items():
        if t["cost"] <= 0:
            continue
        label = "국내" if cur == "KRW" else "해외"
        pnl = t["value"] - t["cost"]
        pct = pnl / t["cost"] * 100
        day = f" · 오늘 {(t['value'] / t['prev'] - 1) * 100:+.2f}%" if t["prev"] and t["has_prev"] else ""
        lines.append(
            f"<b>합계({label})</b> {fmt_price(t['value'], cur)} · "
            f"평가손익 {signed_money(pnl, cur)} ({pct:+.2f}%){day}"
        )
    return lines


def format_level_alert(alert: dict) -> str:
    pos: Position = alert["position"]
    cur = pos.currency
    m = position_metrics(pos, alert["price"], alert.get("change_pct"))
    if alert["kind"] == "target":
        head = f"🎯 <b>목표가 도달</b> — {esc(pos.name)}"
        level = pos.resolved_target()
        label = "목표"
        tip = "💡 분할 익절을 검토해 볼 구간입니다."
    else:
        head = f"🛑 <b>손절가 도달</b> — {esc(pos.name)}"
        level = pos.resolved_stop()
        label = "손절"
        tip = "⚠️ 손실 관리 계획을 확인해 볼 구간입니다."
    lines = [
        head,
        f"현재 {fmt_price(alert['price'], cur)} ({alert.get('change_pct', 0) or 0:+.2f}%) · {label} {fmt_price(level, cur)}",
        f"평단 {fmt_price(pos.avg_cost, cur)} 대비 <b>{m['pnl_pct']:+.2f}%</b> · 평가손익 {signed_money(m['pnl'], cur)}",
        tip,
    ]
    return "\n".join(lines)


def format_surge_alert(alert: dict) -> str:
    q = alert["quote"]
    cur = "USD" if market_of(alert["ticker"]) == "US" else "KRW"
    up = alert["direction"] == "up"
    icon = "🚀" if up else "💥"
    label = "급등" if up else "급락"
    lines = [
        f"{icon} <b>{label} 알림</b> — {esc(alert['name'])} <b>{q['change_pct']:+.2f}%</b>",
        f"현재 {fmt_price(q['price'], cur)} · 기준 ±{alert['threshold']:.1f}%",
    ]
    pos = alert.get("position")
    if pos:
        m = position_metrics(pos, q["price"], q["change_pct"])
        lines.append(
            f"보유 {fmt_qty(pos.qty)}주 · 평단 대비 <b>{m['pnl_pct']:+.2f}%</b> "
            f"· 평가손익 {signed_money(m['pnl'], cur)}"
        )
    return "\n".join(lines)


# ── 알림 판정 (순수 함수) ──────────────────────────────────
def evaluate_level_alerts(portfolio: Portfolio, quotes: dict, flags: dict) -> list[dict]:
    """목표가/손절가 도달 알림을 판정하고 flags(상태)를 갱신한다.

    구간 진입 시 1회 알림. 구간을 벗어나면 flags를 지워 다음 진입 때 다시 알린다.
    """
    alerts: list[dict] = []
    for pos in portfolio.positions:
        q = quotes.get(pos.ticker)
        if not q or not q.get("price"):
            continue
        price = float(q["price"])
        chg = q.get("change_pct")

        tgt = pos.resolved_target()
        tkey = f"{pos.ticker}:target"
        if tgt is not None:
            if price >= tgt:
                if not flags.get(tkey):
                    alerts.append({"kind": "target", "position": pos, "price": price,
                                   "change_pct": chg, "level": tgt})
                    flags[tkey] = True
            else:
                flags.pop(tkey, None)

        stp = pos.resolved_stop()
        skey = f"{pos.ticker}:stop"
        if stp is not None:
            if price <= stp:
                if not flags.get(skey):
                    alerts.append({"kind": "stop", "position": pos, "price": price,
                                   "change_pct": chg, "level": stp})
                    flags[skey] = True
            else:
                flags.pop(skey, None)

    # 판매 등으로 포트폴리오에서 빠진 종목의 플래그 정리
    valid = {f"{p.ticker}:target" for p in portfolio.positions} | {f"{p.ticker}:stop" for p in portfolio.positions}
    for k in list(flags.keys()):
        if k not in valid:
            flags.pop(k, None)
    return alerts


def check_surge_alerts(quotes: dict, surge_state: dict, now: datetime,
                       portfolio: Portfolio | None = None,
                       thresholds: dict | None = None) -> list[dict]:
    """급등락 알림 판정. 종목·방향·날짜당 1회.

    surge_state(dict)를 제자리에서 갱신하고, 오늘 날짜가 아닌 키는 정리한다.
    """
    today = session_date(now, "KR")  # 알림 중복 방지 키는 KST 날짜 기준
    for k in list(surge_state.keys()):
        if not str(k).endswith(today) and f":{today}:" not in str(k):
            surge_state.pop(k, None)

    thr_map = {**DEFAULT_SURGE_PCT, **((portfolio.surge_pct if portfolio else {}) or {}),
               **{str(k).upper(): v for k, v in (thresholds or {}).items()}}
    alerts: list[dict] = []
    for ticker, q in quotes.items():
        chg = q.get("change_pct")
        if chg is None:
            continue
        mkt = market_of(ticker)
        thr = float(thr_map.get(mkt, DEFAULT_SURGE_PCT[mkt]))
        direction = "up" if chg >= thr else ("down" if chg <= -thr else None)
        if not direction:
            continue
        key = f"{ticker}:{today}:{direction}"
        if surge_state.get(key):
            continue
        surge_state[key] = True
        alerts.append({
            "ticker": ticker,
            "name": (q.get("name") or (portfolio.get(ticker).name if portfolio and portfolio.get(ticker) else ticker)),
            "quote": q, "direction": direction, "threshold": thr,
            "position": portfolio.get(ticker) if portfolio else None,
        })
    return alerts
