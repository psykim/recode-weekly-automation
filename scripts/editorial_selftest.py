#!/usr/bin/env python3
"""오프라인 회귀 시험. python3 scripts/editorial_selftest.py
실제 백필·메일·네트워크 호출 없이 임시 파일과 모의 응답만 사용한다.
"""
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backfill_editorial as B
import build_trends as BT
import editorial as E
with patch("dotenv.load_dotenv"):
    import generate_report as G

DATE = "2026-12-18"
STAMP = "20261218_010203"
KEY = "FAKE-PRIVATE-KEY"
BODY = "PRIVATE-BODY"
DRAFT = "비공개검수초안문구입니다"
APPROVE = {"id": "111", "ok": True, "problem": ""}
EMPTY = dict.fromkeys(E.OUT_FIELDS, "")
HOLD = dict(EMPTY, mode="hold")


def paper(pid="111", types=("Journal Article",), abstract="METHODS: Cohort. RESULTS: Higher levels predicted decline."):
    return dict(pmid=pid, title="Study " + pid, journal="Brain", abstract=abstract, pub_types=list(types),
                detailed=True, impact_factor=40, korean_title="연구", authors="A", date="2026",
                korean_abstract="비공개번역", pubmed_url=f"https://pubmed.ncbi.nlm.nih.gov/{pid}/")


def card(pid="111", mode="research", **changes):
    row = dict(EMPTY, id=pid, mode=mode)
    if mode in ("research", "review", "perspective"):
        row.update(type="코호트", headline="연구결과를설명하는표제", summary="관찰" * 32)
        if mode != "perspective":
            row["comment"] = "해석" * 18
    row.update(changes)
    return row


def generate(items, results, papers=None):
    with patch.object(E, "_gemini_json", side_effect=[{"items": items}, {"results": results}]) as calls:
        output = E.run(DATE, papers or [paper()], key=KEY)
    return (*output, calls)


def generator():
    gen = G.RecodeWeeklyGenerator.__new__(G.RecodeWeeklyGenerator)
    gen.current_date = datetime.datetime.fromisoformat(DATE)
    gen.report_date = DATE.replace("-", ".")
    gen.editor_note, gen.editor_source = "서문", "template"
    gen.google_api_key = KEY
    return gen


class Offline(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"GEMINI_API_KEY": ""}))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("network disabled")))

    def assertCounts(self, meta, report, count):
        self.assertNotIn("check_model", meta)
        self.assertIn("checker", meta)
        self.assertEqual(meta["held"], count)
        self.assertEqual(meta["counts"]["held"], count)
        self.assertEqual(report["counts"], meta["counts"])
        self.assertEqual(len(report["held"]), count)


