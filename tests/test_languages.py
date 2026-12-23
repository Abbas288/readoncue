import asyncio
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from test_support import gui

hook = gui["reader_hook"]
AudioRequest = gui["AudioRequest"]


class Markdown(unittest.TestCase):
    def test_numeric_stars_survive_markdown_and_voice_changes(self):
        stored = hook.prepare_response("12\u00a0*\u00a03\u202f*\u202f4*5 and 6 *items*.", "sv")
        self.assertEqual(stored, "12 × 3 × 4 × 5 and 6 items.")
        self.assertEqual(hook.spoken_words(stored, "en"), "12 times 3 times 4 times 5 and 6 items.")
        self.assertEqual(hook.prepare_response("1 *2* and 3*4", "en"), "1 2 and 3 × 4.")

    def assert_fast_cleanup(self, text, expected):
        # Count only this thread's CPU time. Linear cleanup takes a few ms or less.
        started = time.thread_time()
        cleaned = hook.prepare_response(text, "en")
        elapsed = time.thread_time() - started
        self.assertEqual(cleaned, expected)
        self.assertLess(elapsed, 0.2, f"Slow cleanup for {len(text)} characters")

    def test_long_dashes_are_checked_once_even_after_a_table_row(self):
        line = "-" * 1024 + "x"
        self.assert_fast_cleanup("| Keep | this |\n" + line, "Keep: this.\n" + line + ".")

    def test_incomplete_tag_preserves_text_without_retrying_whitespace(self):
        self.assert_fast_cleanup("<div" + " " * 768 + "x", "<div x.")

    def test_unclosed_comments_keep_the_remaining_text_without_rescanning(self):
        incomplete = "<!--x" * 6144
        self.assert_fast_cleanup(incomplete, incomplete + ".")
        self.assertEqual(hook.prepare_response("A<!--hide-->B <!--open <b>visible</b>", "en"),
                         "A B <!--open visible.")

    def test_html_comments_can_span_lines_and_separate_words(self):
        text = "A<!--\n<b>hidden</b>\n-->B<!--next-->C"
        self.assertEqual(hook.prepare_response(text, "en"), "A B C.")

    def test_incomplete_link_labels_and_destinations_are_scanned_once(self):
        for text in ("[" * 16384 + "x", "[a](x" * 12288):
            with self.subTest(prefix=text[:12]):
                self.assert_fast_cleanup(text, text + ".")

    def test_links_keep_labels_and_leave_incomplete_markup_intact(self):
        for text, expected in (
            ("Use ![alternative](picture.png) or [a link](example)", "Use alternative or a link."),
            ("[first] and [second](url)", "[first] and second."),
            ("[A](one)[B](two) [C](unfinished", "AB [C](unfinished."),
            ("[empty]() or [](empty)", "[empty]() or [](empty)."),
            ("[name](a file) after", "name after."),
        ):
            with self.subTest(text=text):
                self.assertEqual(hook.prepare_response(text, "en"), expected)

    def test_html_cleanup_keeps_content_and_comparisons(self):
        for text, expected in (
            ("Read <b>this</b><br/>now", "Read this now."),
            ('See <ns:tag\n   data-a="1" />here', "See here."),
            ('Before <span   class="x"\n  >after', "Before after."),
            ("3 < 4 > 2", "3 < 4 > 2."),
        ):
            with self.subTest(text=text):
                self.assertEqual(hook.prepare_response(text, "en"), expected)

    def test_only_table_delimiters_suppress_headers(self):
        for delimiter in ("| --- | :---: |", ":---\t| ---:", "---"):
            with self.subTest(delimiter=delimiter):
                text = f"| Name | Value |\n{delimiter}\n| A | B |"
                self.assertEqual(hook.prepare_response(text, "en"), "A: B.")
        for line in ("-- | --", "- - - | :", "---x", "a---", "12---34"):
            with self.subTest(line=line):
                self.assertEqual(hook.prepare_response("| Keep |\n" + line, "en").splitlines()[0], "Keep.")

    def test_hook_saves_the_response_after_a_leading_separator(self):
        for separator, greeting in (("--- | ---", "Hej"), (":---:", "Hello")):
            with self.subTest(separator=separator), tempfile.TemporaryDirectory() as folder:
                payload = {"cwd": "Example", "last_assistant_message": f"{separator}\n{greeting}"}
                data = io.BytesIO(json.dumps(payload).encode())
                with patch.object(hook.sys, "stdin", buffer=data), patch.object(
                        hook.sys, "argv", ["reader_hook.py"]), patch.object(
                        hook, "TEXT_DIR", Path(folder)), patch.object(hook.terminal, "current_tab", return_value=None):
                    hook.main()
                saved = (Path(folder) / "Example.txt").read_text(encoding="utf-8")
                self.assertEqual(saved, greeting + ".\n")

    def test_skipped_rows_break_paragraphs_but_wrapped_lines_still_join(self):
        for language, words in (("sv", "Ett två"), ("en", "One two")):
            for separator in ("--- | ---", ":---:", "| --- |", "***", "==="):
                with self.subTest(language=language, separator=separator):
                    lines = words.replace(" ", "\n")
                    text = f"{lines}\n{separator}\n{lines}"
                    self.assertEqual(hook.prepare_response(text, language), f"{words}.\n{words}.")

    def test_lists_and_headings_stay_separate_from_wrapped_prose(self):
        text = "First\n1) One\n2. Two\n- Three\n# Four\n> Five\nLast\nline"
        self.assertEqual(hook.prepare_response(text, "en"),
                         "First.\n1) One.\n2. Two.\nThree.\nFour.\nFive.\nLast line.")


