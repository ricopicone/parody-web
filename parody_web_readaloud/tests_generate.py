"""The whole pipeline, end to end, without AWS."""
import fitz
from django.test import SimpleTestCase

from parody_web_readaloud.generate import (build_track, chunk_text,
                                          cloze_boxes, pause_positions,
                                          prepare, reuse, synthesise,
                                          text_key_for)
from parody_web_readaloud.script import Token
from parody_web_readaloud.speech import SkipMath


def fake_synth(text):
    """One mark per word, 100ms apart, at the offsets POLLY WOULD GIVE.

    Byte offsets, not character offsets. This stub used to compute character
    offsets — the same assumption the code under test was making — so the pair
    agreed with each other and disagreed with AWS, and every test passed while
    the real thing dropped two thirds of a section's words. Verified against
    the live API: in `alpha \u201cbeta\u201d gamma delta`, Polly puts `gamma`
    at 17, its BYTE offset, where its character offset is 13.
    """
    marks, offset, time_ms = [], 0, 0
    for word in text.split():
        marks.append({"type": "word", "start": offset, "time": time_ms,
                      "value": word})
        offset += len(word.encode("utf-8")) + 1
        time_ms += 100
    return b"ID3-fake-audio", marks


def _page_pdf(drop=0):
    """A page reading `at a fixed ______, which sets` with a real rule.

    `drop` shifts everything down the page, standing in for a repagination:
    the same words, typeset somewhere else. Every box moves; not a syllable of
    the narration does.
    """
    doc = fitz.open()
    page = doc.new_page(width=300, height=100)
    page.insert_text((10, 20 + drop), "at a fixed", fontsize=10)
    page.insert_text((95, 20 + drop), ", which sets", fontsize=10)
    page.draw_line(fitz.Point(58, 22 + drop), fitz.Point(92, 22 + drop),
                   width=0.6)
    out = doc.tobytes()
    doc.close()
    return out


HTML = ('<p>at a fixed <span class="cloze-key">sampling rate</span>'
        ', which sets</p>')


def _footnote_pdf():
    """Two pages: a footnote at the foot of the first, the prose on the next.

    The prose's "here," extracts glued to what precedes it — as system
    dynamics' "𝑠here," does — so the page's only bare "here" is the
    footnote's. A blank sits between "y" and "zhere,".
    """
    doc = fitz.open()
    first = doc.new_page(width=300, height=200)
    first.insert_text((10, 20), "alpha", fontsize=10)
    first.insert_text((10, 180), "1 we exclude them here.", fontsize=8)
    second = doc.new_page(width=300, height=200)
    second.insert_text((10, 20), "x y x y", fontsize=10)
    second.draw_line(fitz.Point(60, 22), fitz.Point(90, 22), width=0.6)
    second.insert_text((95, 20), "zhere, omega", fontsize=10)
    out = doc.tobytes()
    doc.close()
    return out


FOOTNOTE_HTML = (
    '<p>alpha x y x y <span class="cloze-key">gain</span> here, omega'
    '<a href="#fn1" class="footnote-ref" id="fnref1" role="doc-noteref">'
    '<sup>1</sup></a></p>\n'
    '<section id="footnotes" class="footnotes footnotes-end-of-document" '
    'role="doc-endnotes">\n<hr />\n<ol>\n<li id="fn1"><p>we exclude them '
    'here.<a href="#fnref1" class="footnote-back" role="doc-backlink">↩︎</a>'
    '</p></li>\n</ol>\n</section>\n')


class FootnoteAlignmentTests(SimpleTestCase):
    """The footnotes are not spoken, but the page prints them: both routes
    from a script to its boxes must still count their words."""

    def test_the_prose_is_boxed_on_its_own_page(self):
        prep = prepare(FOOTNOTE_HTML, _footnote_pdf(), math=SkipMath())
        words = [p for p in prep.placed if p.token.kind == "word"]
        self.assertEqual([p.token.text for p in words],
                         ["alpha", "x", "y", "x", "y", "here,", "omega"])
        self.assertEqual([p.page for p in words], [0, 1, 1, 1, 1, 1, 1])

    def test_the_blank_is_found_between_its_neighbours(self):
        boxes = cloze_boxes(FOOTNOTE_HTML, _footnote_pdf())
        self.assertEqual([(b["kind"], b["page"]) for b in boxes],
                         [("cloze", 1)])


