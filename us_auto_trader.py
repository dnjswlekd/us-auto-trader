"""US stock auto-analyzer & paper trader.

Usage:
    python us_auto_trader.py                    # 기본 (AAPL MSFT NVDA, 예산 $10,000)
    python us_auto_trader.py TSLA AMZN GOOGL    # 종목 지정
    python us_auto_trader.py --budget 5000      # 예산 변경
    python us_auto_trader.py --threshold 70     # 70점 이상만 매수
"""
import argparse
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta
from dataclasses import dataclass, asdict

import requests
import yfinance as yf


_SPY_CACHE = None


def get_spy_history():
    """Fetch SPY history once per process and reuse it (avoids 429s)."""
    global _SPY_CACHE
    if _SPY_CACHE is None:
        try:
            _SPY_CACHE = yf.Ticker("SPY").history(period="2mo")["Close"]
        except Exception as e:
            print(f"⚠️  SPY 데이터 로드 실패: {e}")
            _SPY_CACHE = None
    return _SPY_CACHE


DEFAULT_TICKERS = ["AAPL", "MSFT", "NVDA"]
TOTAL_BUDGET = 10_000
BUY_SCORE_THRESHOLD = 60
DB_PATH = "trading_history.db"


@dataclass
class StockData:
    ticker: str
    price: float = 0.0
    change_pct: float = 0.0
    rsi: float = 50.0
    macd_signal: str = "중립"
    ma_trend: str = "중립"
    per: float = 0.0
    revenue_growth: float = 0.0
    roe: float = 0.0
    rs_vs_spy: float = 0.0
    score: float = 0.0
    grade: str = "C"
    action: str = "관망"


def fetch_stock_data(ticker: str) -> StockData:
    data = StockData(ticker=ticker)

    try:
        stock = yf.Ticker(ticker)
        hist = stock.history(period="6mo")

        if hist.empty or len(hist) < 2:
            return data

        close = hist["Close"]
        data.price = float(close.iloc[-1])
        data.change_pct = float((close.iloc[-1] / close.iloc[-2] - 1) * 100)

        # RSI (14, Wilder's smoothing)
        try:
            delta = close.diff()
            gain = delta.where(delta > 0, 0).ewm(alpha=1 / 14, adjust=False).mean()
            loss = (-delta.where(delta < 0, 0)).ewm(alpha=1 / 14, adjust=False).mean()
            rs = gain / loss
            rsi_series = (100 - (100 / (1 + rs))).dropna()
            data.rsi = round(float(rsi_series.iloc[-1]), 1) if not rsi_series.empty else 50.0
        except Exception:
            pass

        # MACD
        try:
            ema12 = close.ewm(span=12, adjust=False).mean()
            ema26 = close.ewm(span=26, adjust=False).mean()
            macd = ema12 - ema26
            signal = macd.ewm(span=9, adjust=False).mean()
            histogram = macd - signal
            curr = histogram.iloc[-1]
            prev = histogram.iloc[-2]
            if prev <= 0 < curr:
                data.macd_signal = "상승전환"
            elif prev >= 0 > curr:
                data.macd_signal = "하락전환"
            elif curr > 0:
                data.macd_signal = "상승"
            elif curr < 0:
                data.macd_signal = "하락"
            else:
                data.macd_signal = "중립"
        except Exception:
            pass

        # MA trend (20/50)
        try:
            ma20 = close.rolling(window=20).mean().iloc[-1]
            ma50 = close.rolling(window=50).mean().iloc[-1]
            price = data.price
            if price > ma20 > ma50:
                data.ma_trend = "정배열"
            elif price < ma20 < ma50:
                data.ma_trend = "역배열"
            else:
                data.ma_trend = "중립"
        except Exception:
            pass

        # Fundamentals (double-defensive: .get(key, 0) AND `or 0` for None values)
        try:
            info = stock.info or {}
            if not info:
                print(f"  ⚠️  {ticker}: stock.info 가 비어 있음 (yfinance 응답 없음)")
            trailing_pe = info.get("trailingPE", 0) or 0
            forward_pe = info.get("forwardPE", 0) or 0
            rev_growth = info.get("revenueGrowth", 0) or 0
            roe_raw = info.get("returnOnEquity", 0) or 0

            missing = [
                k for k, v in {
                    "trailingPE": info.get("trailingPE"),
                    "revenueGrowth": info.get("revenueGrowth"),
                    "returnOnEquity": info.get("returnOnEquity"),
                }.items() if v is None
            ]
            if missing:
                print(f"  ⚠️  {ticker}: 누락 펀더멘탈 필드 {missing}")

            data.per = float(trailing_pe or forward_pe or 0)
            data.revenue_growth = float(rev_growth * 100)
            data.roe = float(roe_raw * 100)
        except Exception as e:
            print(f"  ⚠️  {ticker}: 펀더멘탈 처리 오류 {e}")

        # Relative strength vs SPY (20-day return diff) — uses cached SPY
        try:
            if len(close) >= 21:
                stock_ret = (close.iloc[-1] / close.iloc[-21] - 1) * 100
                spy_hist = get_spy_history()
                if spy_hist is not None and len(spy_hist) >= 21:
                    spy_ret = (spy_hist.iloc[-1] / spy_hist.iloc[-21] - 1) * 100
                    data.rs_vs_spy = float(stock_ret - spy_ret)
        except Exception:
            pass

    except Exception:
        return data

    return data


