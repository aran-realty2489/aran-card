#!/usr/bin/env python3
"""광양시 아파트 실거래 및 부동산 뉴스 자동 갱신"""
import os
import sys
import re
import json
import time
import datetime as dt
import urllib.request
import urllib.parse
import urllib.error
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

KST = dt.timezone(dt.timedelta(hours=9))
LAWD_CD = "46230"
TRADE_API = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev"
HISTORY_MONTHS = 24

OUT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data.json"
)


# 서버 접속 및 재시도
def http_get(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (aran-card updater)"}
    )

    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()

        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise
            if attempt == 2:
                raise

        except (OSError, TimeoutError):
            if attempt == 2:
                raise

        print(f"접속 재시도: {attempt + 2}/3")
        time.sleep(5 * (attempt + 1))


# 실거래 자료 처리
def _g(el, *names):
    for n in names:
        c = el.find(n)
        if c is not None and c.text and c.text.strip():
            return c.text.strip()
    return ""


def parse_trades(xml_bytes):
    root = ET.fromstring(xml_bytes)

    code = (
        root.findtext(".//resultCode")
        or root.findtext(".//returnReasonCode")
        or ""
    ).strip()

    if code not in ("00", "000"):
        raise RuntimeError(
            "실거래 API 응답 오류: " + (code or "응답 확인 필요")
        )

    total = int(root.findtext(".//totalCount") or 0)
    out = []

    for it in root.iter("item"):
        try:
            price = int(re.sub(r"\D", "", _g(it, "dealAmount", "거래금액")))
            d = dt.date(
                int(_g(it, "dealYear", "년")),
                int(_g(it, "dealMonth", "월")),
                int(_g(it, "dealDay", "일"))
            )
            area = float(_g(it, "excluUseAr", "전용면적"))
        except ValueError:
            continue

        cancelled = bool(
            _g(it, "cdealDay", "해제사유발생일")
        ) or _g(it, "cdealType", "해제여부") in ("O", "Y")

        out.append(dict(
            name=_g(it, "aptNm", "아파트"),
            dong=_g(it, "umdNm", "법정동"),
            jibun=_g(it, "jibun", "지번"),
            area=area,
            floor=_g(it, "floor", "층"),
            date=d,
            price=price,
            cancelled=cancelled
        ))

    return out, total


def fetch_month(key, ym):
    trades, page = [], 1

    while True:
        q = urllib.parse.urlencode({
            "serviceKey": key,
            "LAWD_CD": LAWD_CD,
            "DEAL_YMD": ym,
            "numOfRows": 1000,
            "pageNo": page
        })

        items, total = parse_trades(
            http_get(TRADE_API + "?" + q)
        )

        trades += items

        if page * 1000 >= total:
            return trades

        if not items:
            raise RuntimeError("실거래 자료 일부 누락")

        page += 1


def month_list(today, n):
    y, m = today.year, today.month
    res = []

    for _ in range(n + 2):
        res.append("%04d%02d" % (y, m))
        m -= 1

        if m == 0:
            y, m = y - 1, 12

    return res


def won(man):
    eok, rest = divmod(man, 10000)

    if eok and rest:
        return "%d억 %s만" % (eok, format(rest, ","))

    if eok:
        return "%d억" % eok

    return "%s만" % format(rest, ",")


def trade_group(t):
    return (
        t["name"],
        t["dong"],
        t["jibun"],
        round(t["area"], 2)
    )


def build_trade_data(trades, today):
    trades = [
        t for t in trades
        if not t["cancelled"] and t["date"] <= today
    ]

    start30 = today - dt.timedelta(days=29)
    start7 = today - dt.timedelta(days=6)

    hist = {}

    for t in trades:
        hist.setdefault(trade_group(t), []).append(t)

    recent, highs = [], []

    for t in sorted(
        trades,
        key=lambda x: (x["date"], x["price"]),
        reverse=True
    ):
        if t["date"] < start30:
            continue

        y = t["date"].year - 2
        try:
            cutoff = t["date"].replace(year=y)
        except ValueError:
            cutoff = t["date"].replace(year=y, day=28)

        prev = [
            p["price"]
            for p in hist[trade_group(t)]
            if cutoff <= p["date"] < t["date"]
        ]

        is_high = bool(prev) and t["price"] > max(prev)
        up = won(t["price"] - max(prev)) if is_high else ""

        row = dict(
            name=t["name"],
            dong=t["dong"],
            area=f'{t["area"]:g}㎡',
            floor=f'{t["floor"]}층',
            date=t["date"].strftime("%m.%d"),
            price=won(t["price"]),
            pricen=t["price"],
            high=is_high,
            up=("▲" + up) if is_high else ""
        )

        recent.append(row)

        if is_high:
            highs.append(row)

    return dict(
        count30=len(highs),
        count7=sum(
            1 for t in trades if t["date"] >= start7
        ),
        total30=len(recent),
        highs=highs[:3],
        trades=recent
    )