class BuildTrackTests(SimpleTestCase):
    def setUp(self):
        self.track = build_track(HTML, _page_pdf(), fake_synth, math=SkipMath())

    def test_every_spoken_word_carries_a_timing(self):
        self.assertTrue(self.track["words"])
        for word in self.track["words"]:
            self.assertIn("start_ms", word)
            self.assertIn("end_ms", word)
            self.assertLessEqual(word["start_ms"], word["end_ms"])

    def test_the_answer_is_spoken(self):
        spoken = [w["word"] for w in self.track["words"]]
        self.assertIn("sampling", spoken)
        self.assertIn("rate,", spoken)

    def test_prose_words_are_placed_on_the_page(self):
        placed = [w for w in self.track["words"] if "page" in w]
        self.assertTrue(placed)
        self.assertEqual(placed[0]["page"], 0)

    def test_the_cloze_is_reported_with_the_rule_box_and_a_window(self):
        self.assertEqual(len(self.track["clozes"]), 1)
        cloze = self.track["clozes"][0]
        self.assertEqual(cloze["answer"], "sampling rate")
        self.assertEqual(cloze["kind"], "cloze")
        self.assertEqual(cloze["page"], 0)
        self.assertLess(cloze["x0"], cloze["x1"])
        self.assertLessEqual(cloze["start_ms"], cloze["end_ms"])

    def test_the_cloze_becomes_due_after_its_answer_is_spoken(self):
        cloze = self.track["clozes"][0]
        said = {w["word"]: w for w in self.track["words"]}
        self.assertGreaterEqual(cloze["end_ms"], said["sampling"]["end_ms"])

    def test_audio_comes_back_for_storing(self):
        self.assertEqual(self.track["audio_bytes"], b"ID3-fake-audio")
        self.assertGreater(self.track["duration_ms"], 0)

    def test_a_section_with_no_clozes_still_produces_a_track(self):
        track = build_track("<p>just prose here</p>", _page_pdf(), fake_synth,
                            math=SkipMath())
        self.assertEqual(track["clozes"], [])
        self.assertTrue(track["words"])


class NonAsciiOffsetTests(SimpleTestCase):
    """Curly quotes, dashes and accents must not desynchronise the marks.

    Polly reports a mark's `start` as a BYTE offset into the text it was sent.
    Resolving those against character offsets works perfectly until the first
    character that is not one byte wide — and typeset prose is full of them:
    curly quotes, en and em dashes, accented names, degree signs. From there
    the two run apart, and every later mark either matches nothing (the word is
    dropped, and the karaoke mark sits still through it) or matches some OTHER
    word's offset by coincidence, which puts the highlight on the wrong word
    somewhere else on the page.

    Measured on the live corpus before the fix: 46 of 183 tracks ran under 100
    words per minute against real speech of about 150, and the worst were at
    30. The reported section carried 1476 tokens and kept 505 words.
    """

    ASCII = "<p>the sampling rate is fixed here today</p>"
    CURLY = "<p>the \u201csampling rate\u201d is fixed \u2014 here today</p>"

    def test_plain_ascii_keeps_every_word(self):
        track = build_track(self.ASCII, _page_pdf(), fake_synth,
                            math=SkipMath())
        self.assertEqual(len(track["words"]), 7)

    def test_curly_quotes_and_a_dash_keep_every_word_too(self):
        track = build_track(self.CURLY, _page_pdf(), fake_synth,
                            math=SkipMath())
        spoken = [w["word"] for w in track["words"]]
        # Eight spoken words: the seven of the ascii version plus the dash,
        # with the quotes riding on the words they hug.
        self.assertEqual(len(spoken), 8, spoken)
        self.assertIn("today", spoken)

    def test_every_word_after_the_first_wide_character_still_arrives(self):
        """The tail is what went missing, so the tail is what is asserted."""
        track = build_track(self.CURLY, _page_pdf(), fake_synth,
                            math=SkipMath())
        spoken = [w["word"] for w in track["words"]]
        for word in ("is", "fixed", "here", "today"):
            self.assertIn(word, spoken)

    def test_a_word_is_attributed_to_the_token_that_said_it(self):
        """Dropping words is the visible half; mis-attributing them is worse.

        A drifted offset can land on another word's cursor by coincidence, and
        the word then takes that token's box — the highlight jumps to somewhere
        else on the page entirely.
        """
        prep = prepare(self.CURLY, _page_pdf(), math=SkipMath())
        track = synthesise(prep, fake_synth)
        for entry in track["words"]:
            owner = prep.tokens[entry["token"]]
            self.assertEqual(owner.kind, "word")
            # The spoken word, less the punctuation the page does not carry.
            said = entry["word"].strip("\u201c\u201d,.")
            if said and said != "\u2014":
                self.assertEqual(said, owner.text.strip("\u201c\u201d,."),
                                 f"{said!r} was credited to {owner.text!r}")


