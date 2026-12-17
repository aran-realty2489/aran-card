#!/usr/bin/env python3
"""광양시 아파트 실거래(국토교통부) + 광양시 뉴스(구글 뉴스 RSS(부동산 관련)) -> data.json
매일 새벽 6시(KST)에 GitHub Actions가 실행합니다.
필요: 환경변수 DATA_GO_KR_KEY (공공데이터포털 일반 인증키)
"""
import os, sys, re, json, datetime as dt, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

KST = dt.timezone(dt.timedelta(hours=9))
LAWD_CD = "46230"  # 전남 광양시
TRADE_API = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev"
HISTORY_MONTHS = 24   # 신고가 비교에 쓰는 과거 기간
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")


def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (aran-card updater)"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read()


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
    if code not in ("00", "000", ""):
        raise RuntimeError("실거래 API 오류: %s %s" % (code, root.findtext(".//resultMsg")))
    total = int(root.findtext(".//totalCount") or 0)
    out = []
    for it in root.iter("item"):
        try:
            price = int(re.sub(r"\D", "", _g(it, "dealAmount", "거래금액")))
            d = dt.date(int(_g(it, "dealYear", "년")), int(_g(it, "dealMonth", "월")), int(_g(it, "dealDay", "일")))
            area = float(_g(it, "excluUseAr", "전용면적"))
        except ValueError:
            continue
        cancelled = (_g(it, "cdealType", "해제여부") or _g(it, "cdealDay", "해제사유발생일")) != ""
        out.append(dict(name=_g(it, "aptNm", "아파트"), dong=_g(it, "umdNm", "법정동"),
                        area=area, floor=_g(it, "floor", "층"), date=d, price=price, cancelled=cancelled))
    return out, total


def fetch_month(key, ym):
    trades, page = [], 1
    while True:
        q = urllib.parse.urlencode({"serviceKey": key, "LAWD_CD": LAWD_CD, "DEAL_YMD": ym,
                                    "numOfRows": 1000, "pageNo": page})
        items, total = parse_trades(http_get(TRADE_API + "?" + q))
        trades += items
        if page * 1000 >= total or not items:
            return trades
        page += 1


def month_list(today, n):
    y, m, res = today.year, today.month, []
    for _ in range(n + 1):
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
    trades = [t for t in trades if not t["cancelled"]]
    start30, start7 = today - dt.timedelta(days=30), today - dt.timedelta(days=7)
    hist = {}
    for t in trades:
        hist.setdefault((t["name"], round(t["area"])), []).append(t)
    recent, highs = [], []
    for t in sorted(trades, key=lambda x: (x["date"], x["price"]), reverse=True):
        if t["date"] < start30:
            continue
        prev = [p["price"] for p in hist[(t["name"], round(t["area"]))] if p["date"] < t["date"]]
        is_high = bool(prev) and t["price"] > max(prev)
        up = won(t["price"] - max(prev)) if is_high else ""
        row = dict(name=t["name"], dong=t["dong"], area="%d㎡" % round(t["area"]), floor="%s층" % t["floor"],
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
        if not title or title in seen:
            continue
        seen.add(title)
        pub = parsedate_to_datetime(it.findtext("pubDate")).astimezone(KST)
        items.append((pub, dict(title=title, source=src, ago=ago(pub, now), url=(it.findtext("link") or "").strip())))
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
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not key:
        sys.exit("DATA_GO_KR_KEY 가 없습니다. 깃허브 Secrets 에 등록해 주세요.")
    if "%" in key:
        key = urllib.parse.unquote(key)
    now = dt.datetime.now(KST)
    today = now.date()
    trades = []
    for ym in month_list(today, HISTORY_MONTHS):
        trades += fetch_month(key, ym)
    data = build_trade_data(trades, today)
    old = {}
    if os.path.exists(OUT):
        try:
            old = json.load(open(OUT, encoding="utf-8"))
        except Exception:
            pass
    try:
        data["news"] = fetch_news(now)
    except Exception as e:  # 뉴스 실패 시 이전 뉴스 유지
        print("뉴스 갱신 실패:", e, file=sys.stderr)
        data["news"] = old.get("news", [])
    data["date"] = "%d월 %d일" % (today.month, today.day)
    data["updated"] = now.strftime("%H:%M")
    data["updatedAt"] = now.isoformat(timespec="minutes")
    json.dump(data, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("완료: 신고가 %d건 / 30일 거래 %d건 / 뉴스 %d건" % (data["count30"], data["total30"], len(data["news"])))


if __name__ == "__main__":
    main()
