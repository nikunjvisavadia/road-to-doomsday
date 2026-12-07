"""Offline checks for the pieces that do not need the network or the media tools.
Run with:  python -m unittest discover -s tests -v"""
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pipeline import common, main, render, visuals

CFG = json.loads((Path(__file__).resolve().parent.parent / 'config.json').read_text(encoding='utf-8'))
EPISODES = common.episodes()


class ImageQuota(unittest.TestCase):
    """When the free FLUX allowance runs out: wait for the reset if it is close, else fall back."""

    def run_build(self, clock, pause_hours):
        import tempfile
        from unittest import mock
        record = EPISODES[40]
        used = []

        def no_flux(prompt, path):
            raise visuals.QuotaExhausted('used up')

        def fallback(prompt, path, seed):
            used.append(seed)
            from PIL import Image
            Image.new('RGB', (visuals.W, visuals.H), (10, 20, 30)).save(path, format='JPEG')

        with tempfile.TemporaryDirectory() as tmp,                 mock.patch.object(visuals, 'flux', no_flux), mock.patch.object(visuals, 'pollinations', fallback),                 mock.patch.object(visuals, 'plan_prompts', lambda r, chunks: ([f'prompt number {i} for the scene' for i in range(len(chunks))], 'test')),                 mock.patch.object(visuals, 'now_utc', lambda: clock):
            scenes = visuals.build(record, Path(tmp), 7, pause_hours)
        return scenes, used

    def test_waits_for_the_reset_when_it_is_close(self):
        clock = datetime(2026, 12, 6, 21, 30, tzinfo=timezone.utc)
        with self.assertRaises(common.Pause) as caught:
            self.run_build(clock, 3)
        self.assertEqual(caught.exception.until, datetime(2026, 12, 7, 0, 4, tzinfo=timezone.utc))

    def test_uses_the_fallback_earlier_in_the_day(self):
        clock = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        scenes, used = self.run_build(clock, 3)
        self.assertEqual(len(scenes), 7)
        self.assertEqual(len(used), 7)


class Schedule(unittest.TestCase):
    def test_normal_pace_is_the_target(self):
        now = datetime(2026, 12, 6, 21, 0, tzinfo=timezone.utc)
        self.assertEqual(common.interval_minutes(CFG, now, 172), 90)

    def test_pace_tightens_when_behind_but_not_below_floor(self):
        now = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
        gap = common.interval_minutes(CFG, now, 172)
        self.assertLess(gap, 90)
        self.assertGreaterEqual(gap, CFG['min_interval_minutes'])
        self.assertEqual(common.interval_minutes(CFG, datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc), 172), CFG['min_interval_minutes'])

    def test_every_part_fits_before_the_deadline_from_now(self):
        now = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)
        t, left = now, 173
        while left:
            left -= 1
            t += timedelta(minutes=common.interval_minutes(CFG, t, left) if left else 0)
        self.assertLessEqual(t, common.parse_ts(CFG['deadline_utc']) + timedelta(minutes=1))

    def test_scene_count_follows_the_image_budget(self):
        self.assertEqual(common.scene_count(CFG, 90), 9)
        self.assertEqual(common.scene_count(CFG, 80), 8)
        self.assertGreaterEqual(common.scene_count(CFG, 60), CFG['min_scenes'])
        for gap in (60, 70, 80, 90):
            if common.scene_count(CFG, gap) > CFG['min_scenes']:
                self.assertLessEqual(common.scene_count(CFG, gap) * 1440 / gap, CFG['daily_image_budget'])

    def test_due_time_falls_back_to_last_post_plus_90(self):
        state = {'next_part': 28, 'published': {'27': {'media_id': '1', 'published_at': '2026-12-04T14:29:34+00:00'}}}
        self.assertEqual(common.due_time(state), datetime(2026, 12, 4, 15, 59, 34, tzinfo=timezone.utc))
        state['schedule'] = {'next_due_at': '2026-12-07T01:00:00+00:00'}
        self.assertEqual(common.due_time(state), datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc))