class TextKeyTests(SimpleTestCase):
    """The key that pagination is not allowed to touch."""

    def test_the_same_words_in_the_same_voice_key_the_same(self):
        self.assertEqual(text_key_for("hello there", "Matthew", "neural"),
                         text_key_for("hello there", "Matthew", "neural"))

    def test_repagination_cannot_reach_it(self):
        """The whole point: a text key is computed from text, so there is
        nowhere for a page number to enter it."""
        moved = prepare(HTML, _page_pdf(drop=40), math=SkipMath())
        still = prepare(HTML, _page_pdf(), math=SkipMath())
        self.assertNotEqual([s.box for s in moved.placed],
                            [s.box for s in still.placed])
        self.assertEqual(text_key_for(moved.text, "Matthew", "neural"),
                         text_key_for(still.text, "Matthew", "neural"))

    def test_a_different_voice_is_a_different_recording(self):
        self.assertNotEqual(text_key_for("hello", "Matthew", "neural"),
                            text_key_for("hello", "Joanna", "neural"))

    def test_a_different_engine_is_a_different_recording(self):
        self.assertNotEqual(text_key_for("hello", "Matthew", "neural"),
                            text_key_for("hello", "Matthew", "standard"))

    def test_changing_a_word_changes_the_key(self):
        self.assertNotEqual(text_key_for("hello there", "Matthew", "neural"),
                            text_key_for("hello here", "Matthew", "neural"))


class ReuseTests(SimpleTestCase):
    """Repaginating must move the boxes and leave the timings alone.

    This is the whole cost argument: reflow cascades through a book, so editing
    chapter 1 changes the slice key of nearly every section after it. If the
    audio were keyed on that, a typo would re-buy the book.
    """

    def setUp(self):
        self.original = build_track(HTML, _page_pdf(), fake_synth,
                                    math=SkipMath())
        self.moved = prepare(HTML, _page_pdf(drop=40), math=SkipMath())
        self.track = reuse(self.moved, self.original["words"])

    def test_every_timing_survives_untouched(self):
        before = [(w["word"], w["start_ms"], w["end_ms"], w["token"])
                  for w in self.original["words"]]
        after = [(w["word"], w["start_ms"], w["end_ms"], w["token"])
                 for w in self.track["words"]]
        self.assertEqual(before, after)

    def test_the_boxes_are_taken_from_the_new_pagination(self):
        was = [w["y0"] for w in self.original["words"] if "y0" in w]
        now = [w["y0"] for w in self.track["words"] if "y0" in w]
        self.assertTrue(was and now)
        self.assertNotEqual(was, now)
        self.assertEqual(len(was), len(now))

    def test_the_cloze_moves_with_its_rule_and_keeps_its_window(self):
        was, now = self.original["clozes"][0], self.track["clozes"][0]
        self.assertEqual(was["answer"], now["answer"])
        self.assertEqual((was["start_ms"], was["end_ms"]),
                         (now["start_ms"], now["end_ms"]))
        self.assertGreater(now["y0"], was["y0"])

    def test_no_audio_comes_back_because_none_was_bought(self):
        """None, not b"" — the caller must keep the file it already has
        rather than write a second copy of the same recording."""
        self.assertIsNone(self.track["audio_bytes"])
        self.assertEqual(self.track["duration_ms"],
                         self.original["duration_ms"])

    def test_a_token_index_off_the_end_refuses_rather_than_guessing(self):
        """Boxing a word by an index that has moved would put the karaoke mark
        somewhere arbitrary. Paying for the audio again is the lesser harm."""
        stale = [dict(self.original["words"][0], token=9999)]
        self.assertIsNone(reuse(self.moved, stale))

    def test_it_agrees_with_synthesising_the_same_page_afresh(self):
        """Both routes assemble through the same code, so a reused track and a
        freshly bought one of the same words on the same page must match."""
        fresh = synthesise(self.moved, fake_synth)
        for field in ("words", "clozes", "regions", "pages"):
            self.assertEqual(fresh[field], self.track[field])


