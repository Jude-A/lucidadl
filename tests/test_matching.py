"""Search-result matching: artist identity, title, version markers, duration and
confidence. Pure stdlib so it runs in the dependency-free release-checks job."""

import json
import os
import unittest

from lucidadl import matching as m
from lucidadl.api import _extract_search_results

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "amazon_the_weeknd_starboy.json")


def amazon_starboy():
    """The exact Amazon results from the bug report (captured from Lucida)."""
    with open(FIXTURE, encoding="utf-8") as f:
        return _extract_search_results(json.load(f))


def track(url, title, artists, album="", duration=None):
    return {"url": url, "title": title, "artists": list(artists),
            "artist": ", ".join(artists), "album": album, "duration": duration}


REAL = track("real", "Starboy", ["The Weeknd", "Daft Punk"], "Starboy", 230)
STARBOY_RESULTS = [
    track("dramatello", "The Weekend Starboy", ["Dramatello"], "The Weekend Starboy", 181),
    track("mcp", "MCP Performs The Weeknd: Starboy", ["Molotov Cocktail Piano"],
          "MCP Performs The Weeknd", 228),
    track("karaoke", "Starboy (Originally Performed By The Weeknd) (Piano Karaoke)",
          ["Sing2Piano"], "Piano Karaoke Hits", 232),
    track("hits", "Starboy (Made Famous by The Weeknd & Daft Punk)", ["Hits Selection"],
          "Hits 2016", 229),
    REAL,
]


def graded(query, items, **kw):
    return {r.url: r for r in m.rank(query, items, **kw)}


class StarboyTests(unittest.TestCase):
    def test_reported_query_picks_the_original_and_rejects_the_rest(self):
        results = graded("The Weeknd - Starboy", STARBOY_RESULTS)
        self.assertEqual(results["real"].confidence, m.HIGH)
        for url in ("dramatello", "mcp", "karaoke", "hits"):
            self.assertEqual(results[url].confidence, m.LOW, url)
        self.assertEqual(m.choose("The Weeknd - Starboy", STARBOY_RESULTS).url, "real")

    def test_only_bad_candidates_means_no_download(self):
        bad = [it for it in STARBOY_RESULTS if it is not REAL]
        self.assertIsNone(m.choose("The Weeknd - Starboy", bad))
        self.assertIsNone(m.pick_best("The Weeknd - Starboy", bad, min_score=0))

    def test_query_without_separator_and_reversed_query(self):
        for query in ("The Weeknd Starboy", "Starboy The Weeknd", "Starboy by The Weeknd",
                      "Starboy - The Weeknd", "the weeknd - starboy"):
            best = m.choose(query, STARBOY_RESULTS)
            self.assertIsNotNone(best, query)
            self.assertEqual(best.url, "real", query)
            self.assertEqual(graded(query, STARBOY_RESULTS)["dramatello"].confidence, m.LOW)

    def test_search_order_does_not_matter(self):
        self.assertEqual(m.rank("The Weeknd - Starboy", STARBOY_RESULTS)[0].url, "real")
        self.assertEqual(
            m.rank("The Weeknd - Starboy", list(reversed(STARBOY_RESULTS)))[0].url, "real")