# 부동산 뉴스
def ago(pub, now):
    return pub.strftime("%Y.%m.%d")


def parse_news(xml_bytes, now):
    root = ET.fromstring(xml_bytes)
    items, seen = [], set()

    if root.find("channel") is None:
        raise RuntimeError("뉴스 RSS 응답 오류")

    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip()
        url = (it.findtext("link") or "").strip()

        if src and title.endswith(" - " + src):
            title = title[:-len(src) - 3]

        if not title or title in seen:
            continue

        if urllib.parse.urlparse(url).scheme not in ("http", "https"):
            continue

        try:
            pub = parsedate_to_datetime(
                it.findtext("pubDate")
            ).astimezone(KST)
        except (TypeError, ValueError, AttributeError):
            continue

        seen.add(title)

        items.append((
            pub,
            dict(
                title=title,
                source=src,
                ago=ago(pub, now),
                url=url
            )
        ))

    items.sort(key=lambda x: x[0], reverse=True)

    return [i[1] for i in items][:10]


def fetch_news(now):
    news = []

    for q in (
        "광양 (부동산 OR 아파트 OR 분양) when:3d",
        "광양 (부동산 OR 아파트 OR 분양 OR 도시개발) when:14d"
    ):
        url = (
            "https://news.google.com/rss/search?"
            + urllib.parse.urlencode({
                "q": q,
                "hl": "ko",
                "gl": "KR",
                "ceid": "KR:ko"
            })
        )

        result = parse_news(http_get(url), now)

        if len(result) > len(news):
            news = result

        if len(news) >= 5:
            break

    return news


# 기존 자료 불러오기
def load_old():
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass

    return {}


# 실거래와 뉴스 독립적으로 갱신
def main():
    now = dt.datetime.now(KST)
    today = now.date()

    data = load_old()

    data.setdefault("date", "실거래 갱신 대기 중")
    data.setdefault("updated", "")
    data.setdefault("count30", None)
    data.setdefault("count7", None)
    data.setdefault("total30", None)
    data.setdefault("highs", [])
    data.setdefault("trades", [])
    data.setdefault("news", [])

    stamp = now.isoformat(timespec="minutes")

    # 뉴스 먼저 갱신
    try:
        print("광양 부동산 뉴스 수집 시작")

        data["news"] = fetch_news(now)
        data["newsStatus"] = "ok"
        data["newsUpdatedAt"] = stamp

        print("뉴스 갱신 성공:", len(data["news"]), "건")

    except Exception as e:
        data["newsStatus"] = "error"
        print("뉴스 갱신 실패:", type(e).__name__)


    # 실거래가 별도 갱신
    key = os.environ.get(
        "DATA_GO_KR_KEY", ""
    ).strip()

    if "%" in key:
        key = urllib.parse.unquote(key)

    if key:
        try:
            trades = []

            for ym in month_list(today, HISTORY_MONTHS):
                print("실거래 수집:", ym)
                trades += fetch_month(key, ym)

            data.update(build_trade_data(trades, today))

            data["date"] = f"{today.month}월 {today.day}일"
            data["updated"] = now.strftime("%H:%M")
            data["updatedAt"] = stamp
            data["tradeStatus"] = "ok"

            print("실거래가 갱신 성공")

        except Exception as e:
            data["tradeStatus"] = "error"
            print("실거래 갱신 실패:", type(e).__name__)
            print("기존 실거래 자료 유지")

    else:
        data["tradeStatus"] = "missing_key"
        print("DATA_GO_KR_KEY 인증키 확인 필요")

    data["lastAttemptAt"] = stamp

    # 한쪽이 실패해도 다른 자료 저장
    temp = OUT + ".tmp"

    with open(temp, "w", encoding="utf-8") as f:
        json.dump(
            data,
            f,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temp, OUT)

    print("data.json 저장 완료")
    print("실거래 상태:", data.get("tradeStatus"))
    print("뉴스 상태:", data.get("newsStatus"))


if __name__ == "__main__":
    main()
