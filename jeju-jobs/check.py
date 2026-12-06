#!/usr/bin/env python3
"""제주 평일 편의점 알바 공고 확인기 (제주생활게시판 + 당근알바).

새로 올라온 편의점 공고를 찾아 평일 전용 여부와 예상 월급(주휴수당 포함)을 계산한다.
본 적 있는 공고는 seen.json에 저장해 다음 실행 때 다시 보고하지 않는다.

사용법: python3 -I check.py [--all] [--no-save]
  --all      이미 본 공고도 모두 출력
  --no-save  seen.json을 갱신하지 않음
"""
import html, json, os, re, subprocess, sys, time, urllib.parse
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
SEEN = os.path.join(HERE, "seen.json")
KST = timezone(timedelta(hours=9))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
MIN_WAGE = 10320          # 2026 최저시급
WEEKS = 4.345             # 월 평균 주 수
TARGET = 1_200_000        # 목표 월급
STORE_RE = re.compile(r"편의점|씨유|\bcu\b|cu[가-힣]|[가-힣]cu|gs\s?25|지에스|세븐\s?일레븐|이마트\s?24|emart\s?24|미니스톱", re.I)
DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
KDAY = dict(zip(DAYS, "월화수목금토일"))


def fetch(url):
    r = subprocess.run(["curl", "-sL", "-m", "30", "-A", UA, url], capture_output=True)
    return r.stdout.decode("utf-8", "replace")


def clean(x):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x))).strip()


# ---------------------------------------------------------------- 월급 추정
def work_hours(start, end):
    """근무 시작~종료(HH:MM)로 실근무 시간 추정 (법정 휴게시간 차감)."""
    try:
        h1, m1 = map(int, start.split(":")); h2, m2 = map(int, end.split(":"))
    except Exception:
        return None
    span = ((h2 * 60 + m2) - (h1 * 60 + m1)) % (24 * 60) / 60
    if span == 0:
        return None
    if span >= 9:
        span -= 1
    elif span > 4:
        span -= 0.5
    return span


def monthly(wage, hours_per_day, days_per_week):
    weekly = hours_per_day * days_per_week
    juhyu = min(weekly / 5, 8) if weekly >= 15 else 0
    return round((weekly + juhyu) * wage * WEEKS)


def parse_salary(s):
    """'시급 10,320원' / '월급 260만원' / '일급 8만원' -> (종류, 원)"""
    s = s.replace(",", "")
    kind = "시" if "시급" in s else "월" if "월급" in s else "일" if "일급" in s else "건" if "건당" in s else None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(만)?", s)
    if not kind or not m:
        return kind, None
    v = float(m.group(1)) * (10000 if m.group(2) else 1)
    return kind, int(v)


# ---------------------------------------------------------------- 당근알바
def daangn_search(query, region=3834):
    url = "https://jobs.daangn.com/s?" + urllib.parse.urlencode({"regionId": region, "query": query})
    s = fetch(url)
    posts = []
    for m in re.finditer(r'__typename:"JobPost",(.*?)myWatch:', s, re.S):
        b = m.group(1)
        g = lambda k: (re.search(k + r':"([^"]*)"', b) or [None, None])[1]
        pid_ref = re.search(r'daangnPermalink:\$R\[\d+\]=\{__ref:"([^"]+)"\}', b)
        pid = None
        if pid_ref:
            pm = re.search(re.escape(pid_ref.group(1)) + r'":\$R\[\d+\]=\{[^}]*publicId:"([^"]+)"', s)
            pid = pm and pm.group(1)
        region_ref = re.search(r'workplaceRegion:\$R\[\d+\]=\{__ref:"([^"]+)"\}', b)
        rname = None
        if region_ref:
            rm = re.search(re.escape(region_ref.group(1)) + r':\$R\[\d+\]=\{__id:"[^"]+",__typename:"Region".{0,300}?[,{]name:"([^"]+)"', s)
            rname = rm and rm.group(1)
        days = re.search(r"workDays:\$R\[\d+\]=\[([^\]]*)\]", b)
        posts.append({
            "src": "daangn",
            "id": "dg:" + (pid or g("_id") or ""),
            "title": g("title"), "company": g("companyName"), "region": rname,
            "published": g("publishedAt"), "salary": g("stringifiedSalary") or "",
            "closed": "closed:!0" in b,
            "days": re.findall(r'"([A-Z]{3})"', days.group(1)) if days else [],
            "days_negotiable": "isWorkDaysNegotiable:!0" in b,
            "start": g("workTimeStart"), "end": g("workTimeEnd"),
            "url": f"https://jobs.daangn.com/job-posts/{pid}" if pid else url,
        })
    return posts