class Scripts(unittest.TestCase):
    def test_all_200_parts_exist_once(self):
        self.assertEqual(sorted(r['part'] for r in EPISODES), list(range(1, 201)))

    def test_every_remaining_script_splits_cleanly_for_every_scene_count(self):
        for record in EPISODES:
            if record['part'] < 28:
                continue
            for count in range(CFG['min_scenes'], CFG['scenes'] + 1):
                chunks = visuals.split_narration(record['narration'], count)
                self.assertEqual(len(chunks), count)
                self.assertEqual(' '.join(chunks).split(), record['narration'].split())
                self.assertTrue(all(len(c.split()) >= 5 for c in chunks), (record['part'], count))

    def test_captions_fit_instagram_and_start_with_the_part(self):
        from pipeline import captions
        for record in EPISODES:
            caption = captions.assemble(record, CFG, *captions.template(record))
            self.assertLessEqual(len(caption), 2200)
            self.assertRegex(caption, rf"^Part 0*{record['part']} — ")
            self.assertIn(record['title'], caption.splitlines()[0])
            self.assertNotIn(record['body'], caption)                 # a teaser, not the script
            tags = [w for w in caption.split() if w.startswith('#')]
            self.assertLessEqual(len(tags), CFG['max_hashtags'], record['part'])
            self.assertGreaterEqual(len(tags), 4, record['part'])
            self.assertEqual(len(tags), len({t.lower() for t in tags}))
            self.assertIn(CFG['disclaimer'], caption)

    def test_caption_hashtags_name_the_film(self):
        from pipeline import captions
        by_part = {r['part']: r for r in EPISODES}
        self.assertIn('#DoctorStrange', captions.hashtags(by_part[38], CFG))
        self.assertEqual(captions.camel_tag('Loki season 2'), '#Loki')
        self.assertEqual(captions.camel_tag('Spider-Man: Brand New Day (2026)'), '#SpiderManBrandNewDay')
        self.assertEqual(captions.camel_tag('Doctor Strange in the Multiverse of Madness'), '#MultiverseOfMadness')
        self.assertEqual(captions.camel_tag('Avengers: Doomsday official trailer'), '#AvengersDoomsday')
        self.assertIsNone(captions.camel_tag('Released Marvel films and series'))
        tags = captions.hashtags(by_part[38], CFG, ['#StephenStrange', 'Marvel', '#Kamar-Taj', '#x', '#Extra1', '#Extra2'])
        self.assertEqual(tags, ['#AvengersDoomsday', '#MCU', '#Marvel', '#StephenStrange', '#KamarTaj'])

    def test_ai_caption_must_tease_not_retell(self):
        from pipeline import captions
        record = {r['part']: r for r in EPISODES}[38]
        good = {'hook': 'A brilliant surgeon loses the one thing his whole identity was built on. The search for a cure '
                        'takes him somewhere medicine cannot explain.',
                'question': 'Would you give up everything you know for a second chance?',
                'keywords': ['Doctor Strange recap', 'Stephen Strange origin', 'Kamar-Taj explained', 'MCU timeline'],
                'hashtags': ['#DoctorStrange', '#StephenStrange']}
        hook, question, keywords, tags = captions.check(good, record)
        self.assertEqual(len(keywords), 4)
        spoiled = dict(good, keywords=good['keywords'] + ['Ancient One death'])
        self.assertNotIn('Ancient One death', captions.check(spoiled, record)[2])
        retold =dict(good, hook=' '.join(record['body'].split()[:30]))
        with self.assertRaises(ValueError):
            captions.check(retold, record)
        with self.assertRaises(ValueError):
            captions.check(dict(good, question='Tell us what you think'), record)
        with self.assertRaises(ValueError):
            captions.check(dict(good, hook=good['hook'] + ' #MCU'), record)

    def test_caption_falls_back_to_the_template_without_the_ai_writer(self):
        from unittest import mock
        from pipeline import captions
        record = {r['part']: r for r in EPISODES}[38]
        with mock.patch.dict('os.environ', {'GEMINI_API_KEY': ''}):
            caption, source = captions.build(record, CFG)
        self.assertEqual(source, 'template')
        self.assertTrue(caption.startswith('Part 038 — Stephen Strange loses everything'))
        self.assertIn('Up next, Part 039', caption)

    def test_plain_prompts_are_unique_and_usable(self):
        for record in EPISODES[27:60]:
            chunks = visuals.split_narration(record['narration'], 10)
            prompts = visuals.clean_prompts(visuals.plain_plan(record, chunks), 10)
            self.assertEqual(len(prompts), 10)

    def test_expected_reel_length_is_within_45_to_60_seconds(self):
        # Measured: Part 28 (141 words) runs 57.8 s at the configured voice speed.
        per_word = 57.8 / 141
        for record in EPISODES[27:]:
            natural = len(record['narration'].split()) * per_word
            fitted = min(natural, CFG['max_seconds'])
            self.assertGreaterEqual(fitted, CFG['min_seconds'], record['part'])


class Captions(unittest.TestCase):
    class W:
        def __init__(self, word, start, end):
            self.word, self.start, self.end = word, start, end

    def test_alignment_keeps_every_script_word_in_order(self):
        script = "Ultron needs a stronger body, so he buys stolen Wakandan vibranium."
        heard = [self.W(w, i * 0.3, i * 0.3 + 0.25) for i, w in enumerate('Ultron needs a stronger body so he buys stolen what can then vibranium'.split())]
        words = render.align_words(script, heard, 4.2)
        self.assertEqual([w.word for w in words], script.split())
        self.assertTrue(all(a.end <= b.start + 1e-6 for a, b in zip(words, words[1:])))
        self.assertTrue(all(0 <= w.start < w.end <= 4.2 + 1e-6 for w in words))

    def test_alignment_survives_no_speech_recognition(self):
        script = 'The Mind Stone now has a living protector.'
        words = render.align_words(script, [], 3.0)
        self.assertEqual([w.word for w in words], script.split())
        self.assertAlmostEqual(words[-1].end, 3.0, places=3)

    def test_caption_file_has_title_card_and_one_line_per_word(self):
        script = 'Things you should know before watching Avengers Doomsday. Part 28. Ultron needs a stronger body.'
        words = render.align_words(script, [], 6.0)
        lines = render.caption_lines([words], 6.0, 28, 'The stolen vibranium')
        self.assertTrue(any('PART 28' in x for x in lines))
        self.assertTrue(any('THE STOLEN VIBRANIUM' in x.replace('\\N', ' ') for x in lines))
        self.assertEqual(sum(',Caption,' in x for x in lines), len(script.split()))

    def test_long_titles_wrap_to_three_lines_at_most(self):
        for record in EPISODES:
            size, rows = render.wrap_title(record['title'])
            self.assertLessEqual(len(rows), 3, record['title'])
            self.assertGreaterEqual(size, 44)

    def test_tempo_filter_chains_extreme_factors(self):
        self.assertEqual(render.tempo_filter(1.05), 'atempo=1.050000')
        self.assertEqual(render.tempo_filter(2.4).count('atempo'), 2)


if __name__ == '__main__':
    unittest.main()
