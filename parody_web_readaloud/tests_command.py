"""The generation command: what it refuses to do matters most."""
import json
import tempfile
from io import StringIO
from pathlib import Path

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from parody_web_readaloud.models import ReadAlongTrack


class GenerateReadalongTests(TestCase):
    def setUp(self):
        from parody_web.tests_printing import (import_artifact,
                                               make_pdf_with_content)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_pdf_with_content(self.root / "print-book.pdf", 20)
        self.book = import_artifact()
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)

    def _settings(self):
        return override_settings(
            PARODY_WEB_PRINT_ROOT=str(self.root),
            PARODY_WEB_READALOUD_CACHE=self.cache.name)

    def _run(self, *args, **kwargs):
        out, err = StringIO(), StringIO()
        with self._settings():
            call_command("generate_readalong", *args, stdout=out, stderr=err,
                         **kwargs)
        return out.getvalue(), err.getvalue()

    def test_an_unknown_book_is_an_error(self):
        with self.assertRaises(CommandError):
            self._run("nosuchbook")

    def test_an_unknown_section_is_an_error(self):
        with self.assertRaises(CommandError):
            self._run(self.book.slug, section="nosuchsection")

    def test_a_section_without_key_mode_html_is_skipped_not_guessed(self):
        """Blank-mode HTML has no answers; a track built from it would reveal
        nothing, and only in front of a student."""
        out, err = self._run(self.book.slug, skip_math=True)
        self.assertIn("no key-mode html", err)
        self.assertEqual(ReadAlongTrack.objects.count(), 0)

    def test_nothing_is_synthesised_without_key_html(self):
        self._run(self.book.slug, skip_math=True)
        self.assertEqual(list(Path(self.cache.name).iterdir()), [])


class KeyArtifactTests(TestCase):
    """The key artifact is read as-is; see key_html_index for why it is not
    numbered, and what has to be understood before it can be."""

    def test_sections_are_indexed_by_both_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            from parody_web_readaloud.management.commands import generate_readalong
            art = {"chapters": [{"slug": "ch", "sections": [
                {"slug": "s1", "hash": "ab", "html": "<p>hello world</p>"}]}]}
            path = Path(tmp) / "key.json"
            path.write_text(json.dumps(art))
            index = generate_readalong.key_html_index(path)
        self.assertEqual(index["ab"], "<p>hello world</p>")
        self.assertEqual(index["ch/s1"], "<p>hello world</p>")


class FakePolly:
    """Polly, minus AWS and minus the bill. Counts what it was asked to say."""

    def __init__(self, **_):
        self.calls = []

    def __call__(self, text):
        self.calls.append(text)
        marks, offset, clock = [], 0, 0
        for word in text.split():
            marks.append({"type": "word", "start": offset, "time": clock,
                          "value": word})
            offset += len(word) + 1
            clock += 100
        return b"ID3-fake-audio", marks