class Validation(Offline):
    def test_mode_priority(self):
        cases = []
        for t in ("Retraction", "Retraction Notice", "Retraction of Publication", "Retracted Publication",
                  "Correction", "Published Erratum", "Erratum", "Expression of Concern"):
            for abstract in ("", "results"):
                cases.append((paper(types=[t, "Letter", "Journal Article"], abstract=abstract), "hold"))
        for t in ("Letter", "Comment", "Reply", "Editorial", "News"):
            for abstract in ("", "results"):
                cases.append((paper(types=[t, "Journal Article", "Review"], abstract=abstract), "commentary"))
        for t in ("Personal View", "forum", "VIEWPOINT"):
            cases.append((paper(types=[t, "Review"]), "perspective"))
            cases.append((paper(types=[t, "Review"], abstract="  "), "no_abstract"))
        for t in ("Review", "Systematic Review", "Meta-Analysis"):
            cases.append((paper(types=[t, "Journal Article"]), ["review", "perspective"]))
        # 원저·종설·관점은 PubMed 표기로 가르기 어려워 모델이 초록 내용으로 고른다(2026-12-18)
        cases += [(paper(), ["research", "review", "perspective"]), (paper(abstract="short"), ["research", "review", "perspective"]),
                  (paper(abstract="No abstract available"), "no_abstract"),
                  (dict(paper(), title="Expression of concern: Study"), "hold"),
                  (dict(paper(abstract=""), title="Authors' reply"), "commentary"),
                  (dict(paper(types=["Review"]), title="Personal View: Study"), "perspective"),
                  (paper(types=["Review"], abstract="In this Forum, we discuss tau."), "perspective")]
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(E.allowed_modes(source), expected if isinstance(expected, list) else [expected])
                for mode in E.MODES:
                    ok, held, *_ = E.validate({"items": [card(mode=mode)]}, [source])
                    allowed = expected if isinstance(expected, list) else [expected]
                    if mode not in allowed:                      # 허용되지 않은 mode 는 반드시 보류
                        self.assertFalse(ok, (mode, held))
                    elif not isinstance(expected, list):         # 하나로 정해지는 경우는 통과해야 한다
                        self.assertTrue(ok, (mode, held))

    def test_lengths_and_optional_headline(self):
        for mode, types in [("research", []), ("review", ["Review"]), ("perspective", ["Viewpoint"])]:
            bounds = {"type": (2, 16), "headline": (10, 48), "summary": (60, 160), "comment": (25, 90)}
            if mode == "perspective":
                del bounds["comment"]
                bounds["summary"] = (20, 100)
            for field, (lo, hi) in bounds.items():
                for n in (lo - 1, lo, hi, hi + 1):
                    row = card(mode=mode, **{field: "가" * n})
                    ok, held, *_ = E.validate({"items": [row]}, [paper(types=types)])
                    self.assertEqual(bool(ok), lo <= n <= hi, (mode, field, n, held))
        row = card(mode="perspective", headline="")
        for omit in (False, True):
            if omit:
                del row["headline"]
            ok, *_ = E.validate({"items": [row]}, [paper(types=["forum"])])
            self.assertEqual(ok["111"]["headline"], "")

    def test_nfc_surrogates_and_schema(self):
        nfd = unicodedata.normalize("NFD", "가" * 36)
        ok, *_ = E.validate({"items": [card(headline=nfd)]}, [paper()])
        self.assertEqual(ok["111"]["headline"], "가" * 36)
        for field in E.OUT_FIELDS:
            for bad in ("\ud800", "\udfff"):
                row = card()
                row[field] += bad
                ok, held, drafts, _ = E.validate({"items": [row]}, [paper()])
                self.assertFalse(ok)
                self.assertIn("UTF-8", held["111"])
                json.dumps(drafts, ensure_ascii=False).encode()
        for row in (card(comment=1), card(type=""), card(headline="A"*19), card(summary="획기적" + "가"*70),
                    card(headline="**" + "가"*15), card(extra="x"), card(mode="bogus")):
            self.assertFalse(E.validate({"items": [row]}, [paper()])[0])
        for mode, source in [("commentary", paper(types=["News"])), ("no_abstract", paper(abstract="")),
                             ("perspective", paper(types=["Forum"]))]:
            self.assertFalse(E.validate({"items": [card(mode=mode, comment="가"*30)]}, [source])[0])

    def test_ids_and_malformed_items(self):
        ok, held, _, unknown = E.validate({"items": [card(), card(111), card("333"), None]},
                                        [paper(), paper("222")])
        self.assertFalse(ok)
        self.assertEqual(set(held), {"111", "222"})
        self.assertEqual(unknown, ["333", None])
        for raw in (None, [], {}, {"items": "bad"}):
            self.assertIn("111", E.validate(raw, [paper()])[1])