class Languages(unittest.TestCase):
    def test_spacing_before_punctuation_is_consistent_for_saved_and_raw_text(self):
        sample = "Hello\u00a0! A\t : B\u202f, C \u00a0; D\t ?\n\nNästa   rad\t ."
        for clean in (hook.prepare_response, hook.spoken_words):
            with self.subTest(stage=clean.__name__):
                self.assertEqual(clean(sample, "sv"), "Hello! A: B, C; D?\n\nNästa rad.")

    def test_numeric_comparisons_stay_on_their_own_line(self):
        sample = "10\n< 2 <=\n30\n40\u00a0>=3>2*1<7<=8"
        self.assertEqual(hook.spoken_words(sample, "en"),
                         "10\n< 2 <=\n30\n40 at least 3 greater than 2 times 1 less than 7 at most 8")
        self.assertEqual(hook.spoken_words("x < 3 <= 5 > y", "sv"), "x < 3 högst 5 > y")

    def test_raw_multiplication_accepts_asymmetric_spacing_between_digits_only(self):
        sample = "12\u00a0*3*\u202f4\t * 5*6 *x 7*\n8"
        self.assertEqual(hook.spoken_words(sample, "sv"), "12 gånger 3 gånger 4 gånger 5 gånger 6 *x 7*\n8")
        self.assertEqual(hook.spoken_words("2 *\u00a03", "en"), "2 times 3")

    def test_abbreviations_preserve_real_sentence_boundaries(self):
        examples = [
            ("sv", "Äpplen, päron osv. Nästa ämne.", "Äpplen, päron och så vidare. Nästa ämne."),
            ("sv", "Böcker m.m. Öppna sidan.", "Böcker med mera. Öppna sidan."),
            ("en", "Books, etc. Next chapter.", "Books, and so on. Next chapter."),
            ("sv", "Läs t.ex.\nSverige.", "Läs till exempel\nSverige."),
            ("en", "Read e.g.\nSweden.", "Read for example\nSweden."),
            ("en", "Use paper etc. when needed.", "Use paper and so on when needed."),
        ]
        for language, text, expected in examples:
            with self.subTest(text=text):
                self.assertEqual(hook.spoken_words(text, language), expected)

    def test_closing_quotes_do_not_add_a_second_sentence_break(self):
        samples = [
            ("sv", "Hon sa ”Hej!”"),
            ("sv", "Vänta…"),
            ("en", 'He said “Yes.”'),
            ("en", 'This is it (really?)'),
        ]
        for language, phrase in samples:
            with self.subTest(phrase=phrase):
                self.assertEqual(hook.prepare_response(phrase, language), phrase)
        self.assertEqual(hook.speech_text("Vänta…", "sv"), "Vänta...")
        self.assertEqual(hook.prepare_response('The word “hello”', "en"), 'The word “hello”.')

    def test_auto_uses_prose_instead_of_code(self):
        examples = [
            ("Hello world!", "en"),
            ("I love reading.", "en"),
            ("I am ready.", "en"),
            ("E.g. 3 × 5.", "en"),
            ("Machine learning and artificial intelligence", "en"),
            ("I dag har vi en ny app.", "sv"),
            ("Hej! Här är ett kort test av den nya appen.", "sv"),
            ("Good morning, how are you today?", "en"),
            ("Read this article about the Swedish city of Malmö.", "en"),
            ("The answer is here.\n```\n" + "det är bra " * 80 + "\n```", "en"),
            ("Hej världen!", "sv"),
            ("Jag har fixat en bugg i Windows Terminal.", "sv"),
            ("Det fungerar.\n```\n" + "this is the solution " * 80 + "\n```", "sv"),
            ("42", "sv"),
        ]
        for text, expected in examples:
            with self.subTest(sample=text[:24]):
                self.assertEqual(hook.detect_language(text), expected)

    def test_english_speech_rules(self):
        self.assertEqual(hook.speech_text("Read pp. 2–5, e.g. 3 × 4 ≥ 5."),
                         "Read pages 2 to 5, for example 3 times 4 at least 5.")
        self.assertEqual(hook.speech_text("The example is below.\n```python\nprint(7)\n```"),
                         "The example is below.\n\nThe code example is in the text.")
        self.assertEqual(hook.speech_text("3 * 5", "en"), "3 times 5.")
        self.assertEqual(hook.speech_text("3 * 5"), "3 gånger 5.")
        self.assertEqual(hook.speech_text("E.g. 3 × 5."), "for example 3 times 5.")
        self.assertEqual(hook.speech_text("Read the articles, books, etc."), "Read the articles, books, and so on.")

    def test_voice_override_applies_after_hook_cleaning(self):
        stored = hook.prepare_response("**3 * 4**", "sv")
        self.assertEqual(hook.spoken_words(stored, "en"), "3 times 4.")
        self.assertEqual(hook.spoken_words(stored, "sv"), "3 gånger 4.")

    def test_cache_separates_voices_but_reuses_matching_auto_audio(self):
        cache = gui["AudioCache"](Path("test"))
        auto = AudioRequest("A", 1, "Hello world!")
        english = AudioRequest("A", 1, auto.text, "en")
        swedish = AudioRequest("A", 1, auto.text, "sv")
        self.assertEqual(auto.audio_key, english.audio_key)
        self.assertNotEqual(auto.audio_key, swedish.audio_key)
        self.assertNotEqual(cache._file(auto.audio_key), cache._file(swedish.audio_key))

    def test_switch_voice_preserves_pause_and_position(self):
        player = gui["Player"]()
        with patch.object(player, "_start_engine"):
            player.start_playback("Hello world!", "A", 1)
            player.toggle_pause()
            player.seek_to(1100)
            player.change_language("A", "sv")
            self.assertEqual(player.state, "paused")
            self.assertEqual(player.playback_time()[0], 1100)
            self.assertEqual(player._request.audio_key[-1], "sv")