class RepaginationTests(TestCase):
    """Editing chapter 1 must not re-buy chapter 12.

    Reflow cascades, so a one-word edit early in a book changes the slice key
    of nearly every section after it. The audio is keyed on the text instead,
    and this is the test that says so.
    """

    def setUp(self):
        from parody_web.tests_printing import (ARTIFACT, import_artifact,
                                               make_pdf_with_content)
        self.ARTIFACT = ARTIFACT
        self.import_artifact = import_artifact
        self.make_pdf = make_pdf_with_content
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)

        self.key_artifact = self.root / "key.json"
        self.key_artifact.write_text(json.dumps({"chapters": [{
            "slug": "one", "sections": [
                {"slug": "alpha", "hash": "al",
                 "html": '<p>at a fixed <span class="cloze-key">sampling '
                         'rate</span>, which sets the pace.</p>'}]}]}))

        self.polly = FakePolly()
        self._repaginate(seed=0, sha="c")

    def _repaginate(self, seed, sha):
        """Rebuild the book PDF so every page's content stream differs.

        Stands in for a reflow: the same section, the same words, drawn
        somewhere else — which is exactly what `slice_key_for` is right to
        notice and what the audio must not be charged for.
        """
        self.make_pdf(self.root / "print-book.pdf", 20, seed=seed)
        data = json.loads(json.dumps(self.ARTIFACT))
        data["print"]["sha256"] = sha * 64
        self.book = self.import_artifact(data)

    def _run(self, **kwargs):
        from unittest import mock

        from parody_web_readaloud.management.commands import generate_readalong

        out, err = StringIO(), StringIO()
        with override_settings(PARODY_WEB_PRINT_ROOT=str(self.root),
                               PARODY_WEB_READALOUD_CACHE=self.cache.name), \
                mock.patch.object(generate_readalong, "PollySynth",
                                  lambda **kw: self.polly):
            call_command("generate_readalong", self.book.slug,
                         key_artifact=str(self.key_artifact), skip_math=True,
                         stdout=out, stderr=err, **kwargs)
        return out.getvalue(), err.getvalue()

    def _track(self):
        return ReadAlongTrack.objects.filter(section_key="al").first()

    def test_the_first_run_synthesises_and_records_both_keys(self):
        out, _ = self._run()
        self.assertIn("made al", out)
        row = self._track()
        self.assertTrue(row.slice_key)
        self.assertTrue(row.text_key)
        self.assertGreater(row.token_count, 0)
        self.assertEqual(len(self.polly.calls), 1)

    def test_the_audio_file_is_named_from_the_text_not_the_pages(self):
        """So the same recording is one file however the book is paginated."""
        self._run()
        row = self._track()
        self.assertTrue(row.audio_name.startswith(row.text_key))
        self.assertNotIn(row.slice_key, row.audio_name)

    def test_an_unchanged_book_is_left_alone(self):
        self._run()
        out, _ = self._run()
        self.assertIn("have al", out)
        self.assertEqual(len(self.polly.calls), 1)

    def test_a_reflow_re_aligns_and_does_not_pay_for_the_audio_again(self):
        self._run()
        before = self._track()

        self._repaginate(seed=5, sha="d")
        out, _ = self._run()

        self.assertIn("moved al", out)
        self.assertIn("0 made, 1 moved", out)
        self.assertEqual(len(self.polly.calls), 1, "Polly was asked twice")

        after = ReadAlongTrack.objects.filter(
            section_key="al").exclude(pk=before.pk).first()
        self.assertIsNotNone(after)
        self.assertNotEqual(after.slice_key, before.slice_key)
        self.assertEqual(after.text_key, before.text_key)
        self.assertEqual(after.audio_name, before.audio_name)
        self.assertEqual(after.duration_ms, before.duration_ms)
        self.assertEqual([(w["word"], w["start_ms"], w["end_ms"], w["token"])
                          for w in after.words],
                         [(w["word"], w["start_ms"], w["end_ms"], w["token"])
                          for w in before.words])

    def test_the_reused_audio_file_is_the_original_one_untouched(self):
        """Not merely a file of the right name: the same bytes, never rewritten.

        Stamped with a sentinel between the runs, so a second synthesis — or a
        needless re-write of identical audio — would be visible here.
        """
        self._run()
        first = Path(self.cache.name) / self._track().audio_name
        first.write_bytes(b"ID3-the-original-recording")

        self._repaginate(seed=5, sha="d")
        self._run()

        row = ReadAlongTrack.objects.filter(section_key="al").first()
        served = Path(self.cache.name) / row.audio_name
        self.assertEqual(served, first)
        self.assertEqual(served.read_bytes(), b"ID3-the-original-recording")

    def test_changing_the_words_does_pay_for_new_audio(self):
        self._run()
        self.key_artifact.write_text(json.dumps({"chapters": [{
            "slug": "one", "sections": [
                {"slug": "alpha", "hash": "al",
                 "html": "<p>at a wholly different fixed pace.</p>"}]}]}))
        self._repaginate(seed=5, sha="d")
        out, _ = self._run()
        self.assertIn("made al", out)
        self.assertEqual(len(self.polly.calls), 2)

    def test_force_re_buys_even_unchanged_words(self):
        """Which is why it must not be the habit for a content edit."""
        self._run()
        self._run(force=True)
        self.assertEqual(len(self.polly.calls), 2)

    def test_realign_re_boxes_the_same_pages_without_paying(self):
        """An aligner fix reaches readers only if the boxes can be redone.

        Nothing about the pagination has changed, so the cheap exit skips the
        section and --force is the only other way past it — and --force re-buys
        every recording in the book to correct geometry that costs nothing.
        """
        self._run()
        before = self._track()

        out, _ = self._run(realign=True)

        self.assertIn("moved al", out)
        self.assertEqual(len(self.polly.calls), 1, "Polly was asked twice")
        after = self._track()
        self.assertEqual(after.slice_key, before.slice_key)
        self.assertEqual(after.audio_name, before.audio_name)
        self.assertEqual(after.duration_ms, before.duration_ms)
        self.assertEqual([(w["word"], w["start_ms"], w["token"])
                          for w in after.words],
                         [(w["word"], w["start_ms"], w["token"])
                          for w in before.words])

    def test_realign_never_falls_through_to_synthesis(self):
        """The flag's whole promise is that it cannot spend money. A section
        with nothing to re-align onto must stop, not quietly be bought."""
        out, err = self._run(realign=True)
        self.assertIn("skip al", err)
        self.assertEqual(self.polly.calls, [])
        self.assertIsNone(self._track())

    def test_dry_run_says_which_sections_would_cost_money(self):
        self._run()
        self._repaginate(seed=5, sha="d")
        out, _ = self._run(dry_run=True)
        self.assertIn("would move al", out)
        self.assertEqual(len(self.polly.calls), 1)
        self.assertEqual(ReadAlongTrack.objects.count(), 1)

    def test_a_track_from_before_the_split_is_given_a_text_key(self):
        """So the FIRST reflow after upgrading is already free, rather than
        one last full-price run to teach every row its own key."""
        self._run()
        ReadAlongTrack.objects.update(text_key="", token_count=0)
        out, _ = self._run()
        self.assertIn("text key recorded", out)
        row = self._track()
        self.assertTrue(row.text_key)
        self.assertGreater(row.token_count, 0)
        self.assertEqual(len(self.polly.calls), 1)

    def test_a_token_stream_that_moved_under_the_same_words_is_not_trusted(self):
        """A figure cloze says nothing at all, so the spoken text can be
        identical while every token index after it has shifted. Timings are
        indexed BY token, so that must fall back to synthesis, not be used."""
        self._run()
        ReadAlongTrack.objects.update(token_count=9999)
        self._repaginate(seed=5, sha="d")
        out, err = self._run()
        self.assertIn("synthesising rather than reusing its timings", err)
        self.assertIn("made al", out)
        self.assertEqual(len(self.polly.calls), 2)

    def test_a_preview_track_is_never_handed_out_as_the_real_thing(self):
        """--no-audio makes timings and no sound, and hashes to the same text
        key. Reusing one for a paid run would leave a class listening to
        silence, which is exactly the failure that only shows up in a room."""
        self._run(no_audio=True)
        self.assertEqual(self._track().audio_name, "")

        self._repaginate(seed=5, sha="d")
        out, _ = self._run()

        self.assertIn("made al", out)
        self.assertEqual(len(self.polly.calls), 1)
        row = ReadAlongTrack.objects.filter(section_key="al").exclude(
            audio_name="").first()
        self.assertIsNotNone(row)
        self.assertTrue((Path(self.cache.name) / row.audio_name).exists())


    def test_respeak_buys_only_what_the_new_narration_changed(self):
        """A change in HOW maths is spoken moves nothing on the page, so the
        cheap exit tests a text key that no longer describes the script."""
        self._run()
        self.assertEqual(len(self.polly.calls), 1)

        # The same section, now spoken differently.
        self.key_artifact.write_text(json.dumps({"chapters": [{
            "slug": "one", "sections": [
                {"slug": "alpha", "hash": "al",
                 "html": '<p>at a fixed <span class="cloze-key">sampling '
                         'rate</span>, which sets the pace differently.</p>'}]}]}))
        out, _ = self._run(respeak=True)
        self.assertIn("made al", out)
        self.assertEqual(len(self.polly.calls), 2)

    def test_respeak_does_not_buy_what_it_did_not_change(self):
        """Sections whose narration is untouched are re-boxed, not re-bought."""
        self._run()
        out, _ = self._run(respeak=True)
        self.assertIn("moved al", out)
        self.assertEqual(len(self.polly.calls), 1, "Polly was asked twice")

    def test_a_plain_run_would_not_notice_at_all(self):
        """The trap this flag exists for: without it the exit says `have`."""
        self._run()
        self.key_artifact.write_text(json.dumps({"chapters": [{
            "slug": "one", "sections": [
                {"slug": "alpha", "hash": "al",
                 "html": "<p>utterly different words entirely.</p>"}]}]}))
        out, _ = self._run()
        self.assertIn("have al", out)
        self.assertEqual(len(self.polly.calls), 1)