class ChunkTextTests(SimpleTestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(chunk_text("One. Two."), ["One. Two."])

    def test_empty_text_is_no_chunks(self):
        self.assertEqual(chunk_text(""), [])

    def test_long_text_splits_on_sentence_boundaries(self):
        text = " ".join(["This is a sentence."] * 400)
        chunks = chunk_text(text, limit=200)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 200)
            self.assertTrue(chunk.endswith("."))

    def test_no_words_are_lost_in_chunking(self):
        text = " ".join(["Alpha beta gamma."] * 50)
        rejoined = " ".join(chunk_text(text, limit=120))
        self.assertEqual(rejoined.split(), text.split())


class ChunkTextPartitionTests(SimpleTestCase):
    """Chunking must bound every piece and lose nothing.

    The timings are resolved against character offsets into the joined text, so
    a chunking that drops or adds a character shifts every later word's box.
    """

    def test_an_overlong_run_with_no_sentence_break_is_still_split(self):
        """SRE renders one equation as hundreds of words and no full stop.
        Polly rejected exactly this, mid-book, in production."""
        text = " ".join(["StartFraction"] * 800)
        chunks = chunk_text(text, limit=200)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 200)

    def test_the_partition_is_exact(self):
        text = " ".join(f"w{i}" for i in range(500))
        chunks = chunk_text(text, limit=97)
        self.assertEqual(" ".join(chunks), text)

    def test_the_partition_is_exact_with_sentences(self):
        text = " ".join(["alpha beta gamma."] * 60)
        chunks = chunk_text(text, limit=120)
        self.assertEqual(" ".join(chunks), text)

    def test_sentence_ends_are_still_preferred(self):
        text = "one two three. four five six. seven eight nine."
        chunks = chunk_text(text, limit=30)
        self.assertTrue(all(c.endswith(".") for c in chunks[:-1]), chunks)

    def test_a_single_word_over_the_limit_goes_out_whole(self):
        """Splitting inside a word would corrupt the offset mapping."""
        text = "x" * 50
        self.assertEqual(chunk_text(text, limit=10), [text])


class FakeMaths:
    """SRE stood in for: speaks an equation, and draws one."""

    def speak_all(self, items):
        return [f"the equation {i}" for i, _ in enumerate(items)]

    def render_all(self, items):
        return [f"<svg data-latex='{latex}'/>" for latex, _ in items]


def _equation_pdf():
    """A page whose equation prints with a blank where the answer was."""
    doc = fitz.open()
    page = doc.new_page(width=300, height=120)
    page.insert_text((10, 20), "so we write", fontsize=10)
    page.insert_text((10, 45), "Z =", fontsize=10)
    page.draw_line(fitz.Point(30, 46), fitz.Point(70, 46), width=0.6)
    page.insert_text((10, 70), "and rearranged", fontsize=10)
    out = doc.tobytes()
    doc.close()
    return out


EQ_HTML = ('<p>so we write <span class="math display">\\['
           r'\begin{aligned} Z = \class{cloze-key}{\frac{v} {i}}.\end{aligned}'
           '\\]</span> and rearranged</p>')