def calculate_score(data: StockData) -> StockData:
    # Technical score
    tech = 50.0
    if data.rsi < 30:
        tech += 15
    elif data.rsi < 45:
        tech += 10
    elif data.rsi > 70:
        tech -= 5

    if data.macd_signal == "상승전환":
        tech += 15
    elif data.macd_signal == "상승":
        tech += 8
    elif data.macd_signal == "하락전환":
        tech -= 10
    elif data.macd_signal == "하락":
        tech -= 5

    if data.ma_trend == "정배열":
        tech += 15
    elif data.ma_trend == "역배열":
        tech -= 10

    tech = max(0, min(100, tech))

    # Fundamental score
    fund = 50.0
    if data.per < 0:
        fund -= 15
    elif data.per <= 15:
        fund += 15
    elif data.per <= 25:
        fund += 10
    elif data.per > 40:
        fund -= 10

    if data.revenue_growth > 20:
        fund += 15
    elif data.revenue_growth > 10:
        fund += 10
    elif data.revenue_growth > 0:
        fund += 5
    elif data.revenue_growth < 0:
        fund -= 10

    if data.roe > 20:
        fund += 10
    elif data.roe >= 10:
        fund += 5
    elif data.roe < 0:
        fund -= 10

    fund = max(0, min(100, fund))

    # Relative strength score
    if data.rs_vs_spy > 10:
        rs = 90
    elif data.rs_vs_spy > 5:
        rs = 75
    elif data.rs_vs_spy > 0:
        rs = 60
    elif data.rs_vs_spy > -5:
        rs = 40
    else:
        rs = 20

    score = tech * 0.40 + fund * 0.35 + rs * 0.25

    if score >= 75:
        grade, action = "A", "적극 매수"
    elif score >= 60:
        grade, action = "B", "매수"
    elif score >= 45:
        grade, action = "C", "관망"
    elif score >= 30:
        grade, action = "D", "주의"
    else:
        grade, action = "F", "매도"

    data.score = round(score, 2)
    data.grade = grade
    data.action = action
    return data