class DraftChapterTests(TestCase):
    """Read-along must not synthesise a chapter that has not been released.

    A draft chapter is already absent from the print PDF, so slice_key_for
    returns None and _one skips it with "no section pdf". That protection is
    INCIDENTAL — it would evaporate the moment anyone built a preview PDF that
    included drafts. The filter below states the intent instead, and stops the
    command doing per-section PDF work for chapters it will never voice.
    """

    def setUp(self):
        from parody_web.tests_printing import (import_artifact,
                                               make_pdf_with_content)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        make_pdf_with_content(self.root / "print-book.pdf", 20)
        self.book = import_artifact()
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)

    def _run(self, *args, **kwargs):
        out, err = StringIO(), StringIO()
        with override_settings(PARODY_WEB_PRINT_ROOT=str(self.root),
                               PARODY_WEB_READALOUD_CACHE=self.cache.name):
            call_command("generate_readalong", *args, stdout=out, stderr=err,
                         **kwargs)
        return out.getvalue(), err.getvalue()

    def _draft_everything(self):
        # Both, as the importer sets them: draft is resolved per SECTION, and a
        # draft chapter is one whose sections all came back draft. The command
        # filters on the section, so setting only the chapter here would test
        # nothing (and could not happen — nothing but the importer writes these).
        self.book.chapters.all().update(draft=True)
        self.book.sections.all().update(draft=True)

    def test_a_draft_chapter_is_not_considered_at_all(self):
        """Not merely skipped downstream — excluded from the section list, so
        no PDF work is done for it."""
        self._draft_everything()
        with self.assertRaises(CommandError) as ctx:
            self._run(self.book.slug, skip_math=True)
        self.assertIn("no matching sections", str(ctx.exception))

    def test_include_drafts_puts_them_back(self):
        """For hearing a chapter before releasing it."""
        self._draft_everything()
        out, err = self._run(self.book.slug, skip_math=True, include_drafts=True)
        # It gets as far as looking for content, rather than being filtered out.
        self.assertNotIn("no matching sections", out + err)

    def test_publishing_a_chapter_makes_it_eligible(self):
        """The publish trigger: nothing detects the transition. A released
        chapter simply becomes visible to the next run, and the run is
        idempotent for everything already done."""
        self._draft_everything()
        with self.assertRaises(CommandError):
            self._run(self.book.slug, skip_math=True)
        self.book.chapters.all().update(draft=False)   # publish
        self.book.sections.all().update(draft=False)
        out, err = self._run(self.book.slug, skip_math=True)
        self.assertNotIn("no matching sections", out + err)


