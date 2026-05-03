# US Auto Trader

미국 주식 종목을 자동 분석하고 페이퍼 트레이딩(가상 매수)을 수행하는 Python 스크립트.
`yfinance`로 데이터를 가져와 기술적·펀더멘탈·상대강도 3개 팩터로 점수화하고,
기준 점수 이상이면 SQLite DB에 매수 기록을 남깁니다. 텔레그램 알림도 지원.

> **Disclaimer**: 본 도구는 학습 / 백테스트 / 페이퍼 트레이딩 용도이며, 실제 투자 권유가 아닙니다.
> 투자 손실에 대한 책임은 사용자 본인에게 있습니다.

## 주요 기능

- **자동 분석**: RSI(14, Wilder), MACD, 20/50일 이동평균 배열, PER, 매출성장률, ROE, SPY 대비 상대강도
- **점수 산정**: 기술적(40%) + 펀더멘탈(35%) + 상대강도(25%) 가중합으로 0~100점 산출, A~F 등급 분류
- **페이퍼 트레이딩**: 기준 점수 이상 종목을 자동 매수 → SQLite에 기록 / 평균단가 업데이트
- **리포트**: 콘솔 + JSON 파일 + (옵션) 텔레그램 알림
- **자동 실행**: macOS launchd 또는 Linux cron으로 매일 정해진 시각에 실행

## 설치

```bash
pip3 install yfinance requests
```

`requests`는 `yfinance`가 이미 의존성으로 설치하므로 별도 설치 불필요한 경우가 많음.

## 실행

```bash
# 기본 (AAPL, MSFT, NVDA / 예산 $10,000 / 60점 이상 매수)
python3 us_auto_trader.py

# 종목 지정
python3 us_auto_trader.py TSLA AMZN GOOGL

# 예산 변경
python3 us_auto_trader.py --budget 5000

# 매수 기준 점수 변경
python3 us_auto_trader.py --threshold 70
```

## 점수 / 등급 기준

| 점수 | 등급 | 판정 |
|------|------|------|
| 75+ | A | 적극 매수 |
| 60-74 | B | 매수 |
| 45-59 | C | 관망 |
| 30-44 | D | 주의 |
| ~29 | F | 매도 |

## 출력 파일

| 파일 | 내용 |
|------|------|
| `trading_history.db` | SQLite — `trades` (전체 매수 이력), `portfolio` (현재 보유) |
| `latest_analysis.json` | 가장 최근 실행의 분석 결과와 매수 내역 |
| `trade_log.txt` | (자동 실행 시) 누적 실행 로그 |

세 파일 모두 `.gitignore`로 제외되어 있음 — 개인 매매 기록이므로 절대 커밋하지 말 것.

## 텔레그램 알림 (선택)

`@BotFather`에서 봇 생성 → 토큰 발급 → 본인 chat_id 확인 후 환경변수 설정.

```bash
export TELEGRAM_BOT_TOKEN="123456:ABC..."
export TELEGRAM_CHAT_ID="987654321"
python3 us_auto_trader.py
```

본인의 chat_id는 봇에게 `/start` 보낸 후 다음 URL을 호출하면 응답 JSON에서 확인 가능:

```
https://api.telegram.org/bot<TOKEN>/getUpdates
```

환경변수가 없으면 알림은 자동으로 스킵됩니다 (콘솔 출력은 정상).

## 자동 실행 (macOS launchd)

매일 오전 9시에 실행 + 로그를 `trade_log.txt`에 append:

```xml
<!-- ~/Library/LaunchAgents/com.example.usautotrader.plist -->
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.example.usautotrader</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/python3</string>
        <string>/path/to/us_auto_trader.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>/path/to</string>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key><integer>9</integer>
        <key>Minute</key><integer>0</integer>
    </dict>
    <key>StandardOutPath</key>
    <string>/path/to/trade_log.txt</string>
    <key>StandardErrorPath</key>
    <string>/path/to/trade_log.txt</string>
</dict>
</plist>
```

```bash
launchctl load ~/Library/LaunchAgents/com.example.usautotrader.plist
launchctl start com.example.usautotrader   # 즉시 1회 실행 (테스트용)
```

launchd는 셸 환경변수를 상속하지 않으므로, 텔레그램 알림이 필요하면 plist에
`<key>EnvironmentVariables</key>` 블록을 추가해야 합니다.

## 자동 실행 (Linux cron)

```cron
0 9 * * * cd /path/to && /usr/bin/python3 us_auto_trader.py >> trade_log.txt 2>&1
```

## 동작 흐름

```
fetch_stock_data(ticker)
  ├─ yfinance로 6개월 종가 → RSI / MACD / MA / PER / 매출성장 / ROE / SPY 상대강도 계산
  └─ StockData 데이터클래스로 반환

calculate_score(data)
  ├─ tech(0~100) * 0.40 + fund(0~100) * 0.35 + rs(20~90) * 0.25
  └─ score → grade / action 결정

execute_paper_trade(conn, data, budget, threshold)
  ├─ score >= threshold이면 int(budget / price)주 매수
  ├─ trades 테이블 INSERT
  └─ portfolio 평균단가 업데이트

print_analysis_report / print_trade_report / print_portfolio
send_telegram_notification(results, trades)   # 환경변수 있을 때만
```

## License

MIT