class ClozeInsideAnEquationTests(SimpleTestCase):
    """Task #660: the answer was spoken but never shown.

    The author clozes part of an equation, so key mode marks the answer INSIDE
    the maths and no cloze token is ever made. 171 blanks in the electronics
    primer reached the reader as a blank with nothing above it.
    """

    def setUp(self):
        self.track = build_track(EQ_HTML, _equation_pdf(), fake_synth,
                                 math=FakeMaths())
        self.clozes = self.track["clozes"]

    def test_the_equation_becomes_a_revealable_blank(self):
        self.assertEqual(len(self.clozes), 1)
        self.assertEqual(self.clozes[0]["kind"], "math_cloze")

    def test_it_reveals_the_whole_equation_with_the_answer_in_place(self):
        svg = self.clozes[0]["svg"]
        self.assertIn(r"\frac{v} {i}", svg, "the answer must be in the picture")
        self.assertNotIn("cloze-key", svg,
                         "a stylesheet that hides .cloze-key would hide the "
                         "answer the reveal exists to show")

    def test_it_is_timed_to_the_equation_being_read(self):
        """Revealed as it is spoken, and the hold falls at the end of it."""
        cloze = self.clozes[0]
        self.assertLess(cloze["start_ms"], cloze["end_ms"])
        spoken = [w for w in self.track["words"]
                  if w["token"] == cloze["token"]]
        self.assertTrue(spoken)
        self.assertEqual(cloze["start_ms"], min(w["start_ms"] for w in spoken))
        self.assertEqual(cloze["end_ms"], max(w["end_ms"] for w in spoken))

    def test_it_sits_on_the_equation_itself(self):
        cloze = self.clozes[0]
        for key in ("page", "x0", "y0", "x1", "y1"):
            self.assertIn(key, cloze)
        self.assertLess(cloze["y0"], cloze["y1"])

    def test_an_unplaced_equation_reveals_nothing(self):
        """Silence beats revealing over the wrong part of the page."""
        html = ('<p>alpha <span class="math display">\\['
                r'\begin{aligned} Q = \class{cloze-key}{xyz}.\end{aligned}'
                '\\]</span> omega</p>')
        doc = fitz.open()
        page = doc.new_page(width=300, height=60)
        page.insert_text((10, 20), "nothing resembling that text", fontsize=10)
        pdf = doc.tobytes()
        doc.close()
        track = build_track(html, pdf, fake_synth, math=FakeMaths())
        self.assertEqual(track["clozes"], [])

    def test_an_ordinary_equation_is_not_a_blank(self):
        html = ('<p>so <span class="math display">\\[a = b\\]</span> then</p>')
        track = build_track(html, _equation_pdf(), fake_synth,
                            math=FakeMaths())
        self.assertEqual(track["clozes"], [])

    def test_the_spoken_text_does_not_depend_on_the_marker(self):
        """What the reader has already paid for must not be invalidated: the
        marker is transparent to SRE, so the text key cannot move."""
        prep = prepare(EQ_HTML, _equation_pdf(), math=FakeMaths())
        plain = EQ_HTML.replace(r"\class{cloze-key}{\frac{v} {i}}",
                                r"\frac{v} {i}")
        self.assertEqual(prepare(plain, _equation_pdf(),
                                 math=FakeMaths()).text, prep.text)


class ClozeBoxesTests(SimpleTestCase):
    """Where the blanks are, for a book nobody has bought read-along for.

    Notes coverage measures ink against these boxes. They used to exist only
    on a track, so on a book without read-along every section was
    unmeasurable and no student's notes ever counted as done.
    """

    def test_the_box_is_the_one_a_track_would_carry(self):
        boxes = cloze_boxes(HTML, _page_pdf())
        track = build_track(HTML, _page_pdf(), fake_synth, math=SkipMath())
        where = ("page", "x0", "y0", "x1", "y1")
        self.assertEqual([{k: b[k] for k in where} for b in boxes],
                         [{k: c[k] for k in where} for c in track["clozes"]])
        self.assertEqual(boxes[0]["kind"], "cloze")

    def test_it_follows_the_page_when_the_book_reflows(self):
        moved = cloze_boxes(HTML, _page_pdf(drop=30))[0]
        here = cloze_boxes(HTML, _page_pdf())[0]
        self.assertAlmostEqual(moved["y0"] - here["y0"], 30, delta=0.5)

    def test_a_clozed_equation_keeps_its_box_without_a_picture(self):
        """A track drops it (nothing to reveal); the student still writes there."""
        boxes = cloze_boxes(EQ_HTML, _equation_pdf())
        self.assertEqual([b["kind"] for b in boxes], ["math_cloze"])
        track = build_track(EQ_HTML, _equation_pdf(), fake_synth, math=SkipMath())
        self.assertEqual(track["clozes"], [])

    def test_prose_has_no_blanks(self):
        self.assertEqual(cloze_boxes("<p>just prose here</p>", _page_pdf()), [])


