# -*- coding: utf-8 -*-
"""
morning_brief_gha.py — 매일 07:50 KST 아침 브리핑
간밤 미국 시황 + 내 보유종목 수익률 + 주요 뉴스 + 전 종목 점수 + 오늘 주목 종목.

- 같은 날 중복 발송 방지 (morning_state.json, Actions 캐시로 복원)
- GitHub Actions 크론이 늦게 떠도 한 번만 발송
"""
import json
import os
import sys
from datetime import datetime, timezone

sys.stdout.reconfigure(encoding="utf-8")

from botlib.market import (  # noqa: E402
    KST, WATCHLIST, analyze_ticker, market_of,
)
from botlib.news import (  # noqa: E402
    NEWS_QUERIES_MORNING, fetch_news, importance_icon,
)
from botlib.portfolio import (  # noqa: E402
    fmt_price, load_portfolio, portfolio_summary_lines, position_metrics,
)
from botlib.telegram import Telegram, esc  # noqa: E402

STATE_FILE = os.environ.get("MORNING_STATE_FILE", "morning_state.json")
WEEKDAYS = "월화수목금토일"
US_OVERNIGHT = [("SOXL", "SOXL"), ("KORU", "KORU"), ("NVDA", "엔비디아"), ("MU", "마이크론"), ("AMD", "AMD")]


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
    return {}


def save_state(state: dict, path: str | None = None) -> None:
    path = path or STATE_FILE
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def _analyze_all(tickers, portfolio) -> dict:
    results = {}
    for t in tickers:
        pos = portfolio.get(t) if portfolio else None
        name = pos.name if pos else WATCHLIST.get(t, t)
        print(f"  [{name}]...", flush=True)
        r = analyze_ticker(t, name)
        if r:
            results[t] = r
    return results


def build_message(now: datetime, results: dict, news: list, portfolio) -> str:
    kst = now.astimezone(KST)
    wd = WEEKDAYS[kst.weekday()]
    lines = [f"🌅 <b>[아침 브리핑] {kst.strftime('%m/%d')}({wd}) {kst.strftime('%H:%M')} KST</b>"]

    # ① 간밤 미국 시황
    lines.append("\n<b>① 간밤 미국 시황</b>")
    for tk, nm in US_OVERNIGHT:
        r = results.get(tk)
        if not r:
            continue
        icon = "🟢" if r["change_pct"] > 0 else ("🔴" if r["change_pct"] < 0 else "⚪")
        extra = ""
        pos = portfolio.get(tk) if portfolio else None
        if pos:
            m = position_metrics(pos, r["price"], r["change_pct"])
            extra = f" | 평단 대비 <b>{m['pnl_pct']:+.1f}%</b>"
        lines.append(f"  {icon} {esc(nm)}: ${r['price']:.2f} ({r['change_pct']:+.2f}%){extra}")

    # ② 내 보유종목
    if portfolio and portfolio.positions:
        lines.append("\n<b>② 내 보유종목</b>")
        lines.extend(portfolio_summary_lines(portfolio, results, now, title="보유종목 수익률"))

    # ③ 주요 뉴스
    lines.append("\n<b>③ 주요 뉴스 (중요도 순)</b>")
    if news:
        for n in news:
            title = n["title"]
            short = title if len(title) <= 70 else title[:70] + "…"
            lines.append(f"  {importance_icon(n['importance'])} {esc(short)}")
    else:
        lines.append("  📰 최근 주요 뉴스 없음")

    # ④ 전 종목 점수 스캔
    lines.append("\n<b>④ 종목 스캔</b>  <i>[+40 이상=강매수 / +30=매수 / -30=매도 / -40 이하=강매도 / 나머지=관망]</i>")
    ordered = sorted(
        ((r["name"], t, r) for t, r in results.items() if t in WATCHLIST),
        key=lambda x: -abs(x[2]["score"]),
    )
    for name, t, r in ordered:
        icon = {"BUY": "📈", "SELL": "📉", "HOLD": "➖"}.get(r["action"], "➖")
        cur = "USD" if market_of(t) == "US" else "KRW"
        score_str = f"+{r['score']}" if r["score"] >= 0 else str(r["score"])
        lines.append(
            f"  {icon} {esc(name)}: <b>{score_str}점</b>  {fmt_price(r['price'], cur)} ({r['change_pct']:+.2f}%)"
        )

    # ⑤ 강한 신호 종목 상세
    strong = [(nm, tk, r) for nm, tk, r in ordered if abs(r["score"]) >= 40]
    if strong:
        lines.append(f"\n<b>⑤ 오늘 주목 종목 ({len(strong)}개)</b>")
        for name, t, r in strong[:4]:
            icon = {"BUY": "📈", "SELL": "📉", "HOLD": "➖"}.get(r["action"], "➖")
            lines.append(
                f"  {icon} <b>{esc(name)}</b> <code>{r['action']}</code> 점수 {r['score']:+d} · "
                f"RSI {r['rsi']} · ADX {r['adx']}"
            )

    lines.append("\n📌 한국장 09:00~15:30 KST · 미국장 22:30 KST(서머타임 21:30)")
    lines.append("💬 종목명 보내면 즉시 분석 · '시황' 전체 스캔 · '포트폴리오' 보유종목")
    return "\n".join(lines)


def run(now: datetime | None = None, tg: Telegram | None = None,
        force: bool = False, portfolio=None, state_path: str | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    tg = tg or Telegram()
    if portfolio is None:
        portfolio = load_portfolio()
    state = load_state(state_path)

    kst = now.astimezone(KST)
    today = kst.strftime("%Y-%m-%d")
    print(f"[{kst.strftime('%H:%M')} KST] 아침 브리핑 시작", flush=True)

    if not force and state.get("last_date") == today:
        print(f"  오늘({today}) 브리핑은 이미 발송됨 — 생략", flush=True)
        return state

    tickers = list(WATCHLIST.keys())
    if portfolio:
        for t in portfolio.tickers():
            if t not in tickers:
                tickers.append(t)

    results = _analyze_all(tickers, portfolio)
    news = fetch_news(NEWS_QUERIES_MORNING, max_age_hours=14, top_n=5, max_zero=2, now=now)
    msg = build_message(now, results, news, portfolio)

    ok = tg.send(msg)
    sent = ok or not getattr(tg, "configured", True)
    if sent:
        state["last_date"] = today
        state["last_sent_at"] = kst.isoformat()
        save_state(state, state_path)
        print("아침 브리핑 완료", flush=True)
    else:
        print("아침 브리핑 전송 실패 — 다음 트리거에서 재시도", flush=True)
    return state


def main():
    force = os.environ.get("FORCE_BRIEF", "").strip().lower() in ("1", "true", "yes")
    run(force=force)


if __name__ == "__main__":
    main()