def init_db(db_path: str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            ticker TEXT NOT NULL,
            action TEXT NOT NULL,
            price REAL NOT NULL,
            quantity INTEGER NOT NULL,
            amount REAL NOT NULL,
            score REAL,
            grade TEXT,
            reason TEXT
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS portfolio (
            ticker TEXT PRIMARY KEY,
            avg_price REAL NOT NULL,
            quantity INTEGER NOT NULL,
            total_cost REAL NOT NULL,
            current_price REAL,
            pnl_pct REAL
        )
        """
    )
    conn.commit()
    return conn


def execute_paper_trade(
    conn: sqlite3.Connection,
    data: StockData,
    budget_per_stock: float,
    threshold: float = BUY_SCORE_THRESHOLD,
):
    if data.score < threshold:
        return None
    if data.price <= 0:
        return None

    quantity = int(budget_per_stock / data.price)
    if quantity <= 0:
        return None

    reasons = []
    if data.rsi < 40:
        reasons.append(f"RSI {data.rsi:.1f} 저점")
    if "상승" in data.macd_signal:
        reasons.append(f"MACD {data.macd_signal}")
    if data.ma_trend == "정배열":
        reasons.append("MA 정배열")
    if data.revenue_growth > 10:
        reasons.append(f"매출+{data.revenue_growth:.1f}%")
    if data.rs_vs_spy > 5:
        reasons.append(f"RS +{data.rs_vs_spy:.1f}%")
    reason = " | ".join(reasons)

    amount = data.price * quantity
    today = datetime.now().strftime("%Y-%m-%d")
    cur = conn.cursor()

    cur.execute(
        """
        INSERT INTO trades (date, ticker, action, price, quantity, amount, score, grade, reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (today, data.ticker, "BUY", data.price, quantity, amount, data.score, data.grade, reason),
    )

    cur.execute("SELECT avg_price, quantity, total_cost FROM portfolio WHERE ticker = ?", (data.ticker,))
    row = cur.fetchone()
    if row is None:
        cur.execute(
            """
            INSERT INTO portfolio (ticker, avg_price, quantity, total_cost, current_price, pnl_pct)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (data.ticker, data.price, quantity, amount, data.price, 0.0),
        )
    else:
        prev_avg, prev_qty, prev_cost = row
        new_qty = prev_qty + quantity
        new_cost = prev_cost + amount
        new_avg = new_cost / new_qty
        new_pnl = (data.price / new_avg - 1) * 100
        cur.execute(
            """
            UPDATE portfolio
               SET avg_price = ?, quantity = ?, total_cost = ?, current_price = ?, pnl_pct = ?
             WHERE ticker = ?
            """,
            (new_avg, new_qty, new_cost, data.price, new_pnl, data.ticker),
        )

    conn.commit()

    return {
        "ticker": data.ticker,
        "price": data.price,
        "quantity": quantity,
        "amount": amount,
        "grade": data.grade,
        "reason": reason,
    }


GRADE_EMOJI = {"A": "🟢", "B": "🔵", "C": "⚪", "D": "🟡", "F": "🔴"}


def print_analysis_report(results: list) -> None:
    print("=" * 70)
    print("📊 미국 주식 자동 분석 리포트")
    print(f"   ({datetime.now().strftime('%Y-%m-%d %H:%M')})")
    print("=" * 70)

    sorted_results = sorted(results, key=lambda d: d.score, reverse=True)
    for d in sorted_results:
        emoji = GRADE_EMOJI.get(d.grade, "⚪")
        print()
        print(f"{emoji} {d.ticker}  [{d.grade}등급]  점수 {d.score:.1f}  → {d.action}")
        print(f"   현재가: ${d.price:,.2f}   등락률: {d.change_pct:+.2f}%")
        print(f"   기술적: RSI {d.rsi:.1f} | MACD {d.macd_signal} | MA {d.ma_trend}")
        print(f"   펀더멘탈: PER {d.per:.1f} | 매출성장 {d.revenue_growth:+.1f}% | ROE {d.roe:+.1f}%")
        print(f"   상대강도(SPY 대비): {d.rs_vs_spy:+.2f}%")
    print()
    print("=" * 70)


def print_trade_report(trades: list) -> None:
    print()
    print("=" * 70)
    print("💰 페이퍼 트레이딩 결과")
    print("=" * 70)

    if not trades:
        print("💤 오늘은 매수 조건을 충족하는 종목이 없습니다.")
        print("=" * 70)
        return

    print(f"매수 건수: {len(trades)}건")
    print()

    total = 0.0
    for t in trades:
        print(f"✅ {t['ticker']}  |  {t['quantity']}주 x ${t['price']:,.2f} = ${t['amount']:,.2f}  ({t['grade']}등급)")
        if t.get("reason"):
            print(f"   사유: {t['reason']}")
        total += t["amount"]

    print()
    print(f"💵 총 투자금: ${total:,.2f}")
    print("=" * 70)


def print_portfolio(conn: sqlite3.Connection) -> None:
    print()
    print("=" * 70)
    print("📁 현재 포트폴리오")
    print("=" * 70)

    cur = conn.cursor()
    cur.execute(
        "SELECT ticker, avg_price, quantity, total_cost, current_price, pnl_pct FROM portfolio"
    )
    rows = cur.fetchall()

    if not rows:
        print("(보유 종목 없음)")
        print("=" * 70)
        return

    total_cost = 0.0
    total_value = 0.0
    for ticker, avg_price, qty, cost, curr_price, pnl in rows:
        curr_price = curr_price or avg_price
        pnl = pnl if pnl is not None else 0.0
        icon = "📈" if pnl >= 0 else "📉"
        value = curr_price * qty
        print(
            f"{icon} {ticker}  |  {qty}주  |  평균 ${avg_price:,.2f}  |  현재 ${curr_price:,.2f}  |  {pnl:+.2f}%"
        )
        total_cost += cost
        total_value += value

    total_pnl = (total_value / total_cost - 1) * 100 if total_cost > 0 else 0.0
    print()
    print(f"💵 총 투자금: ${total_cost:,.2f}")
    print(f"💎 총 평가금: ${total_value:,.2f}")
    print(f"📊 전체 수익률: {total_pnl:+.2f}%")
    print("=" * 70)


def send_telegram_notification(results: list, trades: list) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return

    lines = [f"🤖 미국 주식 무한매수 봇 ({datetime.now().strftime('%Y-%m-%d')})", ""]

    lines.append("📊 분석 결과")
    for d in sorted(results, key=lambda x: x.score, reverse=True):
        emoji = GRADE_EMOJI.get(d.grade, "⚪")
        lines.append(f"{emoji} {d.ticker} — {d.grade}급 ({d.score:.1f}점) ${d.price:,.2f}")
        lines.append(f"  RSI: {d.rsi:.1f} | MACD: {d.macd_signal} | MA: {d.ma_trend}")
    lines.append("")

    if trades:
        lines.append("💰 매수 실행")
        for t in trades:
            lines.append(
                f"✅ {t['ticker']} {t['quantity']}주 x ${t['price']:,.2f} = ${t['amount']:,.0f}"
            )
    else:
        lines.append("💤 오늘 매수 없음")

    message = "\n".join(lines)

    try:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        resp = requests.post(
            url,
            json={"chat_id": chat_id, "text": message},
            timeout=10,
        )
        if resp.status_code == 200:
            print("📨 Telegram 알림 전송 완료")
        else:
            print(f"⚠️  Telegram 전송 실패: {resp.status_code} {resp.text[:200]}")
    except Exception as e:
        print(f"⚠️  Telegram 전송 오류: {e}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="US stock auto-analyzer and paper trader",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "예시:\n"
            "  python us_auto_trader.py                    # 기본\n"
            "  python us_auto_trader.py TSLA AMZN GOOGL    # 종목 지정\n"
            "  python us_auto_trader.py --budget 5000      # 예산 변경\n"
            "  python us_auto_trader.py --threshold 70     # 70점 이상만 매수\n"
        ),
    )
    parser.add_argument("tickers", nargs="*", default=DEFAULT_TICKERS, help="분석할 티커 (기본: AAPL MSFT NVDA)")
    parser.add_argument("--budget", type=float, default=TOTAL_BUDGET, help="총 예산 (USD)")
    parser.add_argument("--threshold", type=float, default=BUY_SCORE_THRESHOLD, help="매수 기준 점수")
    args = parser.parse_args()

    tickers = args.tickers if args.tickers else DEFAULT_TICKERS
    budget = args.budget
    threshold = args.threshold
    budget_per_stock = budget / len(tickers)

    print("=" * 70)
    print("🚀 US Auto Trader 실행")
    print("=" * 70)
    print(f"   대상 종목  : {', '.join(tickers)}")
    print(f"   총 예산    : ${budget:,.2f}  (종목당 ${budget_per_stock:,.2f})")
    print(f"   매수 기준  : {threshold}점 이상")
    print("=" * 70)
    print()

    results = []
    for i, ticker in enumerate(tickers):
        if i > 0:
            time.sleep(1)  # avoid yfinance 429s on rapid-fire requests
        print(f"  → {ticker} 분석 중...")
        data = fetch_stock_data(ticker)
        data = calculate_score(data)
        results.append(data)

    print_analysis_report(results)

    conn = init_db()
    try:
        trades = []
        for data in results:
            trade = execute_paper_trade(conn, data, budget_per_stock, threshold)
            if trade:
                trades.append(trade)

        print_trade_report(trades)
        print_portfolio(conn)
    finally:
        conn.close()

    send_telegram_notification(results, trades)

    payload = {
        "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "analysis": [asdict(d) for d in results],
        "trades": trades,
    }
    with open("latest_analysis.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print()
    print("✅ 완료! latest_analysis.json 저장됨")


if __name__ == "__main__":
    main()