class EnglishVoice(unittest.IsolatedAsyncioTestCase):
    async def test_local_english_voice_and_fallback(self):
        with patch.object(hook.PiperSession, "write_clip", new_callable=AsyncMock,
                          side_effect=RuntimeError()), patch.object(hook, "edge_speech", new_callable=AsyncMock) as edge:
            async with hook.voice_session("en") as session:
                self.assertEqual(session.model, "en_US-lessac-medium.onnx")
                await hook.synthesize("Hello world", Path("test.mp3"))
            self.assertEqual(edge.await_args.args[2], "en-US-JennyNeural")

    async def test_private_english_selection_uses_local_speech_only(self):
        request = AudioRequest("web-local:test", 1, "The result is 6 × 3.")
        player = gui["Player"](web=True)
        player._request = request
        with tempfile.TemporaryDirectory() as folder, patch.object(hook, "log"), patch.object(
                hook.PiperSession, "write_clip", new_callable=AsyncMock, side_effect=RuntimeError()) as local, patch.object(
                hook, "edge_speech", new_callable=AsyncMock) as edge:
            with self.assertRaises(RuntimeError):
                await player._build_audio(request.audio_key, Path(folder),
                    gui["SynthesisSlots"](player._selected_audio_key), {}, asyncio.Event())
            self.assertEqual(local.await_args.args[0], "The result is 6 times 3.")
            edge.assert_not_awaited()
