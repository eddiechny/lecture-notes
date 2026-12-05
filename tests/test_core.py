import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from app import config, media, proc, progress, summarize, text
from app import transcribe_worker as worker


def seg(start, end, words="문장입니다"):
    return {"start": start * 1000, "end": end * 1000, "text": words}


class TextTests(unittest.TestCase):
    def test_script_groups_about_30_seconds_with_gray_time(self):
        out = text.script_markdown([seg(0, 15, "가"), seg(15, 31, "나"), seg(65, 70, "다")])
        self.assertEqual(out, '<span color="gray">0:00 </span>가 나\n\n<span color="gray">1:05 </span>다')

    def test_notion_tabs_shape_has_no_padding_blank_lines(self):
        out = text.notion_content("# 제목\n\n**굵게** x_1 < 2", "스크립트 내용")
        self.assertTrue(out.startswith("<tabs>\n<tab>\n요약\n\n# 제목\n\n<b>굵게</b> x\\_1 &lt; 2\n</tab>\n<tab>\n스크립트\n\n"))
        self.assertTrue(out.endswith("스크립트 내용\n</tab>\n</tabs>\n"))

    def test_escape_keeps_span_tags(self):
        self.assertEqual(text.notion_escape('<span color="gray">1:00 </span>$x'), '<span color="gray">1:00 </span>\\$x')

    def test_missing_tail_with_sound_warns(self):
        self.assertEqual(len(text.check_transcript([seg(0, 100)], 400, [True] * 40)), 1)

    def test_missing_tail_that_is_silent_is_fine(self):
        self.assertEqual(text.check_transcript([seg(0, 100)], 400, [True] * 10 + [False] * 30), [])

    def test_repeated_hallucination_warns(self):
        segments = [seg(i, i + 1, "감사합니다") for i in range(30)]
        self.assertIn("반복", text.check_transcript(segments, 30, [True] * 3)[0])

    def test_summary_needs_the_three_sections(self):
        good = "# 제목\n## 개요\n## 핵심 개념\n## 상세 노트\n" + "가" * 400
        self.assertTrue(text.valid_summary(good))
        self.assertFalse(text.valid_summary(good.replace("## 개요", "")))


class HoleTests(unittest.TestCase):
    def test_finds_long_gap_with_sound(self):
        self.assertEqual(worker.find_holes([seg(0, 100), seg(200, 300)], 300, [True] * 30), [(100.0, 200)])

    def test_silent_gap_is_not_a_hole(self):
        loud = [True] * 10 + [False] * 10 + [True] * 10
        self.assertEqual(worker.find_holes([seg(0, 100), seg(200, 300)], 300, loud), [])

    def test_missing_tail_is_a_hole(self):
        self.assertEqual(worker.find_holes([seg(0, 100)], 200, [True] * 20), [(100.0, 200)])

    def test_loudness_windows(self):
        samples = np.concatenate([np.zeros(worker.WINDOW, np.float32), np.full(worker.WINDOW, 0.1, np.float32)])
        self.assertEqual(worker.loud_windows(samples, np), [False, True])


class PlaceSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.subject = self.tmp / "과목"
        self.subject.mkdir()

    def make(self, path, content=b"x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_outside_file_moves_to_mp4(self):
        placed = media.place_source(self.make(self.tmp / "10-1.mp4"), self.subject)
        self.assertEqual(placed, self.subject / "mp4" / "10-1.mp4")
        self.assertFalse((self.tmp / "10-1.mp4").exists())

    def test_subject_root_audio_moves_to_mp3(self):
        placed = media.place_source(self.make(self.subject / "9주차.mp3"), self.subject)
        self.assertEqual(placed, self.subject / "mp3" / "9주차.mp3")

    def test_file_in_subfolder_stays(self):
        file = self.make(self.subject / "수업 영상" / "1주차" / "1-1.mp4")
        self.assertEqual(media.place_source(file, self.subject), file)

    def test_already_moved_file_is_recovered(self):
        target = self.make(self.subject / "mp4" / "a.mp4")
        self.assertEqual(media.place_source(self.tmp / "a.mp4", self.subject), target)

    def test_same_size_but_different_content_is_refused(self):
        self.make(self.subject / "mp4" / "a.mp4", b"old")
        with self.assertRaises(RuntimeError):
            media.place_source(self.make(self.tmp / "a.mp4", b"new"), self.subject)

    def test_never_overwrites_a_different_file(self):
        self.make(self.subject / "mp4" / "a.mp4", b"old!")
        with self.assertRaises(RuntimeError):
            media.place_source(self.make(self.tmp / "a.mp4", b"new"), self.subject)
        self.assertEqual((self.subject / "mp4" / "a.mp4").read_bytes(), b"old!")


class ProcessOutputTests(unittest.TestCase):
    CHILD = "import sys; print(sys.stdin.read().upper(), flush=True); print('warn', file=sys.stderr, flush=True)"

    def test_lines_arrive_and_stdin_is_fed(self):
        lines = []
        out = proc.run([sys.executable, "-c", self.CHILD], input="가나abc", on_line=lines.append)
        self.assertEqual(out, "가나ABC\n")
        self.assertCountEqual(lines, ["가나ABC\n", "warn\n"])

    def test_failure_keeps_the_output_tail(self):
        with self.assertRaisesRegex(RuntimeError, "boom"):
            proc.run([sys.executable, "-c", "import sys; print('boom', file=sys.stderr); sys.exit(3)"])

    def test_timeout_kills_the_child(self):
        with self.assertRaisesRegex(RuntimeError, "시간 초과"):
            proc.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)


