#!/usr/bin/env python3
"""연구팀 홈페이지(recode.re.kr) AWARDS·ACTIVITIES·EVENTS 의 새 글 — 주간 메일 '연구팀 소식' 칸(2026-12-18 대표 요청).

'새 글' = 지난 호를 만든 날(직전 보고서 파일 날짜) 다음 날부터 이번 호 날짜까지 올라온 글.
- AWARDS: 게시판 목록 API(POST /fm/lists/...) 의 datetime_his(작성 시각).
- ACTIVITIES·EVENTS: 갤러리 블록이라 목록에 날짜가 없다 → 목록 앞쪽 글의 상세 페이지(/{BOARD}/view/{seq})에 있는 "datetime"(예: Dec 18,2026).
  갤러리는 새 글이 앞에 오므로, 기간보다 오래된 글을 만나면 거기서 멈춘다(상세 페이지를 많이 열지 않는다).

예외를 올리지 않는다 — 홈페이지를 못 읽으면 빈 목록을 돌려주고 메일은 그대로 나간다.
"""
import datetime as dt
import html as htmllib
import re

import requests

SITE = "https://recode.re.kr"
UA = {"User-Agent": "Mozilla/5.0 (RECODE WEEKLY bot)"}
AWARDS_PID = "22300631"
GALLERIES = (("ACTIVITIES", "4475570"), ("EVENTS", "4304153"))
LABEL = {"AWARDS": "수상", "ACTIVITIES": "활동", "EVENTS": "행사"}
MAX_PER_BOARD = 8
MAX_VIEW_FETCH = 10          # 갤러리마다 상세 페이지를 여는 최대 수
TIMEOUT = 20


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _awards(since: dt.date, until: dt.date) -> list:
    r = requests.post(f"{SITE}/fm/lists/pid/{AWARDS_PID}/sid/snurecode/page/AWARDS/view/0/page_num/1",
                      data={"sfl": "all", "stx": "", "scate": ""}, timeout=TIMEOUT,
                      headers=dict(UA, **{"X-Requested-With": "XMLHttpRequest"}))
    r.raise_for_status()
    out = []
    for it in (r.json() or {}).get("list") or []:
        try:
            day = dt.datetime.strptime(str(it.get("datetime_his"))[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if since <= day <= until and it.get("id") and it.get("title"):
            first = next((_text(x) for x in re.findall(r"<div[^>]*>(.*?)</div>", it.get("content") or "", re.S) if _text(x)), "")
            out.append({"board": "AWARDS", "label": LABEL["AWARDS"], "title": _text(it["title"]), "detail": first[:80],
                        "date": day.isoformat(), "url": f"{SITE}/forum/view/{it['id']}"})
    return out[:MAX_PER_BOARD]


def _view_date(board: str, seq: str):
    r = requests.get(f"{SITE}/{board}/view/{seq}", headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    m = re.search(r'"datetime"\s*[:=]\s*"([A-Z][a-z]{2} \d{1,2},\s?\d{4})"', r.text)
    return dt.datetime.strptime(m.group(1).replace(", ", ","), "%b %d,%Y").date() if m else None


def _gallery(board: str, block: str, since: dt.date, until: dt.date) -> list:
    r = requests.get(f"{SITE}/{board}", headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    s = r.text
    i = s.find(f'class="userEL{block}')
    items = re.findall(r'gallery-item[^>]*data-seq="(\d+)".*?<a href="([^"]+)"[^>]*data-title="([^"]*)"', s[i:] if i >= 0 else s, re.S)
    out, seen = [], set()
    for seq, href, title in items[:MAX_VIEW_FETCH]:
        if seq in seen:
            continue
        seen.add(seq)
        day = _view_date(board, seq)
        if day is None:
            continue
        if day < since:
            break                      # 갤러리는 새 글이 앞 — 더 오래된 글뿐이다
        if day <= until and title.strip():
            out.append({"board": board, "label": LABEL[board], "title": _text(title), "detail": "",
                        "date": day.isoformat(), "url": SITE + href if href.startswith("/") else href})
    return out[:MAX_PER_BOARD]


def collect(since: dt.date, until: dt.date) -> tuple:
    """(소식 목록, 보고) — 소식은 날짜 내림차순. 게시판 하나가 실패해도 나머지는 담는다."""
    news, report = [], {"since": since.isoformat(), "until": until.isoformat(), "errors": {}}
    jobs = [("AWARDS", lambda: _awards(since, until))] + \
           [(b, (lambda b=b, k=k: _gallery(b, k, since, until))) for b, k in GALLERIES]
    for name, job in jobs:
        try:
            news += job()
        except Exception as e:                 # 네트워크·형식 변화 — 이 게시판만 건너뛴다
            report["errors"][name] = type(e).__name__
    news.sort(key=lambda x: x["date"], reverse=True)
    report["counts"] = {b: sum(1 for x in news if x["board"] == b) for b in LABEL}
    return news, report


if __name__ == "__main__":
    import json
    import sys
    a = dt.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else dt.date.today() - dt.timedelta(days=7)
    b = dt.date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else dt.date.today()
    n, rep = collect(a, b)
    print(json.dumps({"news": n, "report": rep}, ensure_ascii=False, indent=1))
