# -*- coding: utf-8 -*-
"""
market_close_gha.py — 장 마감 요약 (한국장 15:40 KST / 미국장 05:10 KST)

- 지수 등락 + 내 보유종목 수익률 + 관심종목 상승/하락 + 신호 요약
- 하루 한 번만 발송 (close_state.json, Actions 캐시로 복원)
- MARKET 환경변수: KR / US / AUTO
"""
import json
import os
import sys
from datetime import datetime, timezone

sys.stdout.reconfigure(encoding="utf-8")

from botlib.market import (  # noqa: E402
    KST, WATCHLIST, analyze_ticker, get_quote, market_of, session_date,
)
from botlib.portfolio import (  # noqa: E402
    fmt_price, load_portfolio, portfolio_summary_lines,
)
from botlib.telegram import Telegram, esc  # noqa: E402

STATE_FILE = os.environ.get("CLOSE_STATE_FILE", "close_state.json")
WEEKDAYS = "월화수목금토일"

INDICES = {
    "KR": [("^KS11", "코스피"), ("^KQ11", "코스닥")],
    "US": [("^GSPC", "S&P500"), ("^IXIC", "나스닥"), ("^SOX", "필라델피아 반도체")],
}
MARKET_LABEL = {"KR": "🇰🇷 한국장 마감 요약", "US": "🇺🇸 미국장 마감 요약"}
# 크론이 크게 지연돼 엉뚱한 시간에 도착하면 발송하지 않기 위한 KST 허용 시간대
KST_WINDOW = {"KR": (15, 22), "US": (4, 12)}


def load_state(path: str | None = None) -> dict:
    path = path or STATE_FILE
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    return d
        except Exception:
            pass
    return {"sent": {}}


def save_state(state: dict, path: str | None = None) -> None:
    path = path or STATE_FILE
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def resolve_market(now: datetime, market_env: str | None = None) -> str:
    m = str(market_env or "AUTO").strip().upper()
    if m in ("KR", "US"):
        return m
    h = now.astimezone(KST).hour
    return "KR" if 12 <= h < 24 else "US"


def build_message(market: str, now: datetime, index_quotes: dict,
                  results: dict, portfolio) -> str:
    kst = now.astimezone(KST)
    wd = WEEKDAYS[kst.weekday()]
    lines = [
        f"🔔 <b>{MARKET_LABEL[market]}</b> · "
        f"{kst.strftime('%m/%d')}({wd}) {kst.strftime('%H:%M')} KST"
    ]

    # ① 지수
    idx_parts = []
    for tk, nm in INDICES.get(market, []):
        q = index_quotes.get(tk)
        if not q:
            continue
        icon = "📈" if q["change_pct"] > 0 else ("📉" if q["change_pct"] < 0 else "➖")
        idx_parts.append(f"{icon} {esc(nm)} {q['price']:,.2f} ({q['change_pct']:+.2f}%)")
    if idx_parts:
        lines.append("  " + " · ".join(idx_parts))

    # ② 내 보유종목 (해당 시장만)
    mkt_positions = [p for p in (portfolio.positions if portfolio else []) if market_of(p.ticker) == market]
    if mkt_positions:
        from botlib.portfolio import Portfolio
        lines.append("\n<b>📊 내 보유종목</b>")
        lines.extend(portfolio_summary_lines(Portfolio(mkt_positions), results, now, title="보유종목 마감 기준"))

    # ③ 관심종목 상승/하락 (해당 시장)
    mkt_results = [(t, r) for t, r in results.items() if t in WATCHLIST and market_of(t) == market]
    movers = sorted(mkt_results, key=lambda kv: kv[1]["change_pct"], reverse=True)
    if movers:
        lines.append("\n<b>📌 관심종목 등락</b>")
        ups = [k for k in movers if k[1]["change_pct"] > 0][:4]
        downs = [k for k in reversed(movers) if k[1]["change_pct"] < 0][:4]
        if ups:
            lines.append("  🔥 상승: " + " · ".join(
                f"{esc(r['name'])} <b>{r['change_pct']:+.2f}%</b>" for _, r in ups))
        if downs:
            lines.append("  🧊 하락: " + " · ".join(
                f"{esc(r['name'])} <b>{r['change_pct']:+.2f}%</b>" for _, r in downs))
        if not ups and not downs:
            lines.append("  ➖ 전 종목 보합권")

    # ④ 신호 요약
    signals = [(t, r) for t, r in mkt_results if abs(r["score"]) >= 30]
    signals.sort(key=lambda kv: -abs(kv[1]["score"]))
    lines.append("\n<b>⭐ 신호 요약</b> (|점수| ≥ 30)")
    if signals:
        for _, r in signals[:6]:
            icon = "📈" if r["action"] == "BUY" else ("📉" if r["action"] == "SELL" else "➖")
            lines.append(f"  {icon} {esc(r['name'])} <b>{r['score']:+d}점</b> · RSI {r['rsi']} · ADX {r['adx']}")
    else:
        lines.append("  뚜렷한 신호 없음")

    lines.append("\n💬 '시황' 전체 스캔 · '포트폴리오' 수익률 · 종목명 입력 시 즉시 분석")
    return "\n".join(lines)


def run(market: str | None = None, now: datetime | None = None,
        tg: Telegram | None = None, force: bool = False,
        portfolio=None, state_path: str | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    tg = tg or Telegram()
    if portfolio is None:
        portfolio = load_portfolio()
    state = load_state(state_path)
    sent = dict(state.get("sent", {}))

    mkt = resolve_market(now, market)
    kst = now.astimezone(KST)
    print(f"[{kst.strftime('%H:%M')} KST] 장 마감 요약 시작 ({mkt})", flush=True)

    lo, hi = KST_WINDOW[mkt]
    if not force and not (lo <= kst.hour < hi):
        print(f"  {mkt} 마감 요약 허용 시간대({lo}~{hi}시 KST) 아님 — 생략", flush=True)
        return state

    key = session_date(now, mkt)
    if not force and sent.get(mkt) == key:
        print(f"  {mkt} {key} 마감 요약은 이미 발송됨 — 생략", flush=True)
        return state

    # 지수
    index_quotes = {}
    for tk, _ in INDICES.get(mkt, []):
        q = get_quote(tk)
        if q:
            index_quotes[tk] = q

    # 관심종목 + 보유종목(해당 시장)
    tickers = [t for t in WATCHLIST if market_of(t) == mkt]
    if portfolio:
        for t in portfolio.tickers(mkt):
            if t not in tickers:
                tickers.append(t)

    results = {}
    for t in tickers:
        pos = portfolio.get(t) if portfolio else None
        name = pos.name if pos else WATCHLIST.get(t, t)
        print(f"  [{name}]...", flush=True)
        r = analyze_ticker(t, name)
        if r:
            results[t] = r

    if not results and not index_quotes:
        print("  시세 데이터 없음 — 발송 생략", flush=True)
        return state

    msg = build_message(mkt, now, index_quotes, results, portfolio)
    ok = tg.send(msg)
    sent_ok = ok or not getattr(tg, "configured", True)
    if sent_ok:
        sent[mkt] = key
        state["sent"] = sent
        state["last_sent_at"] = kst.isoformat()
        save_state(state, state_path)
        print("마감 요약 완료", flush=True)
    else:
        print("마감 요약 전송 실패 — 다음 트리거에서 재시도", flush=True)
    return state


def main():
    force = os.environ.get("FORCE_CLOSE", "").strip().lower() in ("1", "true", "yes")
    run(market=os.environ.get("MARKET", "AUTO"), force=force)


if __name__ == "__main__":
    main()
