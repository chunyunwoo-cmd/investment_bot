# investment_bot

관심 종목 기술적 지표 스캔 + 텔레그램 알림 + 보유종목 수익률/목표가·손절가 알림을
GitHub Actions에서 서버 없이(PC 없이) 돌리는 투자 보조 봇입니다.

> 이 저장소는 **공개(public)** 저장소입니다. 봇 토큰, 채팅 ID, 보유 수량·평단가 같은
> 개인 정보는 절대 코드·커밋에 넣지 말고 **GitHub Secrets**로만 주입하세요.

## 워크플로

| 워크플로 | 실행 시각(KST) | 하는 일 |
|---|---|---|
| `.github/workflows/market_monitor.yml` | 매 10분 (크론) | 텔레그램 명령 응답, 장중 신호 체크, 보유종목 목표/손절·급등락 알림, 속보 뉴스 |
| `.github/workflows/morning_brief.yml` | 07:50 (백업 08:00) | 아침 브리핑: 간밤 미국 시황, 보유종목 수익률, 주요 뉴스, 종목 스캔 |
| `.github/workflows/market_close.yml` | 15:40 · 05:10 | 장 마감 요약: 지수, 보유종목, 관심종목 등락, 신호 요약 |
| `.github/workflows/tests.yml` | PR/push | 단위 테스트(pytest) |

- 정규장 시간(한국 09:00~15:30 KST, 미국 09:30~16:00 ET, 미국 서머타임 자동 반영)에만
  해당 시장 종목의 신호를 체크합니다. 주말에는 돌지 않습니다.
- 아침 브리핑·마감 요약·급등락 알림은 하루 한 번만 발송됩니다.
- GitHub Actions의 `schedule` 크론은 부하에 따라 수십 분~수 시간 지연될 수 있습니다.
  (지연돼도 중복 발송되지 않게 상태 파일을 캐시로 복원합니다.)

## GitHub Secrets 설정

저장소 → **Settings → Secrets and variables → Actions → New repository secret**

| Secret | 필수 | 설명 |
|---|---|---|
| `TG_BOT_TOKEN` | ✅ | Telegram BotFather가 준 봇 토큰 |
| `TG_CHAT_ID` | ✅ | 알림 받을 채팅 ID. **이 ID의 메시지에만 봇이 응답합니다.** |
| `PORTFOLIO_JSON` | 권장 | 보유종목 JSON (아래 참고). 없으면 수익률·목표/손절 알림만 꺼짐 |
| `KORU_AVG_COST` | 선택 | 구버전 호환: KORU 평단가(달러). `PORTFOLIO_JSON`에 KORU가 있으면 그 값 사용 |

### `PORTFOLIO_JSON` 형식

`portfolio.example.json` 참고. 값은 예시이므로 실제 수량·평단가로 채워 Secret에 저장하세요.

```json
{
  "positions": [
    {"ticker": "005930.KS", "name": "삼성전자", "qty": 10, "avg_cost": 70000,
     "target_price": 90000, "stop_price": 60000},
    {"ticker": "SOXL", "qty": 5, "avg_cost": 30.0, "target_pct": 20, "stop_pct": -12}
  ],
  "surge_pct": {"KR": 3.0, "US": 5.0}
}
```

- `ticker`: yfinance 티커 (코스피 `.KS`, 코스닥 `.KQ`, 미국은 접미사 없음). 6자리 숫자 코드는 `.KS`로 간주.
- `qty`, `avg_cost`: 필수. `avg_cost`는 통화 단위(국내 원, 해외 달러).
- `target_price`/`stop_price`(절대 가격) 또는 `target_pct`/`stop_pct`(평단 대비 %) 중 아무거나.
- `name`은 생략 시 티커로 표시.
- `surge_pct`: 급등락 알림 기준(%). 기본 국내 3%, 해외 5%.
- `PORTFOLIO_JSON`이 잘못된 JSON이어도 봇은 계속 동작하며, 로그에 값 없이 오류만 남깁니다.

## 텔레그램 명령

| 입력 | 응답 |
|---|---|
| `시황` / `전체` / `스캔` | 관심종목(+보유종목) 전체 점수 스캔 |
| `포트폴리오` / `수익률` / `보유종목` | 보유종목 현재가·평단 대비 수익률·평가손익 요약 |
| `뉴스` / `속보` | 최근 3시간 한국어 뉴스 (중요도 순) |
| `삼성전자`, `SK하이닉스`, `SOXL`, `NVDA`, `005930` 등 | 해당 종목 즉시 분석 (보유종목이면 평단·목표·손절 표시) |
| `도움` | 사용법 |

## 알림 규칙

- **신호 알림**: 종합점수 |40| 이상 & ADX 18 이상. 같은 방향은 30분 쿨다운.
- **보유종목 목표/손절**: 목표가 이상 또는 손절가 이하 도달 시 1회. 구간을 벗어나면 재무장.
- **급등락**: 관심종목·보유종목이 기준 이상 등락 시 종목·방향·날짜당 1회.
- **속보 뉴스**: 새 제목만, 중요도 키워드 순 상위 5건.
- **아침 브리핑**: 07:50 KST, 하루 1회.
- **장 마감 요약**: 한국장 15:40 / 미국장 05:10 KST, 시장별 하루 1회.

## 파일 구조

```
market_bot_gha.py      10분 봇 (명령 응답, 신호, 보유종목 알림, 뉴스)
morning_brief_gha.py   아침 브리핑
market_close_gha.py    장 마감 요약
botlib/
  telegram.py          텔레그램 클라이언트 (HTML, 분할, 재시도, 토큰 마스킹)
  market.py            관심종목, 지표 계산, 장 시간 판별, yfinance 래퍼
  portfolio.py         PORTFOLIO_JSON 로드, 수익률 계산, 목표/손절/급등락 판정
  news.py              Google News RSS 수집·중요도 정렬
tests/                 pytest 단위 테스트 (네트워크 불필요)
koru_monitor_gha.py    (구) KORU 단독 모니터 — 현재 워크플로에서 사용 안 함
main.py, agents/, dashboard/  (구) 로컬 PC용 앱
```

## 로컬에서 테스트

```bash
pip install pandas numpy requests pytest
python -m pytest -q
```

실제 실행(네트워크 필요):

```bash
# 환경변수 없이 돌리면 텔레그램 대신 콘솔에 메시지를 출력합니다.
python market_bot_gha.py
```

## 보안 메모

- 과거 커밋(`ef6363e`, `415b238`)의 `config.yaml`에 텔레그램 봇 토큰과 채팅 ID가 포함돼
  있었습니다(커밋 `a45207f`에서 추적 해제했지만 Git 히스토리에는 남아 있음).
  노출된 봇 토큰은 BotFather에서 **재발급(Revoke)** 하고 GitHub Secret을 새 값으로 갱신하세요.
- 보유 평단가 기본값이 코드에 하드코딩돼 있던 부분도 제거했습니다. 포트폴리오는
  `PORTFOLIO_JSON` Secret으로만 주입하세요.
- 텔레그램 API 오류 메시지에 URL(봇 토큰)이 찍히지 않도록 토큰을 마스킹해 출력합니다.