class ArtistTests(unittest.TestCase):
    def test_correct_artist_beats_wrong_artist_with_identical_title(self):
        items = [track("wrong", "Otherside", ["Macklemore"]),
                 track("right", "Otherside", ["Red Hot Chili Peppers"])]
        results = graded("Red Hot Chili Peppers - Otherside", items)
        self.assertEqual(results["wrong"].confidence, m.LOW)
        self.assertEqual(m.choose("Red Hot Chili Peppers - Otherside", items).url, "right")

    def test_secondary_credit_is_rejected(self):
        cover = track("cover", "Under The Bridge", ["Rhythms Del Mundo", "Red Hot Chili Peppers"])
        result = m.evaluate("Red Hot Chili Peppers - Under the Bridge", cover)
        self.assertEqual(result.artist_role, m.SECONDARY)
        self.assertEqual(result.confidence, m.LOW)
        # Featured artist searched as if primary: the main artist's track is not theirs.
        self.assertEqual(m.evaluate("Daft Punk - Starboy", REAL).confidence, m.LOW)

    def test_shared_word_is_not_artist_identity(self):
        latifah = track("ql", "Bohemian Rhapsody", ["Queen Latifah"])
        self.assertEqual(m.evaluate("Queen - Bohemian Rhapsody", latifah).confidence, m.LOW)
        self.assertFalse(m.artist_matches("Queen - Bohemian Rhapsody", latifah))
        weekend = track("w", "Starboy", ["The Weekend"])
        self.assertEqual(m.evaluate("The Weeknd - Starboy", weekend).confidence, m.LOW)

    def test_collaborations_and_featured_artists(self):
        one_kiss = track("ok", "One Kiss (with Dua Lipa)", ["Calvin Harris", "Dua Lipa"])
        for query in ("Calvin Harris & Dua Lipa - One Kiss", "Calvin Harris, Dua Lipa - One Kiss",
                      "Dua Lipa, Calvin Harris - One Kiss",
                      "Calvin Harris feat. Dua Lipa - One Kiss", "Calvin Harris - One Kiss"):
            self.assertEqual(m.evaluate(query, one_kiss).confidence, m.HIGH, query)

    def test_ampersand_names_are_not_split(self):
        items = [track("ps", "The Sound of Silence", ["Paul Simon"]),
                 track("sg", "The Sound of Silence", ["Simon & Garfunkel"])]
        self.assertEqual(m.choose("Simon & Garfunkel - The Sound of Silence", items).url, "sg")
        self.assertEqual(m.choose("Simon and Garfunkel - The Sound of Silence", items).url, "sg")
        self.assertIsNone(m.choose("Simon - The Sound of Silence", items[1:]))

    def test_name_spelling_variants_and_comma_names(self):
        self.assertEqual(m.evaluate("Beyonce - Halo", track("b", "Halo", ["Beyoncé"])).confidence,
                         m.HIGH)
        self.assertEqual(m.evaluate("Weeknd - Starboy", REAL).confidence, m.HIGH)
        self.assertEqual(m.evaluate("Jay Z - 99 Problems",
                                    track("j", "99 Problems", ["JAY-Z"])).confidence, m.HIGH)
        tyler = track("t", "EARFQUAKE", ["Tyler, The Creator"])
        self.assertEqual(m.evaluate("Tyler, The Creator - EARFQUAKE", tyler).confidence, m.HIGH)

    def test_title_only_query_is_never_automatic(self):
        results = graded("Starboy", STARBOY_RESULTS)
        self.assertEqual(results["real"].confidence, m.MEDIUM)
        self.assertEqual(results["karaoke"].confidence, m.LOW)
        self.assertIsNone(m.choose("Starboy", STARBOY_RESULTS))

    def test_title_words_are_not_mistaken_for_an_artist(self):
        items = [track("ts", "Love Story", ["Taylor Swift"]),
                 track("love", "Story of Love", ["Love"])]
        self.assertNotEqual(graded("Love Story", items)["ts"].confidence, m.LOW)
        self.assertEqual(m.choose("Taylor Swift Love Story", items).url, "ts")


class TitleTests(unittest.TestCase):
    def test_punctuation_case_and_neutral_metadata(self):
        artist = ["Arctic Monkeys"]
        for title in ("Do I Wanna Know", "DO I WANNA KNOW?", "Do I Wanna Know? - Remastered 2013",
                      "Do I Wanna Know? (Explicit)", "Do I Wanna Know? [Album Version]"):
            result = m.evaluate("Arctic Monkeys - Do I Wanna Know?", track("x", title, artist))
            self.assertEqual(result.confidence, m.HIGH, title)

    def test_plain_title_preferred_over_neutral_edition(self):
        items = [track("rem", "Starboy (Remastered)", ["The Weeknd"]),
                 track("plain", "Starboy", ["The Weeknd"])]
        self.assertEqual(m.rank("The Weeknd - Starboy", items)[0].url, "plain")

    def test_parenthesised_part_of_the_real_title(self):
        stones = track("s", "(I Can't Get No) Satisfaction - Mono Version", ["The Rolling Stones"])
        self.assertEqual(
            m.evaluate("The Rolling Stones - (I Can't Get No) Satisfaction", stones).confidence,
            m.HIGH)

    def test_word_order_and_extra_words_need_confirmation(self):
        artist = ["Artist"]
        self.assertEqual(m.evaluate("Artist - Blue Sky", track("x", "Sky Blue", artist)).confidence,
                         m.MEDIUM)
        self.assertEqual(
            m.evaluate("Artist - Blue Sky", track("x", "Blue Sky Part 2", artist)).confidence,
            m.MEDIUM)
        self.assertEqual(
            m.evaluate("Artist - Blue Sky", track("x", "Completely Different", artist)).confidence,
            m.LOW)

    def test_similar_title_cannot_compensate_for_wrong_artist(self):
        result = m.evaluate("The Weeknd - Starboy", track("x", "Starboy", ["Someone Else"]))
        self.assertEqual(result.confidence, m.LOW)