class KokoroQueueTests(RepaginationTests):
    """Engine kokoro: the box queues, the laptop voices, the box picks up."""

    def _kokoro(self, **kwargs):
        out, err = StringIO(), StringIO()
        with override_settings(PARODY_WEB_PRINT_ROOT=str(self.root),
                               PARODY_WEB_READALOUD_CACHE=self.cache.name,
                               PARODY_WEB_READALOUD_BUCKET=""):
            call_command("generate_readalong", self.book.slug,
                         key_artifact=str(self.key_artifact), skip_math=True,
                         engine="kokoro", voice="am_puck",
                         stdout=out, stderr=err, **kwargs)
        return out.getvalue(), err.getvalue()

    @property
    def queue(self):
        return Path(self.cache.name) / "queue"

    def _todos(self):
        return sorted(self.queue.glob("todo-*.json")) if self.queue.is_dir() \
            else []

    def _voice_the_queue(self):
        """What kokoro_worker does, with FakePolly standing in for Kokoro."""
        for todo in self._todos():
            entry = json.loads(todo.read_text())
            audio, marks = FakePolly()(entry["text"])
            key = entry["text_key"]
            (self.queue / f"done-{key}.mp3").write_bytes(audio)
            (self.queue / f"done-{key}.marks.json").write_text(
                json.dumps(marks))
            todo.unlink()

    def _puck(self):
        return ReadAlongTrack.objects.filter(section_key="al",
                                             voice_id="am_puck").first()

    def test_first_run_queues_and_writes_no_row(self):
        out, _ = self._kokoro()
        self.assertIn("queued al", out)
        self.assertIn("1 queued", out)
        self.assertIsNone(self._puck())
        self.assertEqual(len(self._todos()), 1)

    def test_pickup_makes_track(self):
        self._kokoro()
        self._voice_the_queue()
        out, _ = self._kokoro()
        self.assertIn("made al", out)
        row = self._puck()
        self.assertRegex(row.engine, r"^kokoro@[0-9a-f]{12}$")
        self.assertEqual(row.audio_name, f"{row.text_key}-am_puck.mp3")
        self.assertTrue((Path(self.cache.name) / row.audio_name).exists())
        self.assertEqual(list(self.queue.glob("done-*")), [])

    def test_third_run_is_have(self):
        self._kokoro()
        self._voice_the_queue()
        self._kokoro()
        out, _ = self._kokoro()
        self.assertIn("have al", out)
        self.assertEqual(self._todos(), [])

    def test_a_blank_is_queued_with_a_pause_after_its_answer(self):
        self._kokoro()
        entry = json.loads(self._todos()[0].read_text())
        self.assertEqual(entry["pauses"], [4])
        self.assertEqual(entry["text"].split()[4], "rate,")

    def test_the_track_is_keyed_with_its_pauses(self):
        from parody_web_readaloud.generate import text_key_for
        self._kokoro()
        entry = json.loads(self._todos()[0].read_text())
        self._voice_the_queue()
        self._kokoro()
        row = self._puck()
        self.assertEqual(row.text_key, entry["text_key"])
        self.assertEqual(row.text_key, text_key_for(
            entry["spoken"], "am_puck", "kokoro", pauses=[4]))
        self.assertEqual(list(self.queue.glob("done-*")), [])

    def test_a_preview_of_a_section_with_a_blank_still_runs(self):
        # --no-audio estimates the timings; it has no voice to pause.
        out, err = self._kokoro(no_audio=True)
        self.assertIn("made al", out, err)
        self.assertEqual(self._todos(), [])

    def test_a_track_voiced_without_pauses_is_requeued(self):
        # What every Puck track with a blank was before the pauses: the heal,
        # seeing a new narration version, must queue it again.
        from parody_web_readaloud.generate import text_key_for
        self._kokoro()
        entry = json.loads(self._todos()[0].read_text())
        self._voice_the_queue()
        self._kokoro()
        ReadAlongTrack.objects.filter(pk=self._puck().pk).update(
            text_key=text_key_for(entry["spoken"], "am_puck", "kokoro"),
            engine="kokoro@000000000000")
        out, _ = self._kokoro()
        self.assertIn("queued al", out)
        self.assertEqual(json.loads(self._todos()[0].read_text())["pauses"],
                         [4])

    def _with_table(self, extra):
        from unittest import mock

        from parody_web_readaloud import pronounce
        table = dict(pronounce.load_table(), **extra)
        return mock.patch.object(pronounce, "load_table", lambda: table)

    def test_table_edit_absent_word_restamps(self):
        self._kokoro()
        self._voice_the_queue()
        self._kokoro()
        before = self._puck()
        with self._with_table({"Bode": "bˈOdi"}):
            out, _ = self._kokoro()
        self.assertIn("(text key recorded)", out)
        after = self._puck()
        self.assertNotEqual(after.engine, before.engine)
        self.assertEqual(after.text_key, before.text_key)
        self.assertEqual(self._todos(), [])

    def test_table_edit_present_word_requeues(self):
        self._kokoro()
        self._voice_the_queue()
        self._kokoro()
        before = self._puck()
        with self._with_table({"pace.": "pˈAs"}):
            out, _ = self._kokoro()
        self.assertIn("queued al", out)
        self.assertEqual(len(self._todos()), 1)
        entry = json.loads(self._todos()[0].read_text())
        self.assertNotEqual(entry["text_key"], before.text_key)
        self.assertEqual(self._puck().engine, before.engine)

    def test_pickup_ignores_done_pair_for_other_text(self):
        self.queue.mkdir(parents=True, exist_ok=True)
        other = "0" * 64
        (self.queue / f"done-{other}.mp3").write_bytes(b"ID3-other")
        (self.queue / f"done-{other}.marks.json").write_text("[]")
        out, _ = self._kokoro()
        self.assertIn("queued al", out)
        self.assertIsNone(self._puck())
        self.assertTrue((self.queue / f"done-{other}.mp3").exists())

    def test_neural_keys_unchanged(self):
        from parody_web_readaloud.generate import text_key_for
        self._run()
        row = self._track()
        self.assertEqual(row.engine, "neural")
        self.assertEqual(row.text_key,
                         text_key_for(self.polly.calls[0], "Matthew", "neural"))

    def test_voice_and_engine_default_to_settings(self):
        out, err = StringIO(), StringIO()
        with override_settings(PARODY_WEB_PRINT_ROOT=str(self.root),
                               PARODY_WEB_READALOUD_CACHE=self.cache.name,
                               PARODY_WEB_READALOUD_BUCKET="",
                               PARODY_WEB_READALOUD_VOICE="am_puck",
                               PARODY_WEB_READALOUD_ENGINE="kokoro"):
            call_command("generate_readalong", self.book.slug,
                         key_artifact=str(self.key_artifact), skip_math=True,
                         stdout=out, stderr=err)
        self.assertIn("queued al", out.getvalue())
        entry = json.loads(self._todos()[0].read_text())
        self.assertEqual(entry["voice"], "am_puck")
        self.assertEqual((entry["book"], entry["chapter"], entry["section"]),
                         (self.book.slug, "one", "al"))


class FinalReviewCommandTests(KokoroQueueTests):
    def test_polly_row_of_another_engine_is_left_alone(self):
        """Polly behaviour is unchanged: the engine check is Kokoro's only."""
        self._run(engine="standard")
        out, _ = self._run()                    # default engine: neural
        self.assertIn("have al", out)
        self.assertEqual(len(self.polly.calls), 1)

    def test_restamp_keeps_the_rows_token_count(self):
        self._kokoro()
        self._voice_the_queue()
        self._kokoro()
        row = self._puck()
        ReadAlongTrack.objects.filter(pk=row.pk).update(token_count=999)
        with self._with_table({"Bode": "bˈOdi"}):
            out, _ = self._kokoro()
        self.assertIn("(text key recorded)", out)
        after = self._puck()
        self.assertEqual(after.token_count, 999)
        self.assertNotEqual(after.engine, row.engine)