class PauseTests(unittest.TestCase):
    TICKER = "import time\nwhile True:\n    print('t', flush=True)\n    time.sleep(0.05)"

    def setUp(self):
        self.addCleanup(proc.resume)

    def start_ticker(self, lines, errors):
        def work():
            try:
                proc.run([sys.executable, "-c", self.TICKER], on_line=lines.append, pausable=True, timeout=2.5)
            except RuntimeError as e:
                errors.append(str(e))
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        deadline = time.time() + 15
        while not lines and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(lines, "the child never started")
        return thread

    def test_paused_child_stops_and_its_time_is_not_counted(self):
        lines, errors = [], []
        thread = self.start_ticker(lines, errors)
        proc.pause()
        time.sleep(0.4)  # lines already in the pipe drain first
        count = len(lines)
        time.sleep(3)  # longer than the 2.5 s timeout
        self.assertEqual(len(lines), count)
        self.assertEqual(errors, [])
        proc.resume()
        time.sleep(1)
        self.assertGreater(len(lines), count)
        thread.join(10)
        self.assertIn("시간 초과", errors[0])

    def test_pausable_command_waits_for_resume_before_starting(self):
        proc.pause()
        out = []
        thread = threading.Thread(target=lambda: out.append(proc.run([sys.executable, "-c", "print('hi')"], pausable=True)), daemon=True)
        thread.start()
        time.sleep(0.7)
        self.assertEqual(out, [])
        proc.resume()
        thread.join(15)
        self.assertEqual(out, ["hi\n"])

    def test_frozen_step_never_warns_and_its_clock_skips_the_pause(self):
        now = time.monotonic()
        live = progress.Live("transcribe", started=now - 10, touched=now - 400, percent=30)
        live.freeze()
        self.assertFalse(live.stalled(now + 1000))
        self.assertEqual(progress.message("전사 중", live, now), "전사 중 · 일시정지")
        live.frozen_at -= 100
        before = live.started
        live.thaw()
        self.assertAlmostEqual(live.started - before, 100, delta=1)
        self.assertIsNone(live.frozen_at)


class ProgressTests(unittest.TestCase):
    STEPS = {"convert": "done", "transcribe": "running", "summary": "pending", "notion": "pending"}

    def live(self, step, percent=None, age=0, silent=0):
        now = time.monotonic()
        return progress.Live(step, started=now - age, touched=now - silent, percent=percent), now

    def test_overall_counts_done_steps_and_the_running_share(self):
        live, now = self.live("transcribe", 50)
        self.assertEqual(progress.overall_percent(self.STEPS, live, now), 15)

    def test_ffmpeg_lines_become_percent_and_other_lines_only_show_activity(self):
        seen = []
        on_line = media.ffmpeg_progress(100, seen.append)
        for line in ("out_time_us=25000000\n", "out_time_us=N/A\n", "progress=continue\n"):
            on_line(line)
        self.assertEqual(seen, [25, None, None])

    def test_summary_estimate_never_claims_to_be_finished(self):
        live, now = self.live("summary", age=10_000)
        self.assertEqual(live.step_percent(now), progress.ESTIMATE_CAP)
        self.assertEqual(progress.step_text("진행 중", live, now), "약 95%")

    def test_exact_percent_is_not_labelled_as_an_estimate(self):
        live, now = self.live("convert", 42.7)
        self.assertEqual(progress.step_text("진행 중", live, now), "42%")

    def test_step_without_a_percent_keeps_its_mark(self):
        live, now = self.live("notion")
        self.assertEqual(progress.step_text("진행 중", live, now), "진행 중")

    def test_normal_codex_silence_is_not_called_a_stall(self):
        live, now = self.live("summary", age=240, silent=206)
        self.assertFalse(live.stalled(now))
        self.assertEqual(progress.message("요약 중", live, now), "요약 중 · 4분 0초 경과 · 마지막 신호 3분 26초 전")

    def test_long_silence_warns(self):
        live, now = self.live("transcribe", silent=301)
        self.assertTrue(live.stalled(now))
        self.assertIn("멈췄을 수 있어요", progress.message("전사 중", live, now))

    def test_bar_shape(self):
        self.assertEqual(progress.bar(42), "████░░░░░░ 42%")
        self.assertEqual(progress.bar(100), "██████████ 100%")