class Pipeline(Offline):
    def test_exactly_one_explicit_approval(self):
        reject = dict(APPROVE, ok=False, problem="불일치")
        for rows in ([], [APPROVE, APPROVE], [reject, APPROVE], [APPROVE, reject],
                     [APPROVE, {"id": 111}], [dict(APPROVE, id="999")], [{"id": "111", "ok": True}],
                     [dict(APPROVE, ok=1)], [dict(APPROVE, ok="true")], [dict(APPROVE, ok=False)],
                     [dict(APPROVE, problem=None)], [dict(APPROVE, problem=" ")], [dict(APPROVE, problem="오류")]):
            with self.subTest(rows=rows):
                eds, meta, report, _ = generate([card()], rows)
                self.assertEqual(eds, {"111": HOLD})
                self.assertCounts(meta, report, 1)
        eds, meta, report, _ = generate([card()], [APPROVE])
        self.assertEqual(eds["111"]["mode"], "research")
        self.assertEqual(meta["status"], "ok")
        self.assertNotEqual(meta["checker"], meta["model"])
        self.assertCounts(meta, report, 0)

    def test_empty_cards_require_independent_check(self):
        sources = [paper(types=["Reply"], abstract=""), paper("222", abstract="")]
        items = [card(mode="commentary"), card("222", "no_abstract")]
        for rows in ([], [APPROVE], [APPROVE, dict(APPROVE, id="222")]):
            eds, meta, report, calls = generate(items, rows, sources)
            prompt = calls.call_args_list[1].args[1]
            check = json.loads(prompt.split("ITEMS:\n")[-1])
            self.assertEqual([(x["id"], x["mode"], x["card"]) for x in check],
                             [("111", "commentary", {}), ("222", "no_abstract", {})])
            self.assertEqual(eds["111"]["mode"], "commentary" if rows else "hold")
            self.assertEqual(eds["222"]["mode"], "no_abstract" if len(rows) == 2 else "hold")
            self.assertCounts(meta, report, 2 - len(rows))

    def test_zero_matches_fails_partial_holds(self):
        for items in ([], [card("999")], [None, {}]):
            eds, meta, report, calls = generate(items, [])
            self.assertEqual((eds, meta["status"], calls.call_count), ({}, "failed", 1))
            self.assertCounts(meta, report, 1)
        eds, meta, report, _ = generate([card()], [APPROVE], [paper(), paper("222")])
        self.assertEqual(eds["222"], HOLD)
        self.assertCounts(meta, report, 1)

    def test_hold_only(self):
        eds, meta, report, calls = generate([card(mode="hold", headline=DRAFT)], [])
        self.assertEqual((eds, calls.call_count), ({"111": HOLD}, 1))
        self.assertCounts(meta, report, 1)
        self.assertNotIn(DRAFT, json.dumps([eds, meta], ensure_ascii=False))

    def test_checker_never_falls_back_to_generator(self):
        for models in ([E.EDITORIAL_MODELS[0]], E.CHECK_MODELS):
            with patch.object(E, "CHECK_MODELS", models), patch.object(E, "_gemini_json") as api:
                api.side_effect = [{"items": [card(), card("222", comment="")]}] + [RuntimeError(KEY)] * len(models)
                eds, meta, report = E.run(DATE, [paper(), paper("222")], KEY)
                calls = [c.args[0] for c in api.call_args_list]
                # 시험 환경엔 Gemini 키만 있다 — 다른 제공자(openai·codex·claude) 항목은 건너뛴다. 생성 모델은 검수에 다시 쓰지 않는다.
                expect = [E._spec(m)[1] for m in models if E._spec(m)[0] == "gemini" and E._spec(m)[1] != calls[0]]
                self.assertEqual(calls[1:], expect)
                self.assertEqual((eds, meta["status"], meta["checker"]), ({}, "failed", None))
                self.assertCounts(meta, report, 2)
                self.assertNotIn(KEY, E.format_report(report))

    def test_skip_empty_generation_and_unexpected_failure(self):
        for rows, key, status in (([paper()], None, "skipped"), ([], KEY, "empty"), ([paper()], KEY, "failed")):
            with patch.object(E, "_gemini_json", side_effect=RuntimeError(KEY + BODY)):
                eds, meta, report = E.run(DATE, rows, key)
                self.assertEqual((eds, meta["status"]), ({}, status))
                self.assertCounts(meta, report, 0)
                self.assertNotIn(KEY, json.dumps(report))
        with patch.object(E, "generate", side_effect=RuntimeError(KEY + BODY)):
            eds, meta, report = E.run(DATE, [paper()], KEY)
            self.assertEqual((eds, meta["status"]), ({}, "failed"))
            self.assertCounts(meta, report, 0)
            self.assertNotIn(KEY, json.dumps([meta, report]))

    def test_http_body_exception_and_secret_never_written(self):
        bad = Mock(status_code=403, text=KEY + BODY)
        malformed = Mock(status_code=200)
        malformed.json.side_effect = ValueError(KEY + BODY)
        reflected = Mock(status_code=200)
        reflected.json.return_value = {"candidates": [{"content": {"parts": [
            {"text": json.dumps({"items": [card(headline=KEY + BODY)]})}]}}]}
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            for response in (bad, malformed, reflected):
                with patch.object(E.requests, "post", return_value=response):
                    eds, meta, report = E.run(DATE, [paper()], KEY)
                self.assertEqual((eds, meta["status"]), ({}, "failed"))
                if response is bad:
                    self.assertIn("HTTP 403", E.format_report(report))
                B.write_reports(Path(tmp), STAMP, report, [])
                for path in Path(tmp).iterdir():
                    for secret in (KEY, BODY):
                        self.assertNotIn(secret, path.read_text())
        with patch.object(G.requests, "post", side_effect=[bad, RuntimeError(KEY + BODY)]), redirect_stdout(io.StringIO()) as log:
            generator()._translate_title("Title")
            generator()._summarize_abstract("Study text")
        self.assertNotIn(KEY, log.getvalue())
        self.assertNotIn(BODY, log.getvalue())

    def test_weekly_service_key_echo_falls_back(self):
        gen = generator()
        response = Mock(status_code=200)
        response.json.return_value = {
            "data": {"translations": [{"translatedText": KEY + BODY}]},
            "candidates": [{"content": {"parts": [{"text": KEY + BODY * 15}]}}],
            "results": [{"ids": {"pmid": "111"}, "open_access": {"oa_url": "https://example.org/" + KEY}}],
        }
        row = paper()
        with patch.dict(os.environ, {"GEMINI_API_KEY": KEY, "OPENALEX_API_KEY": KEY}), \
             patch.object(G.requests, "post", return_value=response), patch.object(G.requests, "get", return_value=response), \
             redirect_stdout(io.StringIO()) as log:
            row["korean_title"] = gen._translate_title("Title")
            row["korean_abstract"] = gen._summarize_abstract("Study text")
            gen._attach_fulltext([row])
            gen.editor_note, gen.editor_source = gen._editor_note([row])
            html = gen.generate_html([row])
        self.assertEqual(gen.editor_source, "template")
        for secret in (KEY, BODY):
            self.assertNotIn(secret, log.getvalue() + html)

    def test_checker_echo_and_error_are_private(self):
        replies = [{"results": [dict(APPROVE, problem=KEY + BODY)]}, RuntimeError(KEY + BODY)]
        with patch.object(E, "CHECK_MODELS", ["checker1", "checker2"]), \
             patch.object(E, "_gemini_json", side_effect=[{"items": [card()]}, *replies]):
            eds, meta, report = E.run(DATE, [paper()], KEY)
        self.assertEqual((eds, meta["status"]), ({}, "failed"))
        self.assertCounts(meta, report, 1)
        for secret in (KEY, BODY):
            self.assertNotIn(secret, json.dumps(report))
            self.assertNotIn(secret, E.format_report(report))

    def test_retry_recomputes_timeout(self):
        with patch.object(E.time, "monotonic", side_effect=[0, 0, 24, 34]), patch.object(E.time, "sleep"), \
             patch.object(E.requests, "post", return_value=Mock(status_code=503, text=KEY)) as api:
            with self.assertRaises(E._HTTPFailure):
                E._gemini_json("mock", "prompt", KEY, timeout=40)
            self.assertEqual([x.kwargs["timeout"] for x in api.call_args_list], [40, 6])