class SpokenEndTests(SimpleTestCase):
    """A blank holds when its answer has been SAID, not when the next word
    starts: Kokoro marks are exact onsets, so holding at the next word's start
    clipped the answer (and, early, cut its tail; task 981)."""

    HTML = ('<p>at a fixed <span class="cloze-key">sampling rate</span>, '
            'which sets the pace.</p>')

    def _with_ends(self, text):
        marks, offset, clock = [], 0, 0
        for word in text.split():
            marks.append({"type": "word", "start": offset, "time": clock,
                          "end": clock + 60, "value": word})
            offset += len(word.encode("utf-8")) + 1
            clock += 100
        return b"ID3-fake-audio", marks

    def test_synthesise_keeps_spoken_end(self):
        track = build_track(self.HTML, _page_pdf(), self._with_ends,
                            math=SkipMath())
        self.assertTrue(all("spoken_end_ms" in w for w in track["words"]))
        self.assertEqual(track["words"][0]["spoken_end_ms"], 60)

    def test_cloze_holds_at_its_answers_spoken_end(self):
        track = build_track(self.HTML, _page_pdf(), self._with_ends,
                            math=SkipMath())
        cloze = track["clozes"][0]
        answer = [w for w in track["words"] if w["token"] == cloze["token"]]
        self.assertEqual(cloze["end_ms"], answer[-1]["spoken_end_ms"])
        self.assertLess(cloze["end_ms"], answer[-1]["end_ms"])

    def test_polly_marks_hold_at_the_next_words_start(self):
        track = build_track(self.HTML, _page_pdf(), fake_synth,
                            math=SkipMath())
        cloze = track["clozes"][0]
        answer = [w for w in track["words"] if w["token"] == cloze["token"]]
        self.assertEqual(cloze["end_ms"], answer[-1]["end_ms"])
        self.assertNotIn("spoken_end_ms", answer[-1])

    def test_reuse_keeps_spoken_end(self):
        made = build_track(self.HTML, _page_pdf(), self._with_ends,
                           math=SkipMath())
        moved = reuse(prepare(self.HTML, _page_pdf(drop=1), math=SkipMath()),
                      made["words"])
        self.assertEqual([w.get("spoken_end_ms") for w in moved["words"]],
                         [w.get("spoken_end_ms") for w in made["words"]])
        self.assertEqual(moved["clozes"][0]["end_ms"],
                         made["clozes"][0]["end_ms"])


class PausePositionTests(SimpleTestCase):
    """Rico, task 981: the voice pauses after each blank's answer.

    The player holds a blank when its answer has been said, and in ~30% of
    blanks the answer ran straight into the next word, so the hold cut into
    speech. These are the words a pause follows: the last word said at or
    before each blank, wherever something is said after it.
    """

    def test_after_a_cloze_answers_last_word(self):
        tokens = [Token("word", "fixed"),
                  Token("cloze", answer=["sampling", "rate"], trail=","),
                  Token("word", "which")]
        self.assertEqual(pause_positions(tokens, [0, 1, 1, 2]), [2])

    def test_after_a_clozed_equation(self):
        tokens = [Token("word", "so"),
                  Token("math", latex="x = \\class{cloze-key}{2}", blanks=1),
                  Token("word", "and")]
        self.assertEqual(pause_positions(tokens, [0, 1, 1, 1, 2]), [3])

    def test_a_figure_cloze_pauses_after_the_word_before_it(self):
        tokens = [Token("word", "see"), Token("figure_cloze", src="f.png"),
                  Token("word", "then")]
        self.assertEqual(pause_positions(tokens, [0, 2]), [0])

    def test_none_at_the_end_or_before_anything_is_said(self):
        tokens = [Token("figure_cloze", src="f.png"), Token("word", "then"),
                  Token("cloze", answer=["last"])]
        self.assertEqual(pause_positions(tokens, [1, 2]), [])

    def test_plain_maths_and_words_do_not_pause(self):
        tokens = [Token("word", "so"), Token("math", latex="x = 2"),
                  Token("word", "and")]
        self.assertEqual(pause_positions(tokens, [0, 1, 1, 1, 2]), [])

    def test_two_blanks_meeting_pause_once_each(self):
        tokens = [Token("cloze", answer=["a"]), Token("cloze", answer=["b"]),
                  Token("figure_cloze", src="f.png"), Token("word", "c")]
        self.assertEqual(pause_positions(tokens, [0, 1, 3]), [0, 1])