def daangn_detail(p):
    s = fetch(p["url"])
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', s, re.S):
        try:
            d = json.loads(m.group(1))
        except Exception:
            continue
        if d.get("@type") == "JobPosting":
            p["body"] = re.sub(r"\s+", " ", d.get("description", ""))[:1200]
            p["valid_through"] = d.get("validThrough")
            addr = d.get("jobLocation", {}).get("address", {})
            p["address"] = addr.get("streetAddress")
    return p


def eval_daangn(p):
    text = " ".join(filter(None, [p["title"], p["company"]]))
    p["is_store"] = bool(STORE_RE.search(text))
    days = p["days"]
    p["weekday_only"] = bool(days) and all(d in DAYS[:5] for d in days)
    kind, val = parse_salary(p["salary"])
    hpd = work_hours(p["start"], p["end"]) if p["start"] and p["end"] else None
    est = None
    if kind == "월" and val:
        est = val
    elif kind == "시" and val and hpd and days:
        est = monthly(val, hpd, len(days))
    elif kind == "일" and val and days:
        est = round(val * len(days) * WEEKS)
    p["est_monthly"] = est
    p["schedule"] = ("/".join(KDAY[d] for d in days) or "?") + (" (요일협의)" if p["days_negotiable"] else "") + \
        f" {p['start'] or '?'}~{p['end'] or '?'}"
    p["match"] = p["is_store"] and not p["closed"] and p["weekday_only"] and (est or 0) >= TARGET
    # 일~목 밤 출근 -> 월~금 아침 퇴근 하는 '평일 야간'은 따로 표시 (일요일 밤 출근 포함)
    overnight = p["start"] and p["end"] and p["end"] < p["start"]
    if (not p["match"] and p["is_store"] and not p["closed"] and overnight
            and set(days) == {"SUN", "MON", "TUE", "WED", "THU"} and (est or 0) >= TARGET):
        p["match"] = "평일야간"
    if p["match"] is True and kind == "시" and hpd and hpd > 11:
        p["match"] = "확인필요"  # 근무시간 데이터가 비정상(하루 11시간 초과) - 본문 확인
    return p


# ---------------------------------------------------------------- 제주생활게시판
GB = "https://jejugesipan.com/bbs/board.php"
ROW_RE = re.compile(r'<tr class="[^"]*">(.*?)</tr>', re.S)


def gesipan_search(term, field="wr_subject||wr_content", pages=2):
    out = []
    for page in range(1, pages + 1):
        q = urllib.parse.urlencode({"bo_table": "10_1", "sfl": field, "stx": term, "sop": "and", "page": page})
        s = fetch(GB + "?" + q)
        rows = 0
        for r in ROW_RE.findall(s):
            m = re.search(r'wr_id=(\d+)[^"]*"\s*class="bo_subject_title">(.*?)</a>', r, re.S)
            if not m:
                continue
            rows += 1
            sal = re.search(r'td_sal">(.*?)</td>', r, re.S)
            out.append({"src": "gesipan", "id": "gs:" + m.group(1), "wr_id": int(m.group(1)),
                        "title": clean(m.group(2)), "salary": clean(sal.group(1)) if sal else "",
                        "url": f"{GB}?bo_table=10_1&wr_id={m.group(1)}"})
        if rows < 15:
            break
    return out


def gesipan_detail(p):
    s = fetch(p["url"])
    i = s.find('<article id="bo_v"')
    t = s[i:i + 25000]
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", t, flags=re.S)
    lines = [l.strip() for l in html.unescape(re.sub(r"<[^>]+>", "\n", t)).splitlines() if l.strip()]
    if "댓글목록" in lines:
        lines = lines[:lines.index("댓글목록")]
    joined = " / ".join(l for l in lines if l not in ("페이지 정보", "-->", "📍", "카카오맵에서 확인", "본문"))
    m = re.search(r"작성일 / (\d\d-\d\d-\d\d \d\d:\d\d)", joined)
    p["published"] = m and ("20" + m.group(1))
    m = re.search(r"급여 / ([^/]+)", joined)
    if m:
        p["salary"] = m.group(1).strip()
    p["body"] = joined[:1500]
    return p