class VersionTests(unittest.TestCase):
    ARTIST = ["Red Hot Chili Peppers"]

    def test_unrequested_alternate_versions_are_rejected(self):
        titles = ["Otherside (Moonbeam Remix)", "Otherside - Sped Up", "Otherside (Slowed + Reverb)",
                  "Otherside (Nightcore)", "Otherside (Instrumental)", "Otherside (Karaoke Version)",
                  "Otherside (Acoustic Version)", "Otherside - Piano Version",
                  "Otherside (Live at Slane Castle)", "Otherside (Club Mix)",
                  "Otherside (Cover)", "Otherside (Tribute to RHCP)", "Otherside (8D Audio)"]
        for title in titles:
            result = m.evaluate("Red Hot Chili Peppers - Otherside",
                                track("v", title, self.ARTIST))
            self.assertEqual(result.confidence, m.LOW, title)
            self.assertTrue(any("possible" in w for w in result.warnings), title)

    def test_original_recording_is_accepted(self):
        items = [track("rmx", "Otherside (Moonbeam Remix)", self.ARTIST),
                 track("sped", "Otherside - Sped Up", self.ARTIST),
                 track("orig", "Otherside", self.ARTIST, "Californication", 255)]
        self.assertEqual(m.choose("Red Hot Chili Peppers - Otherside", items).url, "orig")

    def test_requested_versions_are_allowed(self):
        remix = track("r", "Starboy (Kygo Remix)", ["The Weeknd", "Daft Punk", "Kygo"])
        self.assertEqual(m.evaluate("The Weeknd - Starboy (Kygo Remix)", remix).confidence, m.HIGH)
        sped = track("s", "Starboy - Sped Up", ["The Weeknd"])
        self.assertEqual(m.evaluate("The Weeknd - Starboy Sped Up", sped).confidence, m.HIGH)
        live = track("l", "Live Forever (Live)", ["Oasis"])
        self.assertNotEqual(m.evaluate("Oasis - Live Forever (Live)", live).confidence, m.LOW)

    def test_marker_words_inside_real_titles_are_not_rejected(self):
        cases = [("Bruce Springsteen - Cover Me", "Cover Me", "Bruce Springsteen"),
                 ("Oasis - Live Forever", "Live Forever", "Oasis"),
                 ("Goo Goo Dolls - Acoustic #3", "Acoustic #3", "The Goo Goo Dolls"),
                 ("Tenacious D - Tribute", "Tribute", "Tenacious D"),
                 ("Daft Punk - One More Time", "One More Time (Radio Edit)", "Daft Punk"),
                 ("Avicii - Levels", "Levels (Original Mix)", "Avicii"),
                 ("Calvin Harris - Feel So Close", "Feel So Close - Radio Edit", "Calvin Harris")]
        for query, title, artist in cases:
            self.assertEqual(m.evaluate(query, track("x", title, [artist])).confidence, m.HIGH,
                             query)

    def test_live_title_word_does_not_hide_a_live_version(self):
        live = track("l", "Live Forever (Live at Knebworth)", ["Oasis"])
        self.assertEqual(m.evaluate("Oasis - Live Forever", live).confidence, m.LOW)

    def test_karaoke_act_and_suspicious_album(self):
        act = track("k", "Starboy", ["Karaoke Hits Band"])
        self.assertEqual(m.evaluate("Starboy", act).confidence, m.LOW)
        on_comp = track("c", "Starboy", ["The Weeknd"], album="Starboy (Karaoke Collection)")
        result = m.evaluate("The Weeknd - Starboy", on_comp)
        self.assertEqual(result.confidence, m.MEDIUM)


