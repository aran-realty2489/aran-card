#!/usr/bin/env python3
"""광양시 아파트 실거래(국토교통부) + 광양시 뉴스(구글 뉴스 RSS(부동산 관련)) -> data.json
매일 새벽 6시(KST)에 GitHub Actions가 실행합니다.
필요: 환경변수 DATA_GO_KR_KEY (공공데이터포털 일반 인증키)
"""
import time, urllib.error
import os, sys, re, json, datetime as dt, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

KST = dt.timezone(dt.timedelta(hours=9))
LAWD_CD = "12190"  # 전남 광양시
TRADE_API = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"
HISTORY_MONTHS = 24   # 신고가 비교에 쓰는 과거 기간
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")


def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (aran-card updater)"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429 or attempt == 2:
                raise
        except OSError:
            if attempt == 2:
                raise
        time.sleep(5 * (attempt + 1))


# ---------- 실거래 ----------
def _g(el, *names):
    for n in names:
        c = el.find(n)
        if c is not None and c.text and c.text.strip():
            return c.text.strip()
    return ""


def parse_trades(xml_bytes):
    root = ET.fromstring(xml_bytes)
    code = (root.findtext(".//resultCode") or "").strip()
    if code not in ("00", "000"):
        raise RuntimeError("실거래 API 오류: %s %s" % (code, root.findtext(".//resultMsg")))
    total = int(root.findtext(".//totalCount"))
    out = []
    for it in root.iter("item"):
        try:
            price = int(re.sub(r"\D", "", _g(it, "dealAmount", "거래금액")))
            d = dt.date(int(_g(it, "dealYear", "년")), int(_g(it, "dealMonth", "월")), int(_g(it, "dealDay", "일")))
            area = float(_g(it, "excluUseAr", "전용면적"))
        except ValueError:
            raise RuntimeError("Invalid trade row")
        cancelled = bool(_g(it, "cdealDay", "해제사유발생일")) or _g(it, "cdealType", "해제여부") in ("O", "Y")
        out.append(dict(name=_g(it, "aptNm", "아파트"), dong=_g(it, "umdNm", "법정동"),
                        jibun=_g(it, "jibun", "지번"), area=area, floor=_g(it, "floor", "층"), date=d, price=price, cancelled=cancelled))
    return out, total


def fetch_month(key, ym):
    trades, page = [], 1
    while True:
        q = urllib.parse.urlencode({"serviceKey": key, "LAWD_CD": (LAWD_CD if ym >= "202607" else "46230"), "DEAL_YMD": ym,
                                    "numOfRows": 1000, "pageNo": page})
        items, total = parse_trades(http_get(TRADE_API + "?" + q))
        trades += items
        if len(trades) >= total:
            return trades
        if not items:
            raise RuntimeError("Incomplete trade results")
        page += 1


def month_list(today, n):
    y, m, res = today.year, today.month, []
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


def build_trade_data(trades, today):
    trades = [t for t in trades if not t["cancelled"] and t["date"] <= today]
    start30, start7 = today - dt.timedelta(days=29), today - dt.timedelta(days=6)
    hist = {}
    for t in trades:
        hist.setdefault((t["name"], t["dong"], t["jibun"], round(t["area"], 2)), []).append(t)
    recent, highs = [], []
    for t in sorted(trades, key=lambda x: (x["date"], x["price"]), reverse=True):
        if t["date"] < start30:
            continue
        prev = [p["price"] for p in hist[(t["name"], t["dong"], t["jibun"], round(t["area"], 2))] if t["date"] - dt.timedelta(days=730) <= p["date"] < t["date"]]
        is_high = bool(prev) and t["price"] > max(prev)
        up = won(t["price"] - max(prev)) if is_high else ""
        row = dict(name=t["name"], dong=t["dong"], area="%g㎡" % t["area"], floor="%s층" % t["floor"],
                   date=t["date"].strftime("%m.%d"), price=won(t["price"]), pricen=t["price"],
                   high=is_high, up=("▲" + up) if is_high else "")
        recent.append(row)
        if is_high:
            highs.append(row)
    return dict(count30=len(highs), count7=sum(1 for t in trades if t["date"] >= start7),
                total30=len(recent), highs=highs[:3], trades=recent)


# ---------- 뉴스 ----------
def ago(pub, now):
    s = max(0, int((now - pub).total_seconds()))
    if s < 3600:
        return "%d분 전" % max(1, s // 60)
    if s < 86400:
        return "%d시간 전" % (s // 3600)
    return "%d일 전" % (s // 86400)


def parse_news(xml_bytes, now):
    root, items, seen = ET.fromstring(xml_bytes), [], set()
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        if (not title or title in seen or "광양" not in title
                or not any(w in title for w in ("아파트", "부동산", "분양", "주거", "도시개발", "택지", "재개발", "재건축", "산단", "투자유치", "경자청"))
                or any(w in title for w in ("숨져", "화재", "사망", "사고"))):
            continue
        seen.add(title)
        pub = parsedate_to_datetime(it.findtext("pubDate")).astimezone(KST)
        items.append((pub, dict(title=title, source=src, ago=pub.strftime("%Y.%m.%d"), url=(it.findtext("link") or "").strip())))
    items.sort(key=lambda x: x[0], reverse=True)
    return [i[1] for i in items][:5]


def fetch_news(now):
    for q in ("광양 (부동산 OR 아파트 OR 분양) when:3d", "광양 (부동산 OR 아파트 OR 분양) when:14d"):
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": q, "hl": "ko", "gl": "KR", "ceid": "KR:ko"})
        news = parse_news(http_get(url), now)
        if len(news) >= 3:
            return news
    return news


def main():
    now = dt.datetime.now(KST)
    today = now.date()
    stamp = now.isoformat(timespec="minutes")
    data = {}
    try:
        with open(OUT, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        pass
    for k, v in dict(date="실거래 갱신 대기 중", updated="", count30=None,
                     count7=None, total30=None, highs=[], trades=[], news=[]).items():
        data.setdefault(k, v)
    try:
        data["news"] = fetch_news(now)
        data["newsStatus"] = "ok"
        data["newsUpdatedAt"] = stamp
        print("뉴스 갱신 성공:", len(data["news"]))
    except Exception as e:
        data["newsStatus"] = "error"
        print("뉴스 갱신 실패:", type(e).__name__)
    key = urllib.parse.unquote(os.environ.get("DATA_GO_KR_KEY", "").strip()).strip()
    try:
        if not key:
            raise RuntimeError("Missing API key")
        trades = []
        for ym in month_list(today, HISTORY_MONTHS):
            rows = fetch_month(key, ym)
            print("실거래 수집:", ym, len(rows), "건")
            trades.extend(rows)
        if not trades:
            raise RuntimeError("No historical transactions returned")
        data.update(build_trade_data(trades, today))
        data.update(date=f"{today.month}월 {today.day}일", updated=now.strftime("%H:%M"),
                    updatedAt=stamp, tradeStatus="ok")
        print("실거래가 갱신 성공:", data["total30"], "건")
    except Exception as e:
        data["tradeStatus"] = "error" if key else "missing_key"
        print("실거래 갱신 실패:", type(e).__name__, getattr(e, "code", ""))
    data["lastAttemptAt"] = stamp
    with open(OUT + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(OUT + ".tmp", OUT)
    print("data.json 저장 완료", "실거래 상태:", data["tradeStatus"], "뉴스 상태:", data["newsStatus"])


if __name__ == "__main__":
    main()