class Storage(Offline):
    def test_only_success_skipped(self):
        for status in ("ok", "failed", "skipped", "empty", None):
            issue = {"ed_meta": {"status": status}}
            self.assertEqual(B.should_skip(issue), status == "ok")
            self.assertFalse(B.should_skip(issue, force=True))
        self.assertFalse(B.should_skip({}))

    def test_report_directory_and_link_collisions(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            base = Path(tmp)
            public = base / "issues"
            public.mkdir()
            alias = base / "alias"
            alias.symlink_to(public, target_is_directory=True)
            for path in (public, alias, public / "private", base / "new" / ".." / "issues"):
                with self.assertRaises(ValueError):
                    B.report_directory(public, path)
            self.assertFalse(list(public.iterdir()))
            private = B.report_directory(public, base / "reports")
            path = public / (STAMP + ".json")
            path.write_text("{}")
            (private / (STAMP + ".editorial.json")).symlink_to(path)
            eds, meta, report, _ = generate([card(headline=DRAFT)], [])
            B.write_reports(private, STAMP, report, [])
            self.assertEqual(path.read_text(), "{}")
            self.assertEqual({p.name for p in private.iterdir()}, {STAMP + ".editorial.md", STAMP + ".editorial.json"})
            for f in private.iterdir():
                self.assertIn(DRAFT, f.read_text())
                self.assertEqual(f.stat().st_mode & 0o077, 0)

    def test_write_only_checked_cards_and_never_reports(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            path = Path(tmp) / (STAMP + ".json")
            issue = {"sections": [{"papers": [{"detailed": True, "pubmed": paper(pid)["pubmed_url"]}]}
                                  for pid in ("111", "222", "111")]}
            original = json.dumps(issue)
            path.write_text(original)
            for status in ("failed", "skipped"):
                B.save_issue(path, issue, {"111": card(headline=DRAFT)}, {"status": status})
                self.assertEqual(path.read_text(), original)
            eds, meta, report, _ = generate([card(), card("222", headline=DRAFT)], [APPROVE], [paper(), paper("222")])
            with self.assertRaises(ValueError):
                B.save_issue(path, issue, eds, dict(meta, checker=meta["model"]))
            self.assertEqual(path.read_text(), original)
            B.save_issue(path, issue, eds, meta)
            output = json.loads(path.read_text())
            self.assertNotIn(DRAFT, path.read_text())
            self.assertNotIn("check_model", output["ed_meta"])
            first, second, third = [s["papers"][0] for s in output["sections"]]
            self.assertEqual(first["ed"]["mode"], "research")
            self.assertEqual(second["ed"], HOLD)
            self.assertNotIn("ed", third)

    def test_last_utf8_guard_and_invalid_metadata(self):
        gen = generator()
        eds, meta, *_ = generate([card()], [APPROVE])
        for cards, info in [({"111": dict(eds["111"], summary="가"*80+"\ud800")}, meta),
                            (eds, dict(meta, generated="\udfff")), (eds, dict(meta, generated=set())),
                            (eds, dict(meta, checker=meta["model"])), (eds, dict(meta, status="failed"))]:
            gen.editorial, gen.editorial_meta = cards, info
            html = gen.generate_html([paper()])
            html.encode("utf-8")
            parsed = BT.parse_report(html)
            self.assertEqual(parsed["ed_meta"]["status"], "failed")
            self.assertNotIn("ed", parsed["sections"][0]["papers"][0])
            self.assertEqual(parsed["note"], "서문")
        for status in ("failed", "skipped"):
            self.assertEqual(BT.public_editorial(eds, dict(meta, status=status))[0], {})
        self.assertEqual(BT.public_editorial(eds, None), ({}, {}))
        self.assertIsNone(BT.parse_report("<html></html>")["ed_meta"])


# 실제 editorial.py 를 실행하되 -S 로 외부 패키지를 차단하고 아래 모의 requests 만 제공한다.
FAKE_REQUESTS = """
import json as js
import os
import sys
import time

scenario = os.environ["SCENARIO"]
print("PRIVATE-BODY", file=sys.stderr, flush=True)
if scenario == "crash":
    sys.exit(17)
if scenario == "invalid":
    print("PRIVATE-BODY")
    sys.exit(0)

class Response:
    status_code = 200
    def __init__(self, data):
        self.data = data
    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": self.data}]}}]}

def post(url, headers, json, timeout):
    if scenario == "timeout":
        with open(os.environ["MARKER"], "w") as marker:
            marker.write("waiting")
        time.sleep(30)
    if scenario == "no_key":
        sys.exit(18)
    prompt = json["contents"][0]["parts"][0]["text"]
    if "PAPERS:" in prompt:
        return Response(os.environ["GENERATION"])
    return Response(os.environ["VERDICTS"])
"""


class WeeklyChild(Offline):
    def exercise(self, scenario):
        gen = generator()
        self.assertEqual(gen.EDITORIAL_BUDGET, 900)
        if scenario == "timeout":
            gen.EDITORIAL_BUDGET = 0.4
        rows = [paper(), dict(paper("222"), impact_factor=20), dict(paper("333"), detailed=False)]
        gen.fetch_papers = Mock(return_value=rows)
        gen._editor_note = Mock(return_value=("서문", "template"))
        gen.save_report = Mock(return_value="mock.html")
        env = {"SCENARIO": scenario, "GEMINI_API_KEY": KEY if scenario != "no_key" else "",
               "GENERATION": json.dumps({"items": [card(), card("222", headline=DRAFT)]}),
               "VERDICTS": json.dumps({"results": [APPROVE, {"id": "222", "ok": False, "problem": BODY}]})}
        real_run = subprocess.run

        def isolated_run(cmd, **kwargs):
            self.assertEqual(Path(cmd[1]), HERE / "editorial.py")
            self.assertNotIn(KEY, str(cmd))
            self.assertNotIn(KEY.encode(), kwargs["input"])
            self.assertTrue(0 < kwargs["timeout"] <= gen.EDITORIAL_BUDGET)
            return real_run([cmd[0], "-S", *cmd[1:]], env=env, **kwargs)

        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            Path(tmp, "requests.py").write_text(FAKE_REQUESTS)
            env["PYTHONPATH"] = tmp
            env["MARKER"] = str(Path(tmp, "api-started"))
            started = time.monotonic()
            with patch.dict(os.environ, env), patch.object(G.subprocess, "run", side_effect=isolated_run) as child, \
                    redirect_stdout(io.StringIO()) as log:
                gen.run()
            elapsed = time.monotonic() - started
            if scenario == "timeout":
                self.assertEqual(Path(env["MARKER"]).read_text(), "waiting")
            child.assert_called_once()
            gen.save_report.assert_called_once()
        html = gen.save_report.call_args.args[0]
        html.encode("utf-8")
        for secret in (DRAFT, KEY, BODY):
            self.assertNotIn(secret, html)
            self.assertNotIn(secret, log.getvalue())
        self.assertNotIn(card()["headline"], log.getvalue())
        parsed = BT.parse_report(html)
        self.assertEqual(parsed["note"], "서문")
        self.assertNotIn("비공개번역", json.dumps(parsed, ensure_ascii=False))
        papers = [s["papers"][0] for s in parsed["sections"]]
        self.assertEqual(len(papers), 3)
        self.assertNotIn("ed", papers[2])
        meta = parsed["ed_meta"]
        self.assertEqual(meta["held"], meta["counts"]["held"])
        if scenario == "success":
            self.assertIn("PMID 222", log.getvalue())
            self.assertEqual(meta["status"], "ok")
            self.assertEqual(meta["held"], 1)
            self.assertNotEqual(meta["model"], meta["checker"])
            self.assertEqual(papers[0]["ed"]["headline"], card()["headline"])
            self.assertEqual(papers[1]["ed"], HOLD)
        else:
            self.assertEqual(meta["status"], "skipped" if scenario == "no_key" else "failed")
            self.assertFalse(any("ed" in p for p in papers))
            if scenario == "timeout":
                self.assertEqual(meta["reason"], "timeout")
                self.assertLess(elapsed, 3)
            if scenario == "crash":
                self.assertEqual(meta["reason"], "process_error")

    def test_success(self):
        self.exercise("success")

    def test_timeout(self):
        self.exercise("timeout")

    def test_crash(self):
        self.exercise("crash")

    def test_no_key(self):
        self.exercise("no_key")

    def test_invalid_output(self):
        self.exercise("invalid")


if __name__ == "__main__":
    unittest.main(verbosity=2)