class WorkerProgressTests(unittest.TestCase):
    def test_window_count_becomes_a_capped_percent(self):
        counter = worker.window_counter(54, "running")
        with mock.patch("builtins.print") as printed:
            results = [counter("a"), counter("b"), counter("c")]
        self.assertEqual(results, ["running"] * 3)
        self.assertEqual([c.args[0] for c in printed.call_args_list], ["PROGRESS 50", "PROGRESS 99", "PROGRESS 99"])


class SummaryModelTests(unittest.TestCase):
    SUBJECT = SimpleNamespace(name="과목", context="맥락", fixes="")
    SETTINGS = {"codex_model": "gpt-6.1-sol", "codex_effort": "low"}

    def test_default_prompt_has_no_detail_line_or_leftover_placeholder(self):
        prompt = summarize.build_prompt(self.SUBJECT, "10-1")
        self.assertNotIn(summarize.DETAIL, prompt)
        self.assertNotIn("[[", prompt)
        self.assertIn("지어내지 않는다.\nsummary.md 저장 외에", prompt)

    def test_detailed_prompt_puts_the_line_before_the_closing_instruction(self):
        prompt = summarize.build_prompt(self.SUBJECT, "10-1", detailed=True)
        self.assertIn(summarize.DETAIL + "summary.md 저장 외에", prompt)

    def run_summary(self, **kwargs):
        seen = {}

        def engine(prompt, folder, settings, on_line):
            seen.update(prompt=prompt, settings=settings)
            (Path(folder) / "summary.md").write_text("# 제목\n## 개요\n## 핵심 개념\n## 상세 노트\n" + "가" * 400, encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                summarize, "engines", side_effect=lambda gemini=False: [("mock", engine)]
        ) as engines:
            summarize.summarize(self.SUBJECT, "10-1", folder, self.SETTINGS, lambda line: None, **kwargs)
        seen["engines_calls"] = engines.call_args_list
        return seen

    def test_each_choice_sets_its_model_and_detail_line_and_leaves_settings_alone(self):
        cases = [
            ({"codex_model": "gpt-6.1-sol", "codex_effort": "medium"}, False),
            ({"gemini_model": "gemini-4-neon-high", "codex_model": "gpt-6.1-sol", "codex_effort": "medium"}, False),
            ({"codex_model": "gpt-6.2-sol", "codex_effort": "medium"}, False),
            ({"codex_model": "gpt-6.1-terra", "codex_effort": "medium"}, True),
        ]
        for choice, (settings, detailed) in enumerate(cases):
            with self.subTest(choice=choice):
                seen = self.run_summary(choice=choice)
                self.assertEqual(seen["settings"], settings)
                self.assertEqual(summarize.DETAIL in seen["prompt"], detailed)
        self.assertEqual(self.SETTINGS, {"codex_model": "gpt-6.1-sol", "codex_effort": "low"})

    def test_default_is_the_first_choice(self):
        self.assertEqual(self.run_summary()["settings"]["codex_model"], "gpt-6.1-sol")

    def test_model_names_read_in_full(self):
        self.assertEqual([summarize.model_name(c) for c in summarize.CHOICES], ["6.1 Sol medium", "Gemini Neon high", "6.2 Sol medium", "6.1 Terra medium"])

    def test_neon_choice_uses_gemini_with_codex_fallback_settings(self):
        seen = self.run_summary(choice=1)
        self.assertEqual(seen["engines_calls"], [mock.call(gemini=True)])
        self.assertEqual(seen["settings"]["gemini_model"], "gemini-4-neon-high")
        self.assertEqual(seen["settings"]["codex_model"], "gpt-6.1-sol")
        self.assertEqual(seen["settings"]["codex_effort"], "medium")

    def test_codex_choices_disable_gemini_and_omit_its_model(self):
        for choice in (0, 2, 3):
            with self.subTest(choice=choice):
                seen = self.run_summary(choice=choice)
                self.assertEqual(seen["engines_calls"], [mock.call(gemini=False)])
                self.assertNotIn("gemini_model", seen["settings"])

    def test_gemini_engines_start_with_gemini_codex_claude_without_api_key(self):
        with mock.patch.object(summarize, "load_env", return_value={}):
            self.assertEqual([name for name, _ in summarize.engines(gemini=True)],
                             ["Gemini", "Codex", "Claude"])

    def test_gemini_last_success_result_and_stream_json_command(self):
        import json

        prompt = "Lecture summary\nSecond line: \"quoted\" \uac15\uc758"
        on_line = mock.Mock()
        output = ('{"event":"result","result":{"status":"ERROR","error":"old"}}\n'
                  '{"event":"result","result":{"status":"SUCCESS"}}\n'
                  '{"event":"message"}\nnot json\n')
        with mock.patch.object(summarize, "agy_exe", return_value="agy"), \
                mock.patch.object(summarize, "run", return_value=output) as run:
            summarize._gemini(prompt, Path("lecture"), {"gemini_model": "gemini-4-neon-high"}, on_line)
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--model") + 1], "gemini-4-neon-high")
        self.assertEqual(command[command.index("--mode") + 1], "accept-edits")
        self.assertIn("-p=", command)
        self.assertEqual(command[command.index("--input-format") + 1], "stream-json")
        self.assertEqual(command[command.index("--output-format") + 1], "stream-json")
        payload = run.call_args.kwargs["input"]
        self.assertTrue(payload.endswith("\n"))
        self.assertEqual(len(payload.splitlines()), 1)
        self.assertEqual(json.loads(payload), {"event": "user", "message": {"content": prompt}})
        self.assertEqual(run.call_args.kwargs["cwd"], str(Path("lecture")))
        self.assertEqual(run.call_args.kwargs["timeout"], summarize.TIMEOUT)
        self.assertIs(run.call_args.kwargs["on_line"], on_line)

    def test_gemini_last_error_result_raises_with_quota(self):
        output = ('{"event":"result","result":{"status":"SUCCESS"}}\n'
                  '{"event":"result","result":{"status":"ERROR","error":"quota"}}\n'
                  'not json\n')
        with mock.patch.object(summarize, "agy_exe", return_value="agy"), \
                mock.patch.object(summarize, "run", return_value=output):
            with self.assertRaisesRegex(RuntimeError, "quota"):
                summarize._gemini("prompt", Path("lecture"), {"gemini_model": "gemini-4-neon-high"}, mock.Mock())

    def test_gemini_without_a_result_event_fails(self):
        with mock.patch.object(summarize, "agy_exe", return_value="agy"), \
                mock.patch.object(summarize, "run", return_value='{"event":"message"}\nnot json\n'):
            with self.assertRaisesRegex(RuntimeError, "결과 없이"):
                summarize._gemini("prompt", Path("lecture"), {"gemini_model": "gemini-4-neon-high"}, mock.Mock())



class ConfigTests(unittest.TestCase):
    def test_page_id_from_url(self):
        url = "https://app.notion.com/p/1234567890abcdef1234567890abcdef?pvs=204"
        self.assertEqual(config.parse_page_id(url), "1234567890abcdef1234567890abcdef")

    def test_page_id_from_dashed_id(self):
        self.assertEqual(config.parse_page_id("12345678-90ab-cdef-1234-567890abcdef"), "1234567890abcdef1234567890abcdef")

    def test_page_id_garbage(self):
        self.assertEqual(config.parse_page_id("없음"), "")

    def test_summary_model_is_never_remembered(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(config, "SETTINGS_FILE", Path(folder) / "s.json"):
            config.SETTINGS_FILE.write_text('{"codex_model": "gpt-6.1-sol", "codex_effort": "low", "device": "CPU"}', encoding="utf-8")
            settings = config.load_settings()
            self.assertEqual((settings["codex_model"], settings["codex_effort"], settings["device"]), ("gpt-6.1-sol", "medium", "CPU"))
            config.save_settings(settings)
            self.assertNotIn("codex", config.SETTINGS_FILE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