class RequestedLiveVersionTests(unittest.TestCase):
    """`d4vd - Romantic Homicide live`: Amazon lists "(Live)", Qobuz "(Live Version)"."""

    STUDIO = track("studio", "Romantic Homicide", ["d4vd"], "Romantic Homicide", 133)
    AMAZON_LIVE = track("live", "Romantic Homicide (Live)", ["d4vd"],
                        "Romantic Homicide (Live Version)", 242)
    QOBUZ_LIVE = track("livever", "Romantic Homicide (Live Version)", ["d4vd"],
                       "Romantic Homicide (Live Version)", 241)
    KARAOKE = track("k", "Romantic Homicide (made popular by d4vd) [karaoke version]",
                    ["Party Tyme"], "Karaoke", 135)

    def test_live_typed_after_the_title_selects_the_live_version(self):
        for query in ("d4vd - Romantic Homicide live", "d4vd Romantic Homicide live",
                      "d4vd - Romantic Homicide (Live)", "d4vd - Romantic Homicide Live Version"):
            for live in (self.AMAZON_LIVE, self.QOBUZ_LIVE):
                items = [self.STUDIO, live, self.KARAOKE]
                self.assertEqual(m.choose(query, items).url, live["url"], (query, live["title"]))
            self.assertEqual(m.evaluate(query, self.KARAOKE).confidence, m.LOW, query)

    def test_plain_title_still_prefers_the_studio_recording(self):
        items = [self.AMAZON_LIVE, self.QOBUZ_LIVE, self.STUDIO]
        self.assertEqual(m.choose("d4vd - Romantic Homicide", items).url, "studio")
        for live in (self.AMAZON_LIVE, self.QOBUZ_LIVE):
            self.assertEqual(m.evaluate("d4vd - Romantic Homicide", live).confidence, m.LOW)

    def test_marker_word_that_is_part_of_the_title_is_not_a_request(self):
        live = track("l", "Live Forever (Live at Knebworth)", ["Oasis"])
        self.assertEqual(m.evaluate("Oasis - Live Forever", live).confidence, m.LOW)
        self.assertEqual(m.evaluate("Goo Goo Dolls - Acoustic #3",
                                    track("a", "Acoustic #3", ["The Goo Goo Dolls"])).confidence,
                         m.HIGH)
        self.assertEqual(m.evaluate("Goo Goo Dolls - Acoustic #3",
                                    track("a", "Acoustic #3 (Acoustic Version)",
                                          ["The Goo Goo Dolls"])).confidence, m.LOW)


class DurationTests(unittest.TestCase):
    def test_missing_duration_does_not_break_matching(self):
        item = track("x", "Starboy", ["The Weeknd"])
        result = m.evaluate("The Weeknd - Starboy", item, expected_duration=230)
        self.assertEqual(result.confidence, m.HIGH)
        self.assertIsNone(result.duration_delta)
        self.assertEqual(m.evaluate("The Weeknd - Starboy", dict(REAL, duration=None)).confidence,
                         m.HIGH)

    def test_duration_difference_lowers_confidence(self):
        def conf(seconds):
            return m.evaluate("The Weeknd - Starboy", dict(REAL, duration=seconds),
                              expected_duration=230).confidence
        self.assertEqual(conf(232), m.HIGH)      # within a few seconds
        self.assertEqual(conf(238), m.HIGH)      # small mastering differences
        self.assertEqual(conf(252), m.MEDIUM)    # noticeably different
        self.assertEqual(conf(330), m.LOW)       # a different recording

    def test_duration_breaks_ties_but_does_not_prove_authenticity(self):
        items = [dict(REAL, url="long", duration=300), dict(REAL, url="close", duration=231)]
        self.assertEqual(m.choose("The Weeknd - Starboy", items, expected_duration=230).url,
                         "close")
        cover = track("c", "Starboy", ["Someone Else"], duration=230)
        self.assertEqual(m.evaluate("The Weeknd - Starboy", cover, expected_duration=230).confidence,
                         m.LOW)

    def test_duration_parsing(self):
        self.assertEqual(m.duration_seconds(230), 230)
        self.assertEqual(m.duration_seconds(230000), 230)        # milliseconds
        self.assertEqual(m.duration_seconds("3:50"), 230)
        self.assertIsNone(m.duration_seconds(None))
        self.assertIsNone(m.duration_seconds("n/a"))
        self.assertEqual(m.format_duration(230), "3:50")
        self.assertEqual(m.format_duration(None), "")