class PausedTextKeyTests(SimpleTestCase):
    def test_no_pauses_is_the_key_it_always_was(self):
        import hashlib
        old = hashlib.sha256("am_puck\x00kokoro\x00a b c".encode()).hexdigest()
        self.assertEqual(text_key_for("a b c", "am_puck", "kokoro"), old)
        self.assertEqual(text_key_for("a b c", "am_puck", "kokoro", pauses=[]),
                         old)

    def test_pauses_are_part_of_the_audio_identity(self):
        plain = text_key_for("a b c", "am_puck", "kokoro")
        one = text_key_for("a b c", "am_puck", "kokoro", pauses=[0])
        other = text_key_for("a b c", "am_puck", "kokoro", pauses=[1])
        self.assertEqual(len({plain, one, other}), 3)


class SynthesisePausesTests(SimpleTestCase):
    def test_pauses_reach_a_synth_that_asks_and_no_other(self):
        prep = prepare("<p>at a fixed <span class=\"cloze-key\">sampling "
                       "rate</span>, which sets the pace.</p>", _page_pdf(),
                       math=SkipMath())
        seen = []

        def plain(text):
            seen.append("plain")
            return fake_synth(text)

        def pausing(text, pauses=()):
            seen.append(list(pauses))
            return fake_synth(text)

        synthesise(prep, plain)
        synthesise(prep, pausing, pauses=[4])
        self.assertEqual(seen, ["plain", [4]])


class HoldInSilenceTests(SimpleTestCase):
    """End to end, worker to box: a blank holds where its silence STARTS.

    The worker pads the silence after a blank (kokoro_worker.pause_plan) and
    moves every later word; the box then holds the blank (generate._assemble).
    If the two disagree on where the answer stopped, the hold drifts to the
    END of the silence — the next word's onset — which is the very cut into
    speech the pause exists to remove. Review of the pause change found it
    did, for a figure cloze and for an answer Kokoro left a word untimed in.
    """

    def _hold(self, tokens, timed):
        from parody_web_readaloud.align import Placed
        from parody_web_readaloud.generate import Prepared
        from parody_web_readaloud.kokoro_worker import (PAUSE_MS,
                                                        marks_from_tokens,
                                                        pause_plan)
        from parody_web_readaloud.speech import build_speech
        text, owners = build_speech(tokens, math=SkipMath())
        prep = Prepared(tokens=tokens, pages=[[100, 100]], svgs={},
                        text=text, owners=owners,
                        placed=[Placed(token=t, index=i, page=0,
                                       box=(0, 0, 10, 10))
                                for i, t in enumerate(tokens)])
        pauses = pause_positions(tokens, owners)
        marks, _ = marks_from_tokens(text, timed)
        insertions, shifted = pause_plan(marks, pauses)
        track = synthesise(prep, lambda t, pauses=(): (b"x", shifted),
                           pauses=pauses)
        self.assertEqual(len(insertions), 1)
        (cut, add), = insertions
        self.assertEqual(add, PAUSE_MS)
        (cloze,) = track["clozes"]
        return cloze["end_ms"], cut

    def test_an_answer_with_every_word_timed(self):
        hold, silence = self._hold(
            [Token("word", "fixed"), Token("cloze", answer=["rate"]),
             Token("word", "which")],
            [("fixed", 0.0, 0.3), ("rate", 0.3, 0.6), ("which", 0.6, 0.9)])
        self.assertEqual(hold, silence)

    def test_a_figure_cloze(self):
        hold, silence = self._hold(
            [Token("word", "see"), Token("figure_cloze", src="f.png"),
             Token("word", "then")],
            [("see", 0.0, 0.3), ("then", 0.3, 0.6)])
        self.assertEqual(hold, silence)

    def test_an_answer_whose_last_word_kokoro_did_not_time(self):
        hold, silence = self._hold(
            [Token("word", "is"), Token("cloze", answer=["x", "—"]),
             Token("word", "then")],
            [("is", 0.0, 0.2), ("x", 0.2, 0.4), ("then", 0.4, 0.7)])
        self.assertEqual(hold, silence)

    def test_an_answer_with_an_untimed_word_before_its_last(self):
        hold, silence = self._hold(
            [Token("word", "is"), Token("cloze", answer=["—", "rate"]),
             Token("word", "then")],
            [("is", 0.0, 0.2), ("rate", 0.2, 0.5), ("then", 0.5, 0.8)])
        self.assertEqual(hold, silence)
