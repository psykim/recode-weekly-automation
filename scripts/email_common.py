#!/usr/bin/env python3
"""RECODE WEEKLY 메일 — send_email.py(정기)·send_email_selected.py(골라 보내기)가 함께 쓴다.

본문 = 고정 소개 + 이번 호 에디터 노트(Gemini, 보고서 생성 때 만들어 보고서 HTML 의
<script id="recode-meta"> 에 넣어 둔다) + 하이라이트 3편 + 온라인 보기 단추. 보고서는 HTML 파일로 첨부.

수신자: GitHub Secret RECIPIENTS_JSON(비공개)이 있으면 그것을 쓰고, RECIPIENTS_EXTRA_JSON(추가)·RECIPIENTS_COLLAB_JSON(KLOSCAD 공동연구자, 2026-12-22)을 합치고 UNSUBSCRIBED_JSON(수신 거부)을 뺀다(2026-12-21). 저장소는 공개라
멤버 이메일을 database/recipients.json 에 넣으면 안 된다(2026-10-18).
형식: [{"email": "a@b.c"}, ...] 또는 {"recipients": [...]}. 인사는 실명 없이 모두 '선생님, 안녕하세요.'(2026-10-18 사용자 결정)
"""

import json
from urllib.parse import quote
import os
import re
import smtplib
import sys
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape

PAGES = "https://psykim.github.io/recode-weekly-automation/reports/"
HOMEPAGE = "https://recode.re.kr"


def issue_url(report_path: str) -> str:
    """이번 호를 연구팀 홈페이지 TRENDS 의 그 호로 — 홈페이지 유입을 늘린다(2026-12-18 사용자 결정).
    주소는 TRENDS 블록 JS 가 읽는 #issue-YYYYMMDD. 날짜는 보고서 파일 이름에서(색인의 날짜와 같다)."""
    m = re.search(r"recode_weekly_(\d{8})_", os.path.basename(report_path))
    return f"{HOMEPAGE}/TRENDS#issue-{m.group(1)}" if m else f"{HOMEPAGE}/TRENDS"

INTRO = ("RECODE WEEKLY는 분당서울대학교병원 치매극복연구센터(RECODE)가 매주 금요일 보내드리는 소식지입니다. "
         "지난 한 주 PubMed에 실린 치매·인지·신경퇴행 연구 가운데 영향력지수(IF) 10 이상 학술지의 논문을 골라 "
         "주요 논문은 한글 번역·요약과 함께 브리핑하고, "
         "RECODE 연구팀의 수상·활동·행사와 홈페이지 소식도 함께 전해 드립니다.")


def mask(email: str) -> str:
    """Actions 로그는 공개 — 주소를 그대로 찍지 않는다 (ab***@gmail.com)"""
    user, _, dom = email.partition('@')
    return f"{user[:2]}***@{dom}"


def report_meta(report_path: str) -> dict:
    """보고서 HTML 안의 메타(에디터 노트·하이라이트). 예전 보고서에는 없다 → 빈 dict."""
    try:
        s = open(report_path, encoding="utf-8").read()
        m = re.search(r'<script type="application/json" id="recode-meta">(.*?)</script>', s, re.S)
        return json.loads(m.group(1)) if m else {}
    except Exception:
        return {}


def report_date_of(report_path: str) -> str:
    m = re.search(r"recode_weekly_(\d{4})(\d{2})(\d{2})_", os.path.basename(report_path))
    return f"{m.group(1)}.{m.group(2)}.{m.group(3)}" if m else ""