class AmbiguityTests(unittest.TestCase):
    def test_indistinguishable_candidates_are_not_downloaded(self):
        items = [track("a", "Song", ["Artist"]), track("b", "Song", ["Artist"])]
        self.assertIsNone(m.choose("Artist - Song", items))
        self.assertIsNone(m.pick_best("Artist - Song", items, min_score=5.5, min_margin=0.25))

    def test_same_recording_on_two_releases_is_not_ambiguous(self):
        items = [track("album", "Starboy", ["The Weeknd", "Daft Punk"], "Starboy", 230),
                 track("single", "Starboy", ["The Weeknd", "Daft Punk"], "Starboy", 231)]
        self.assertEqual(m.choose("The Weeknd - Starboy", items).url, "album")

    def test_medium_results_are_never_chosen(self):
        items = [track("x", "Starboy (Bonus Extra Thing)", ["The Weeknd"])]
        self.assertEqual(m.rank("The Weeknd - Starboy", items)[0].confidence, m.MEDIUM)
        self.assertIsNone(m.choose("The Weeknd - Starboy", items))

    def test_context_only_results_need_confirmation(self):
        item = {"url": "c", "title": "Starboy", "context": "Starboy The Weeknd Starboy"}
        result = m.evaluate("The Weeknd - Starboy", item)
        self.assertEqual(result.confidence, m.MEDIUM)


class AmazonStarboyRegressionTests(unittest.TestCase):
    """`the weeknd starboy` on Amazon returned only covers and karaoke (no recording by
    The Weeknd). Nothing may be recommended or chosen."""

    QUERIES = ("the weeknd starboy", "The Weeknd - Starboy", "Starboy The Weeknd")

    def setUp(self):
        self.res = amazon_starboy()
        self.items = self.res["tracks"] + self.res["albums"]

    def test_fixture_is_the_reported_result_set(self):
        titles = {it["title"] for it in self.items}
        for title in ("The Weekend Starboy", "MCP Performs The Weeknd: Starboy",
                      "Starboy (Originally Performed By The Weeknd) (Piano Karaoke)",
                      "Starboy (Made Famous by The Weeknd & Daft Punk)"):
            self.assertIn(title, titles)
        self.assertFalse(any("Weeknd" in it["artist"] for it in self.items))
        self.assertTrue(all(it["duration"] for it in self.res["tracks"]))

    def test_every_result_is_rejected(self):
        for query in self.QUERIES:
            for bucket in ("tracks", "albums"):
                for r in m.rank(query, self.res[bucket]):
                    self.assertEqual(r.confidence, m.LOW, (query, r.item["title"]))
                self.assertIsNone(m.choose(query, self.res[bucket]), query)

    def test_artist_is_read_from_the_query_even_without_a_credit(self):
        q = m.resolve_query("the weeknd starboy", self.items)
        self.assertEqual((q.artist, q.title), ("the weeknd", "starboy"))

    def test_rejection_reasons_name_the_real_problem(self):
        by_key = {(r.item["title"], r.item["artist"]): r
                  for r in m.rank("the weeknd starboy", self.res["tracks"])}
        dramatello = by_key[("The Weekend Starboy", "Dramatello")]
        self.assertIn("different artist (Dramatello)", dramatello.warnings)
        piano = by_key[("Starboy", "Molotov Cocktail Piano")]
        self.assertEqual(piano.artist_role, m.NONE)
        self.assertTrue(any("cover / tribute" in w for w in piano.warnings))
        other = by_key[("Six Feet Under", "Molotov Cocktail Piano")]
        self.assertEqual(other.title_match, m.WEAK)
        albums = {r.item["title"]: r for r in m.rank("the weeknd starboy", self.res["albums"])}
        karaoke = albums["Starboy (Originally Performed By The Weeknd) (Piano Karaoke)"]
        self.assertTrue(any("karaoke" in w for w in karaoke.warnings))

    def test_covers_album_tracks_do_not_inherit_the_album_title(self):
        for r in m.rank("the weeknd starboy", self.res["tracks"]):
            self.assertNotEqual(r.artist_role, m.PRIMARY)
        # Without an artist field the album text must not supply the artist either.
        bare = {"url": "u", "title": "Starboy", "album": "MCP Performs The Weeknd: Starboy",
                "context": "Starboy  MCP Performs The Weeknd: Starboy"}
        self.assertEqual(m.evaluate("The Weeknd - Starboy", bare).confidence, m.LOW)

    def test_the_original_wins_once_it_is_in_the_results(self):
        real = {"url": "real", "title": "Starboy", "artist": "The Weeknd, Daft Punk",
                "artists": ["The Weeknd", "Daft Punk"], "album": "Starboy", "duration": 230.0}
        for query in self.QUERIES:
            ranked = m.rank(query, self.res["tracks"] + [real])
            self.assertEqual(ranked[0].url, "real", query)
            self.assertEqual(m.choose(query, self.res["tracks"] + [real]).url, "real", query)
            self.assertEqual([r.confidence for r in ranked].count(m.HIGH), 1, query)


if __name__ == "__main__":
    unittest.main()
