#!/usr/bin/env python3
"""지난 호 TRENDS 호 파일(web/trends/<stamp>.json)에 해설 카드(ed)와 생성 기록(ed_meta)을 채운다.

왜: build_trends.py 는 이미 만든 호를 다시 파싱하지 않는다(IF 교정을 지키려고). 그래서 해설이 생기기 전의 호에는
보고서를 다시 읽는 대신 이 스크립트가 PMID 로 PubMed 초록을 다시 받아 editorial.run(생성 → 로컬 검사 → 다른 모델 검수)을
돌리고, 호 파일에 제자리로 써 넣는다. 주간 실행과 같은 editorial.py 를 쓴다.

대상: 앞 두 섹션의 자세히 실린 논문(detailed=true) 가운데 PubMed 링크가 있는 것.
건너뜀: ed_meta.status 가 ok 인 호(--force 로 다시). 생성·검수가 실패한 호는 파일을 건드리지 않는다(다음에 다시 돌리면 된다).
보고: --report-dir 에 호마다 <stamp>.editorial.md(보류 논문·검수 지적)와 <stamp>.editorial.json(전체 기록, 보류 초안 포함)을 쓴다.
키: 환경 변수 GEMINI_API_KEY, 없으면 macOS 키체인(gemini-media-api-key). 키는 출력하지도 파일에 쓰지도 않는다.

사용:
  python3 scripts/backfill_editorial.py 20261217_192802 --report-dir <폴더>
  python3 scripts/backfill_editorial.py --since 2026-11-01 --report-dir <폴더>
  python3 scripts/backfill_editorial.py --all --report-dir <폴더>          # 색인(index.json)에 오른 호 전부
  python3 scripts/backfill_editorial.py 20261217_192802 --report-dir <폴더> --dry-run   # 모델 호출 없이 대상·mode 만
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from . import editorial
    from .build_trends import public_editorial
else:
    import editorial
    from build_trends import public_editorial

ROOT = Path(__file__).resolve().parent.parent
PMID_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)")
STAMP_RE = re.compile(r"^\d{8}_\d{6}$")


def api_key():
    """GEMINI_API_KEY → 없으면 키체인. 값은 돌려주기만 한다(출력·저장 금지)."""
    k = (os.getenv("GEMINI_API_KEY") or "").strip()
    if k:
        return k
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", "gemini-media-api-key", "-w"],
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None
    except Exception:
        return None


def pick_issues(trends: Path, stamps, all_, since):
    """명시한 stamp 는 그대로, --all·--since 는 색인(index.json, 홈페이지에 보이는 호)에서 고른다."""
    files = []
    for s in stamps or []:
        s = s.removesuffix(".json")
        if not STAMP_RE.match(s):
            sys.exit(f"stamp 형식이 아님: {s} (예: 20261217_192802)")
        files.append(trends / f"{s}.json")
    if all_ or since:
        idx = json.loads((trends / "index.json").read_text(encoding="utf-8"))
        for i in idx.get("issues", []):
            if since and (i.get("date") or "") < since:
                continue
            files.append(trends / f"{i['stamp']}.json")
    out, seen = [], set()
    for f in files:
        if f.name not in seen:
            seen.add(f.name)
            out.append(f)
    return out


def targets_of(issue: dict):
    """앞 두 섹션의 자세히 실린 논문 → [(논문 dict, pmid)]."""
    out = []
    for s in (issue.get("sections") or [])[:2]:
        for p in s.get("papers") or []:
            m = PMID_RE.search(p.get("pubmed") or "")
            if p.get("detailed") and m:
                out.append((p, m.group(1)))
    return out


def write_json_atomic(path: Path, data: dict):
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def report_directory(trends: Path, directory: Path) -> Path:
    trends, directory = trends.resolve(), directory.resolve()
    if (directory == trends or trends in directory.parents
            or (directory.exists() and trends.exists() and directory.samefile(trends))):
        raise ValueError("비공개 --report-dir 은 공개 호 폴더 밖에 지정하세요")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def should_skip(issue, force=False, dry_run=False):
    meta = issue.get("ed_meta")
    return not force and not dry_run and isinstance(meta, dict) and meta.get("status") == "ok"


def write_private(path, text):
    # 기존 링크를 따라가 호 파일을 덮어쓰지 않는다. 로컬 보고서는 소유자만 읽는다.
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(text.encode("utf-8", errors="backslashreplace"))
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def write_reports(directory, stamp, report, not_found):
    report = dict(report, stamp=stamp, pubmed_not_found=not_found)
    md = editorial.format_report(report)
    if not_found:
        md += f"\n## PubMed 에서 못 찾은 PMID\n\n" + "\n".join(f"- {x}" for x in not_found) + "\n"
    path = directory / f"{stamp}.editorial.md"
    write_private(path, md)
    write_private(directory / f"{stamp}.editorial.json", json.dumps(report, ensure_ascii=False, indent=1))
    return path


def save_issue(path, issue, eds, meta):
    """실패·건너뜀은 원본을 그대로 두고 성공한 공개 결과만 원자적으로 바꾼다."""
    if meta.get("status") != "ok":
        return
    eds, meta = public_editorial(eds, meta)
    for section in (issue.get("sections") or [])[:2]:
        for paper in section.get("papers") or []:
            paper.pop("ed", None)
    for paper, pmid in targets_of(issue):
        if pmid in eds:
            paper["ed"] = eds[pmid]
    issue["ed_meta"] = meta
    write_json_atomic(path, issue)


def main():
    ap = argparse.ArgumentParser(description="지난 호 TRENDS 호 파일에 해설(ed·ed_meta) 채우기")
    ap.add_argument("stamps", nargs="*", help="호 stamp (예: 20261217_192802)")
    ap.add_argument("--all", action="store_true", help="색인(index.json)에 오른 호 전부")
    ap.add_argument("--since", help="이 날짜(YYYY-MM-DD) 이후 호(색인 기준)")
    ap.add_argument("--force", action="store_true", help="ed_meta 가 이미 있어도 다시 만든다")
    ap.add_argument("--report-dir", required=True, help="호마다 보류·검수 보고를 쓸 폴더")
    ap.add_argument("--trends", default=str(ROOT / "web" / "trends"), help="호 파일 폴더(기본 web/trends)")
    ap.add_argument("--dry-run", action="store_true", help="모델을 부르지 않고 대상·초록 유무·허용 mode 만 보인다")
    a = ap.parse_args()
    if not (a.stamps or a.all or a.since):
        ap.error("stamp, --all, --since 중 하나는 있어야 한다")
    if a.since and not re.match(r"^\d{4}-\d{2}-\d{2}$", a.since):
        ap.error("--since 는 YYYY-MM-DD")

    trends = Path(a.trends)
    try:
        report_dir = report_directory(trends, Path(a.report_dir))
    except ValueError as exc:
        ap.error(str(exc))
    key = None if a.dry_run else api_key()
    if not a.dry_run and not key:
        sys.exit("Gemini API 키 없음 — GEMINI_API_KEY 또는 키체인 gemini-media-api-key")

    summary = []
    for f in pick_issues(trends, a.stamps, a.all, a.since):
        stamp = f.stem
        if not f.exists():
            print(f"[{stamp}] 호 파일 없음 — 건너뜀")
            summary.append({"stamp": stamp, "result": "missing"})
            continue
        issue = json.loads(f.read_text(encoding="utf-8"))
        if should_skip(issue, a.force, a.dry_run):
            print(f"[{stamp}] 이미 ed_meta 있음(status={issue['ed_meta'].get('status')}) — 건너뜀(--force 로 다시)")
            summary.append({"stamp": stamp, "result": "skipped"})
            continue
        targets = targets_of(issue)
        if not targets:
            print(f"[{stamp}] 자세히 실린 논문(PubMed 링크) 없음 — 건너뜀")
            summary.append({"stamp": stamp, "result": "no-targets"})
            continue

        try:
            info = editorial.fetch_abstracts([pmid for _, pmid in targets])
        except Exception:
            print(f"[{stamp}] PubMed 초록 받기 실패 — 건너뜀")
            summary.append({"stamp": stamp, "result": "pubmed-failed"})
            continue
        not_found = [pmid for _, pmid in targets if pmid not in info]
        papers = [{"pmid": pmid, "title": info[pmid]["title"] or p.get("title") or "",
                   "journal": p.get("journal") or info[pmid]["journal"],
                   "abstract": info[pmid]["abstract"], "pub_types": info[pmid]["pub_types"]}
                  for p, pmid in targets if pmid in info]

        if a.dry_run:
            rows = [f"- {p['pmid']} · 초록 {'있음' if editorial.has_abstract(p) else '없음'} · "
                    f"{', '.join(p['pub_types'])} → {'/'.join(editorial.allowed_modes(p))} · {p['title'][:70]}"
                    for p in papers]
            write_private(report_dir / f"{stamp}.dry-run.md",
                f"# dry-run {stamp}\n\n" + "\n".join(rows) + (f"\n\nPubMed 에서 못 찾음: {not_found}\n" if not_found else "\n")
                + "\n## 생성 프롬프트\n\n```\n" + editorial.build_generate_prompt(issue.get("date"), papers) + "\n```\n")
            print(f"[{stamp}] dry-run: 대상 {len(papers)}편(못 찾음 {len(not_found)}) → {report_dir / (stamp + '.dry-run.md')}")
            summary.append({"stamp": stamp, "result": "dry-run", "papers": len(papers)})
            continue

        t0 = time.time()
        eds, meta, report = editorial.run(issue.get("date") or stamp, papers, key=key)
        report_path = write_reports(report_dir, stamp, report, not_found)
        save_issue(f, issue, eds, meta)
        if meta["status"] != "ok":
            print(f"[{stamp}] 해설 실패({meta['status']}) — 호 파일은 그대로. 보고: {report_path}")
            summary.append({"stamp": stamp, "result": meta["status"], "reason": meta["reason"]})
            continue

        c = meta["counts"]
        print(f"[{stamp}] {time.time() - t0:.0f}초 · " + " · ".join(f"{k} {v}" for k, v in c.items())
              + f" · 생성 {meta['model']} / 검수 {meta['checker']}")
        summary.append({"stamp": stamp, "result": "ok", "counts": c})

    print(json.dumps(summary, ensure_ascii=False))
    return 1 if any(x["result"] in ("failed", "pubmed-failed") for x in summary) else 0


if __name__ == "__main__":
    sys.exit(main())