class EmailSender:
    def __init__(self):
        self.smtp_server = os.environ.get('SMTP_SERVER', 'smtp.gmail.com')
        self.smtp_port = int(os.environ.get('SMTP_PORT', '587'))
        self.smtp_username = os.environ.get('SMTP_USERNAME')
        self.smtp_password = os.environ.get('SMTP_PASSWORD')
        self.sender_email = os.environ.get('SENDER_EMAIL')
        self.sender_name = os.environ.get('SENDER_NAME', 'RECODE WEEKLY')
        if not all([self.smtp_username, self.smtp_password, self.sender_email]):
            raise ValueError("이메일 설정이 누락되었습니다. 환경 변수를 확인해주세요.")

    def load_recipients(self) -> list:
        # 수동 실행에서 '시험 발송'을 고르면 보내는 사람 주소로만 보낸다
        if os.environ.get('TEST_ONLY', '').lower() == 'true':
            print("시험 발송 — 보내는 사람 주소로만")
            return [{"name": "", "email": self.sender_email}]
        def people_of(raw):
            data = json.loads(raw) if raw else []
            return data.get('recipients', []) if isinstance(data, dict) else data
        raw = os.environ.get('RECIPIENTS_JSON', '').strip()
        if raw:
            people = people_of(raw)
            source = "RECIPIENTS_JSON(Secret)"
        else:
            path = os.path.join(os.path.dirname(__file__), '..', 'database', 'recipients.json')
            if not os.path.exists(path):
                return []
            people = people_of(open(path, encoding='utf-8').read())
            source = "database/recipients.json"
        # 2026-12-21 추가 수신자(뇌인지과학과 교수 등)는 따로 둔 Secret 에서 합친다 — 기존 명단은 읽을 수 없어 덮어쓰지 않는다
        extra = people_of(os.environ.get('RECIPIENTS_EXTRA_JSON', '').strip())
        if extra:
            people = list(people) + list(extra)
            source += f" + RECIPIENTS_EXTRA_JSON {len(extra)}명"
        # 2026-12-22 KLOSCAD 공동연구자(대표 지시) — 또 다른 Secret. ONLY_COLLAB=true 면 이 명단에만 보낸다(지난 호를 새 수신자에게만 한 번 보낼 때).
        collab = people_of(os.environ.get('RECIPIENTS_COLLAB_JSON', '').strip())
        if os.environ.get('ONLY_COLLAB', '').lower() == 'true':
            people, source = list(collab), f"RECIPIENTS_COLLAB_JSON {len(collab)}명만"
        elif collab:
            people = list(people) + list(collab)
            source += f" + RECIPIENTS_COLLAB_JSON {len(collab)}명"
        # 2026-12-21 수신 거부 명단(Secret UNSUBSCRIBED_JSON: ["a@b.c", ...] 또는 [{"email": ...}])
        unsub = {(u.get('email') if isinstance(u, dict) else u).strip().lower()
                 for u in people_of(os.environ.get('UNSUBSCRIBED_JSON', '').strip()) if u}
        seen, merged, dropped = set(), [], 0
        for r in people:
            e = (r.get('email') or '').strip().lower()
            if not e or not r.get('active', True) or e in seen:
                continue
            seen.add(e)
            if e in unsub:
                dropped += 1
                continue
            merged.append(r)
        people = merged
        if dropped:
            source += f", 수신 거부 {dropped}명 제외"
        print(f"수신자 {len(people)}명 ({source})")
        return people

    def create_email_message(self, recipient: dict, report_path: str) -> MIMEMultipart:
        meta = report_meta(report_path)
        date = meta.get("date") or report_date_of(report_path)
        online = issue_url(report_path)                     # 단추: 홈페이지의 이번 호(서지·링크)
        full = PAGES + os.path.basename(report_path)        # 번역·요약까지 담긴 보고서(홈페이지엔 번역을 싣지 않는다)
        note = meta.get("editor_note") or ""
        highlights = meta.get("highlights") or []
        news = meta.get("site_news") or []          # 홈페이지 수상·활동·행사 새 글(2026-12-18)

        msg = MIMEMultipart('mixed')
        msg['From'] = f"{self.sender_name} <{self.sender_email}>"
        msg['To'] = recipient['email']
        unsub_mail = f"mailto:{self.sender_email}?subject={quote('RECODE WEEKLY 수신 거부')}&body={quote('이 주소로 RECODE WEEKLY를 그만 받겠습니다.')}"
        msg['List-Unsubscribe'] = f"<mailto:{self.sender_email}?subject={quote('RECODE WEEKLY unsubscribe')}>"
        msg['Subject'] = f"RECODE WEEKLY {date} — 이번 주 치매·인지 연구 {meta.get('total', '')}{'편' if meta.get('total') else ''}".rstrip(" —")

        # 2026-12-21 잡지형(홈페이지 AWARDS·PAPERS·TRENDS 와 같은 결): 종이색 바탕, 세리프 제호, 자간 넓은 머리표, 먹색 글자, 가는 괘선.
        # 메일 프로그램은 웹 글꼴·flex 를 못 믿으므로 표 + 인라인 스타일, 글꼴은 기기에 있는 세리프/고딕만 쓴다.
        INK, MUTE, RULE, ACC, PAPER = "#171714", "#6b6a64", "#d7d6cf", "#054d68", "#f6f5f0"
        SERIF = "'Times New Roman',Times,Georgia,'Nanum Myeongjo','AppleMyungjo',serif"
        SANS = "-apple-system,'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',Arial,sans-serif"
        a = f'style="color:{ACC};text-decoration:none;"'
        kick = lambda t: (f'<div style="font-family:Arial,sans-serif;font-size:11px;font-weight:700;letter-spacing:.22em;'
                          f'color:{ACC};text-transform:uppercase;margin:0 0 10px;">{t}</div>')
        note_html = "".join(f'<p style="margin:0 0 12px;">{escape(p)}</p>' for p in note.split("\n") if p.strip())
        hl_html = "".join(
            f'<tr><td valign="top" style="width:44px;padding:14px 0;border-top:1px solid {RULE};font-family:{SERIF};font-size:30px;line-height:1;font-weight:700;color:{RULE};">{n:02d}</td>'
            f'<td valign="top" style="padding:14px 0;border-top:1px solid {RULE};">'
            f'<div style="font-family:{SERIF};font-size:18px;line-height:1.4;font-weight:700;color:{INK};">{escape(h.get("title_ko") or h["title"])}</div>'
            f'<div style="margin-top:6px;font-size:12px;color:{MUTE};"><em style="font-family:{SERIF};font-size:13px;">{escape(h["journal"])}</em> · IF {h["if"]:g}'
            + (f' · <a href="{escape(h["pubmed"])}" {a}>PubMed</a>' if h.get("pubmed") else "")
            + (f' · <a href="{escape(h["fulltext"])}" {a}>{"무료 원문" if h.get("is_oa") else "출판사 원문"}</a>' if h.get("fulltext") else "")
            + '</div></td></tr>' for n, h in enumerate(highlights[:3], 1))
        chip = {"AWARDS": "#c8321e", "ACTIVITIES": "#00635F", "EVENTS": "#78396E", "HOME": INK}
        news_html = "".join(
            f'<tr><td valign="top" style="width:74px;padding:11px 0;border-top:1px solid {RULE};font-family:Arial,{SANS};font-size:11px;font-weight:700;letter-spacing:.08em;'
            f'color:{chip.get(n["board"], MUTE)};">{escape(n["label"])}</td>'
            f'<td valign="top" style="padding:10px 0;border-top:1px solid {RULE};">'
            f'<a href="{escape(n["url"])}" style="color:{INK};text-decoration:none;font-weight:600;">{escape(n["title"])}</a>'
            f'<span style="color:{MUTE};font-size:12px;">' + (f' · {escape(n["detail"])}' if n.get("detail") else "")
            + f' · {int(n["date"][5:7])}.{int(n["date"][8:10])}</span></td></tr>' for n in news[:12])
        boards = " · ".join(f'<a href="{HOMEPAGE}/{b}" {a}>{l}</a>' for b, l in (("AWARDS", "수상"), ("ACTIVITIES", "활동"), ("EVENTS", "행사")))
        tbl = 'role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;"'
        sec = f'margin:34px 0 0;padding-top:18px;border-top:2px solid {INK};'

        html_body = f"""<html><body style="margin:0;padding:0;background:{PAPER};">
<div style="max-width:640px;margin:0 auto;padding:28px 18px 32px;font-family:{SANS};color:{INK};line-height:1.7;font-size:15px;">
  <table {tbl}><tr>
    <td style="font-family:Arial,sans-serif;font-size:10px;font-weight:700;letter-spacing:.2em;color:{MUTE};">RESEARCH CENTER FOR OVERCOMING DEMENTIA</td>
    <td align="right" style="font-family:Arial,sans-serif;font-size:10px;font-weight:700;letter-spacing:.2em;color:{MUTE};white-space:nowrap;">{escape(date)}</td>
  </tr></table>
  <div style="border-top:3px solid {INK};margin-top:8px;padding:16px 0 12px;border-bottom:1px solid {INK};">
    <div style="font-family:{SERIF};font-size:46px;line-height:1;font-weight:900;letter-spacing:-.02em;color:{INK};">RECODE <span style="color:{ACC};">WEEKLY</span></div>
    <div style="margin-top:10px;font-family:Arial,{SANS};font-size:11px;font-weight:700;letter-spacing:.14em;color:{MUTE};">주간 논문 브리핑 · 연구팀 소식{f' · 이번 호 {meta.get("total")}편' if meta.get("total") else ''}</div>
  </div>
  <p style="margin:22px 0 10px;">선생님, 안녕하세요.</p>
  <p style="margin:0;color:{MUTE};font-size:13.5px;line-height:1.75;">{escape(INTRO)}</p>
  {f'<div style="{sec}">{kick("Editor&#39;s note · 이번 호 에디터 노트")}<div style="font-family:{SERIF};font-size:17px;line-height:1.8;color:{INK};">{note_html}</div></div>' if note_html else ''}
  {f'<div style="{sec}">{kick("Highlights · 이번 주 하이라이트")}<table {tbl}>{hl_html}</table><div style="border-top:1px solid {RULE};font-size:0;line-height:0;">&nbsp;</div></div>' if hl_html else ''}
  {f'<div style="{sec}">{kick("From the lab · 연구팀 소식")}<table {tbl}>{news_html}</table><div style="border-top:1px solid {RULE};padding-top:10px;font-size:12px;color:{MUTE};">홈페이지에서 더 보기: {boards}</div></div>' if news_html else ''}
  <div style="{sec}text-align:center;">
    <a href="{online}" style="display:inline-block;padding:13px 30px;background:{INK};color:#ffffff;text-decoration:none;font-family:Arial,{SANS};font-size:13px;font-weight:700;letter-spacing:.08em;margin:0 4px 8px;border:1px solid {INK};">이번 호 전체 보기 &rarr;</a>
    <a href="{HOMEPAGE}" style="display:inline-block;padding:13px 30px;background:{PAPER};color:{INK};text-decoration:none;font-family:Arial,{SANS};font-size:13px;font-weight:700;letter-spacing:.08em;margin:0 4px 8px;border:1px solid {INK};">RECODE 홈페이지 &rarr;</a>
    <p style="margin:12px 0 0;color:{MUTE};font-size:12.5px;">한글 번역·요약은 첨부한 HTML 파일이나 <a href="{full}" style="color:{MUTE};text-decoration:underline;">온라인 보고서</a>에서 보실 수 있습니다.</p>
  </div>
  <div style="margin-top:34px;padding-top:14px;border-top:1px solid {INK};text-align:center;color:{MUTE};font-size:12px;line-height:1.8;">
    분당서울대학교병원 치매극복연구센터 · <a href="{HOMEPAGE}" style="color:{MUTE};">recode.re.kr</a><br>
    더 받지 않으시려면 <a href="{unsub_mail}" style="color:{MUTE};text-decoration:underline;">수신 거부</a>를 눌러 주세요(이 메일에 회신하셔도 됩니다).
  </div>
</div></body></html>"""

        text_body = "\n".join([
            f"RECODE WEEKLY {date}", "", "선생님, 안녕하세요.", "", INTRO, "",
            *(["[이번 호 에디터 노트]", note, ""] if note else []),
            *(["[이번 주 하이라이트]"] + [f"- {h.get('title_ko') or h['title']} ({h['journal']}, IF {h['if']:g})" for h in highlights[:3]] + [""] if highlights else []),
            *(["[연구팀 소식]"] + [f"- [{n['label']}] {n['title']}" + (f" ({n['detail']})" if n.get("detail") else "") + f" {n['url']}" for n in news[:12]] + [""] if news else []),
            f"이번 호 전체 보기: {online}", f"RECODE 홈페이지: {HOMEPAGE}", f"한글 번역·요약 보고서: {full}", "", "분당서울대학교병원 치매극복연구센터 · recode.re.kr",
            f"더 받지 않으시려면 '수신 거부'라고 회신해 주세요: {self.sender_email}",
        ])

        alt = MIMEMultipart('alternative')
        alt.attach(MIMEText(text_body, 'plain', 'utf-8'))
        alt.attach(MIMEText(html_body, 'html', 'utf-8'))
        msg.attach(alt)

        if os.path.exists(report_path):
            with open(report_path, 'rb') as f:
                part = MIMEBase('text', 'html')
                part.set_payload(f.read())
            encoders.encode_base64(part)
            part.add_header('Content-Disposition', f'attachment; filename="RECODE_WEEKLY_{date.replace(".", "")}.html"')
            msg.attach(part)
        return msg

    def send_email(self, recipient: dict, report_path: str) -> bool:
        try:
            msg = self.create_email_message(recipient, report_path)
            with smtplib.SMTP(self.smtp_server, self.smtp_port) as server:
                server.starttls()
                server.login(self.smtp_username, self.smtp_password)
                server.send_message(msg)
            print(f"✅ 이메일 발송 성공: {mask(recipient['email'])}")
            return True
        except Exception as e:
            print(f"❌ 이메일 발송 실패 ({mask(recipient['email'])}): {str(e).replace(recipient['email'], mask(recipient['email']))}")
            return False

    def send_to_all(self, report_path: str):
        recipients = self.load_recipients()
        if not recipients:
            print("수신자가 없습니다.")
            return 0, 0
        print(f"총 {len(recipients)}명의 수신자에게 이메일을 발송합니다.")
        ok = sum(self.send_email(r, report_path) for r in recipients)
        print(f"\n발송 완료: {ok}/{len(recipients)} 성공")
        return ok, len(recipients)


def finish(ok: int, total: int) -> None:
    """한 명이라도 못 받으면 Actions 단계를 실패로 끝낸다(2026-10-18)."""
    if ok < total:
        print(f"::error::이메일 발송 실패 {total - ok}/{total}건 — SMTP 설정(앱 비밀번호)을 확인하세요.")
        sys.exit(1)