def eval_gesipan(p):
    text = p["title"] + " " + p.get("body", "")
    p["is_store"] = bool(STORE_RE.search(p["title"])) or bool(re.search(r"편의점|씨유|세븐일레븐|GS25|이마트24", p.get("body", ""), re.I))
    body = p.get("body", "")
    weekend = re.search(r"토|일요일|주말|주\s?6일|주6|[\s,(~]일[\s,)]", body)
    weekday = re.search(r"평일|월\s?[~\-]\s?금|주\s?5일", text)
    p["weekday_hint"] = bool(weekday) and not bool(weekend)
    p["match"] = None  # 자유 서술이라 사람이(Claude가) 본문을 읽고 판단
    return p


# ---------------------------------------------------------------- main
def main():
    show_all = "--all" in sys.argv
    seen = json.load(open(SEEN)) if os.path.exists(SEEN) else {}
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M")

    # 당근
    dg = {}
    for q in ["편의점", "CU", "씨유", "GS25", "세븐일레븐", "이마트24"]:
        for p in daangn_search(q):
            dg.setdefault(p["id"], p)
    dg_new = []
    for p in dg.values():
        eval_daangn(p)
        if not p["is_store"]:
            continue
        if p["id"] in seen and not show_all:
            continue
        if p["match"]:
            daangn_detail(p)
        dg_new.append(p)

    # 제주생활게시판
    gs = {}
    for term, field in [("편의점", "wr_subject||wr_content"), ("씨유", "wr_subject||wr_content"),
                        ("CU", "wr_subject"), ("세븐일레븐", "wr_subject||wr_content"),
                        ("GS25", "wr_subject||wr_content"), ("이마트24", "wr_subject||wr_content")]:
        for p in gesipan_search(term, field):
            gs.setdefault(p["id"], p)
    gs_new = []
    for p in sorted(gs.values(), key=lambda x: -x["wr_id"]):
        if p["id"] in seen and not show_all:
            continue
        if "마감" in p["title"]:
            continue
        gesipan_detail(p)
        eval_gesipan(p)
        if p["is_store"]:
            gs_new.append(p)

    print(f"# 확인 시각 {now} KST | 당근 편의점 공고 {sum(1 for p in dg.values() if p['is_store'])}건 검색, "
          f"새 공고 {len(dg_new)}건 | 제주생활게시판 새 편의점 공고 {len(gs_new)}건")
    print("\n## 당근알바 (구조화 데이터로 자동 판정)")
    for p in sorted(dg_new, key=lambda x: x["published"] or "", reverse=True):
        est = f"{p['est_monthly']:,}원" if p["est_monthly"] else "?"
        tag = {"확인필요": "⚠️확인필요", "평일야간": "🌙일~목밤출근(평일야간)"}.get(p["match"]) or ("✅조건충족" if p["match"] else "✗")
        print(f"- [{tag}] {p['title']} | {p['company']} ({p['region']}) | {p['schedule']} | {p['salary']} | 예상월 {est}"
              f" | 게시 {p['published']} | {'마감' if p['closed'] else '모집중'} | {p['url']}")
        if p.get("body"):
            print(f"    본문: {p['body'][:600]}")
    print("\n## 제주생활게시판 (본문 확인 필요)")
    for p in gs_new:
        print(f"- [{'평일?' if p['weekday_hint'] else '-'}] {p['title']} | {p['salary']} | 작성 {p.get('published')} | {p['url']}")
        print(f"    본문: {p['body'][:700]}")

    if "--no-save" not in sys.argv:
        for p in list(dg.values()) + list(gs.values()):
            seen.setdefault(p["id"], now)
        json.dump(seen, open(SEEN, "w"), ensure_ascii=False, indent=0, sort_keys=True)


if __name__ == "__main__":
    main()
