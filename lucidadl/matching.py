"""Decide which search result is the recording a query asked for.

Search results often rank covers, karaoke, tribute and sped-up uploads above the real
track, and sometimes put a same-titled song by another artist first. Every caller
(interactive search, the TUI picker, single downloads and playlist resolution) goes
through :func:`rank` / :func:`choose`, which grade each candidate:

* ``HIGH``   - the requested artist is the primary credit, the title matches exactly
  (ignoring punctuation and neutral metadata such as ``feat.``/``Remastered``), no
  alternate-version markers and no duration conflict. Only HIGH is auto-downloaded.
* ``MEDIUM`` - plausible but uncertain (no artist in the query, title differs a little,
  suspicious album, duration off). Shown for manual confirmation, never auto-picked.
* ``LOW``    - wrong artist, requested artist only a secondary credit, title mismatch,
  an unrequested cover/karaoke/remix/... version, or a gross duration conflict.

Automatic selection never falls back to "the best of a bad lot": with no HIGH result,
or two different HIGH results that cannot be told apart, nothing is chosen."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

HIGH, MEDIUM, LOW = "high", "medium", "low"
_CONF_ORDER = {HIGH: 2, MEDIUM: 1, LOW: 0}

# Two HIGH candidates closer than this are ambiguous unless they are the same recording.
AMBIGUITY_MARGIN = 0.25
# Same title + credits + durations within this many seconds = the same recording.
SAME_RECORDING_SECONDS = 2.0

# Artist roles.
PRIMARY = "primary"          # requested artist is the first credit (or a reordered collab)
SECONDARY = "secondary"      # requested artist credited, but not first -> a cover / feature
PARTIAL = "partial"          # some shared words only -> not identity
CONTEXT = "context"          # no artist field; name found in the free-text row context
NONE = "none"                # requested artist absent
UNREQUESTED = "unrequested"  # the query names no artist

# Title match levels.
EXACT = "exact"
EXTRA = "extra"              # same core title plus unexplained bracketed info
REORDERED = "reordered"      # same words, different order
PARTIAL_TITLE = "partial"
WEAK = "weak"


# --- normalisation -----------------------------------------------------------

def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _norm(text: str) -> str:
    """Lowercase, accent-free, punctuation-free, single-spaced text."""
    text = _fold(text).replace("&", " and ").replace("+", " and ")
    text = re.sub(r"['’`´]", "", text)            # don't -> dont, not "don t"
    text = re.sub(r"[^\w\s]|_", " ", text)
    return " ".join(text.split())


def _tokens(text: str) -> List[str]:
    return _norm(text).split()


def _artist_key(name: str) -> str:
    """Compact identity key: 'The Weeknd' == 'Weeknd', 'JAY-Z' == 'Jay Z'."""
    toks = _tokens(name)
    if len(toks) > 1 and toks[0] == "the":
        toks = toks[1:]
    return "".join(toks)


def _artist_token_forms(name: str) -> List[List[str]]:
    toks = _tokens(name)
    forms = [toks] if toks else []
    if len(toks) > 1 and toks[0] == "the":
        forms.append(toks[1:])
    return forms


def _contains_seq(haystack: Sequence[str], needle: Sequence[str]) -> bool:
    n = len(needle)
    return n > 0 and any(list(haystack[i:i + n]) == list(needle)
                         for i in range(len(haystack) - n + 1))


# --- credits -----------------------------------------------------------------

# Never split on "&" / "and": "Simon & Garfunkel" is one artist.
_CREDIT_SPLIT = re.compile(
    r"\s*(?:,|;|/|\s(?:feat\.?|ft\.?|featuring|x|vs\.?|with)\s)\s*", re.I)


def _split_credits(text: str) -> List[str]:
    return [p.strip() for p in _CREDIT_SPLIT.split(text or "") if p and p.strip()]


def _primary_artist(text: str) -> str:
    """First credited artist, without splitting names containing ``&``."""
    parts = _split_credits(text)
    return parts[0] if parts else ""


def candidate_credits(item: Dict[str, Any]) -> List[str]:
    """The candidate's artist credits, first = primary. Prefers the structured list."""
    names = item.get("artists")
    if isinstance(names, list):
        out = [n.get("name", "") if isinstance(n, dict) else str(n) for n in names]
        out = [n.strip() for n in out if n and n.strip()]
        if out:
            return out
    return _split_credits(item.get("artist") or "")


# --- query -------------------------------------------------------------------

_SEPARATOR = re.compile(r"\s+[-–—]\s+")


@dataclass(frozen=True)
class Query:
    raw: str
    artist: str      # "" when the query names no artist
    title: str
    explicit: bool   # written as "Artist - Title"


def parse_query(query: str) -> Query:
    query = (query or "").strip()
    m = _SEPARATOR.search(query)
    if m:
        return Query(query, query[:m.start()].strip(), query[m.end():].strip(), True)
    return Query(query, "", query, False)


def _infer_split(query: Query, items: Sequence[Dict[str, Any]]) -> Optional[Query]:
    """For "Artist Title" (no separator), find a candidate credit that is a prefix or
    suffix of the query whose remaining words are that candidate's title. The
    title check keeps "Love Story" from being read as artist "Love" + title "Story"."""
    qt = _tokens(query.raw)
    # A result titled exactly like the whole query means this is a title-only search.
    if any(_tokens(_split_title(it.get("title", ""))[0]) == qt for it in items):
        return None
    votes: Dict[Tuple[str, str], int] = {}
    shown: Dict[Tuple[str, str], str] = {}
    order: List[Tuple[str, str]] = []
    for item in items:
        cand_title = _tokens(_split_title(item.get("title", ""))[0])
        full_title = item.get("title", "")
        for credit in candidate_credits(item):
            for at in _artist_token_forms(credit):
                n = len(at)
                if not 0 < n < len(qt):
                    continue
                if qt[:n] == at:
                    rest = qt[n:]
                elif qt[-n:] == at:
                    rest = qt[:-n]
                    if rest and rest[-1] == "by" and len(rest) > 1:
                        rest = rest[:-1]
                else:
                    continue
                # The rest must be this result's title, optionally plus its bracketed
                # qualifier ("romantic homicide live" = "Romantic Homicide (Live)").
                if not rest or (sorted(rest) != sorted(cand_title)
                                and _title_match(" ".join(rest), full_title)[0] != EXACT):
                    continue
                key = (" ".join(at), " ".join(rest))
                if key not in votes:
                    order.append(key)
                    shown[key] = credit
                votes[key] = votes.get(key, 0) + 1
    if not votes:
        return _infer_split_from_text(query, items)
    best = max(order, key=lambda k: votes[k])   # ties -> first seen (search order)
    return Query(query.raw, shown[best], best[1], False)


def _infer_split_from_text(query: Query, items: Sequence[Dict[str, Any]]) -> Optional[Query]:
    """Fallback when no result credits a prefix/suffix of the query: a search that
    returned only covers still names the artist in their text ("MCP Performs The
    Weeknd: Starboy", "Starboy (Originally Performed By The Weeknd)"). Accept a split
    only when the remaining words are exactly some result's core title AND the artist
    words appear in a result's title or album. This only ever ADDS an artist
    requirement, so it can make matching stricter, never looser."""
    qt = _tokens(query.raw)
    titles = {tuple(sorted(_tokens(_split_title(it.get("title", ""))[0]))) for it in items}
    texts = [_tokens(it.get("title", "")) + ["|"] + _tokens(it.get("album") or "")
             for it in items]
    best: Optional[Tuple[int, int, str, str]] = None
    for n in range(1, len(qt)):
        title_first = qt[:n]
        if len(title_first) > 1 and title_first[-1] == "by":       # "Title by Artist"
            title_first = title_first[:-1]
        for artist, rest in ((qt[:n], qt[n:]), (qt[n:], title_first)):
            if tuple(sorted(rest)) not in titles:
                continue
            forms = [artist] + ([artist[1:]] if len(artist) > 1 and artist[0] == "the" else [])
            hits = sum(1 for text in texts if any(_contains_seq(text, f) for f in forms))
            if hits and (best is None or (hits, len(artist)) > best[:2]):
                best = (hits, len(artist), " ".join(artist), " ".join(rest))
    if best is None:
        return None
    return Query(query.raw, best[2], best[3], False)


def resolve_query(query: str, items: Sequence[Dict[str, Any]]) -> Query:
    """Interpret the query against the result set: "Artist - Title", "Title - Artist"
    (only when that reading finds the artist and the normal one does not), and
    "Artist Title" without a separator."""
    q = parse_query(query)
    if q.explicit:
        def found(qq: Query) -> bool:
            return any(_artist_role(qq.artist, it) in (PRIMARY, SECONDARY) for it in items)
        if not found(q):
            swapped = Query(q.raw, q.title, q.artist, True)
            if found(swapped):
                return swapped
        return q
    return _infer_split(q, items) or q


# --- artist ------------------------------------------------------------------

def _artist_role(requested: str, item: Dict[str, Any]) -> str:
    if not _tokens(requested):
        return UNREQUESTED
    credits = candidate_credits(item)
    if not credits:
        # Older responses only expose free text: accept the name as a phrase, not a word.
        # Never let a track inherit identity from its album ("MCP Performs The
        # Weeknd"): drop the album text from the context before looking.
        context = item.get("context") or ""
        album = item.get("album") or ""
        if album:
            context = context.replace(album, " ")
        ctx = _tokens(context)
        primary = _primary_artist(requested)
        return CONTEXT if any(_contains_seq(ctx, f) for f in _artist_token_forms(primary)) \
            else NONE

    head = re.split(r"\s(?:feat\.?|ft\.?|featuring)\s", requested, maxsplit=1, flags=re.I)[0]
    parts = _split_credits(head) or [head]
    wanted = {_artist_key(head), _artist_key(parts[0])}
    if len(parts) > 1:                                   # "Tyler, The Creator"
        wanted.add(_artist_key(parts[0] + " " + parts[1]))
    all_requested = {_artist_key(p) for p in parts} | wanted
    keys = [_artist_key(c) for c in credits]
    joined = _artist_key(item.get("artist") or "")

    # "Calvin Harris & Dua Lipa" vs credits [Calvin Harris, Dua Lipa]: accept the
    # split only when every &-piece is credited, so "Simon & Garfunkel" never
    # degrades to "Simon".
    amp = [p for p in re.split(r"\s+(?:&|and)\s+", parts[0], flags=re.I) if p.strip()]
    if len(amp) > 1 and all(_artist_key(p) in keys for p in amp):
        wanted.add(_artist_key(amp[0]))
        all_requested |= {_artist_key(p) for p in amp}

    if keys[0] in wanted or (len(credits) == 1 and joined in wanted):
        return PRIMARY
    if keys[0] in all_requested and wanted & set(keys):
        return PRIMARY                                   # same collab, other order
    if wanted & set(keys[1:]):
        return SECONDARY
    req = set(_tokens(parts[0])) - {"the"}
    got = set(_tokens(credits[0])) - {"the"}
    if req and len(req & got) / len(req) >= 0.5:
        return PARTIAL
    return NONE


# --- title -------------------------------------------------------------------

_BRACKETS = re.compile(r"\(([^()]*)\)|\[([^\[\]]*)\]|\{([^{}]*)\}")
_FEAT_TAIL = re.compile(r"\s(?:feat\.?|ft\.?|featuring)\s.*$", re.I)

# Words that describe a release, not a different recording.
_NEUTRAL_WORDS = {
    "remaster", "remastered", "remasterd", "explicit", "clean", "censored", "single",
    "album", "version", "radio", "edit", "original", "mix", "mono", "stereo", "deluxe",
    "edition", "expanded", "anniversary", "bonus", "track", "digital", "lp", "ep",
    "official", "audio", "hd", "hq", "taylors", "from", "the", "soundtrack", "ost",
    "and", "of", "theme", "motion", "picture", "music", "video", "main", "title",
}
_NEUTRAL_LEAD = re.compile(r"^(?:feat|ft|featuring|with|from|prod|produced)\b")


def _split_title(title: str) -> Tuple[str, List[str]]:
    """Split a title into its core and its bracketed / dash-suffix / feat. segments."""
    segments: List[str] = []

    def keep(m: "re.Match[str]") -> str:
        segments.append(next(g for g in m.groups() if g is not None))
        return " "

    rest = title or ""
    for _ in range(3):                                   # nested brackets
        new = _BRACKETS.sub(keep, rest)
        if new == rest:
            break
        rest = new
    m = _SEPARATOR.search(rest)
    if m:
        segments.append(rest[m.end():])
        rest = rest[:m.start()]
    m = _FEAT_TAIL.search(rest)
    if m:
        segments.append(m.group(0))
        rest = rest[:m.start()]
    return rest.strip(), [s.strip() for s in segments if s.strip()]


def _segment_is_neutral(segment: str) -> bool:
    toks = _tokens(segment)
    if not toks or _NEUTRAL_LEAD.match(" ".join(toks)):
        return True
    return all(t in _NEUTRAL_WORDS or t.isdigit() for t in toks)


def _title_match(requested: str, candidate: str) -> Tuple[str, float, List[str]]:
    """Return (level, points, unexplained candidate segments)."""
    if _norm(requested) and _norm(requested) == _norm(candidate):
        return EXACT, 4.0, []
    req_core, req_segs = _split_title(requested)
    cand_core, cand_segs = _split_title(candidate)
    rq, cq = _tokens(req_core), _tokens(cand_core)
    cand_all = set(_tokens(candidate))
    # Requested qualifiers such as "(Remix)" or "Pt. 2" must be present in the candidate.
    req_extra = [t for s in req_segs if not _segment_is_neutral(s) for t in _tokens(s)]
    missing_extra = [t for t in req_extra if t not in cand_all]
    extras = [s for s in cand_segs if not _segment_is_neutral(s)
              and not set(_tokens(s)) - _NEUTRAL_WORDS <= set(req_extra) | set(rq)]
    if not rq:
        return WEAK, 0.0, extras
    if rq == cq and not missing_extra:
        return (EXTRA, 3.0, extras) if extras else (EXACT, 4.0, [])
    if sorted(rq) == sorted(cq) and not missing_extra:
        return REORDERED, 2.5, extras
    # "Romantic Homicide live" vs "Romantic Homicide (Live Version)": the words typed
    # after the title are the candidate's bracketed qualifier.
    tail = rq[len(cq):]
    if cq and rq[:len(cq)] == cq and tail and not missing_extra:
        seg_words = [t for seg in cand_segs for t in _tokens(seg)]
        if set(tail) - _NEUTRAL_WORDS <= set(seg_words) and all(
                _segment_is_neutral(seg)
                or all(t in tail or t in _NEUTRAL_WORDS for t in _tokens(seg))
                for seg in cand_segs):
            return EXACT, 4.0, []
    rset, cset = set(rq + req_extra), set(cq) | (cand_all if req_extra else set())
    recall = len(rset & cset) / len(rset)
    precision = len(rset & set(cq)) / len(set(cq)) if cq else 0.0
    points = min(2.4, 3.0 * recall * max(precision, 0.2))
    return (PARTIAL_TITLE if recall >= 0.6 else WEAK), points, extras


# --- alternate-version markers ----------------------------------------------

# Unambiguous anywhere in a title: (pattern, label).
_HARD_MARKERS = [
    (r"karaoke", "karaoke version"),
    (r"originally performed|as performed by|made famous|made popular|in the style of"
     r"|as made famous|\bperforms\b", "cover / tribute"),
    (r"\btribute\b", "tribute recording"),
    (r"\bcover(?:ed)? (?:by|version)\b|\bcovers\b", "cover"),
    (r"\brenditions?\b|\blullaby\b|\bstring quartet\b|\bmusic box\b", "unofficial rendition"),
    (r"\bpiano (?:version|karaoke|cover|instrumental|tribute)\b", "piano version"),
    (r"\binstrumental\b|\bbacking track\b|\ba ?capp?ella\b|\bacc?app?ella\b",
     "instrumental / a cappella"),
    (r"\bremix(?:es|ed)?\b|\brmx\b|\bmash ?up\b|\bbootleg\b|\brework\b", "remix"),
    (r"\bnightcore\b|\bsped ?up\b|\bspeed ?up\b|\bslowed\b|\breverb\b|\b8d\b|\bdaycore\b",
     "sped up / slowed / nightcore"),
    (r"\bparody\b|\bworkout\b|\bfitness\b", "unofficial version"),
]
# Ambiguous words ("Cover Me", "Acoustic #3", "Live Forever"): a version marker only
# inside brackets / a dash suffix, or directly followed by "version".
_SOFT_MARKERS = [
    (r"\bcover\b", "cover"),
    (r"\blive\b", "live version"),
    (r"\bacoustic\b|\bunplugged\b", "acoustic version"),
    (r"\bpiano\b", "piano version"),
    (r"\bdemo\b", "demo version"),
    (r"\borchestral\b|\bsymphonic\b", "orchestral version"),
    (r"\bextended\b|\bvip\b|\bclub\b|\bdub\b", "extended / club version"),
    (r"(?<!original )(?<!radio )(?<!album )(?<!single )\bmix\b", "alternate mix"),
    (r"(?<!radio )(?<!single )(?<!album )\bedit\b", "edited version"),
]
_ARTIST_MARKERS = ("karaoke", "tribute", "covers", "lullaby", "nightcore", "8d",
                   "spedup", "slowed", "renditions", "pianotribute")


def _markers(text: str, query_norm: str, patterns) -> List[str]:
    out = []
    for pattern, label in patterns:
        if re.search(pattern, text) and not re.search(pattern, query_norm):
            if label not in out:
                out.append(label)
    return out


def _version_flags(item: Dict[str, Any], query: Query,
                   is_requested_artist: bool) -> Tuple[List[str], List[str]]:
    """Return (hard, soft) marker labels for markers the query did not ask for."""
    qn = _norm(query.raw)
    # "Oasis - Live Forever" asks for the song, not a live version: ambiguous words
    # count as requested only outside the requested title's core words.
    # Ambiguous words count as requested only beyond the candidate's own title words:
    # "Oasis - Live Forever" does not ask for "(Live at ...)", while
    # "d4vd - Romantic Homicide live" does ask for "(Live)".
    core_left = _tokens(_split_title(item.get("title", ""))[0])
    outside = []
    for token in _tokens(query.raw):
        if token in core_left:
            core_left.remove(token)
        else:
            outside.append(token)
    q_outside = " ".join(outside)
    title = item.get("title", "")
    hard = _markers(_norm(title), qn, _HARD_MARKERS)
    _, segments = _split_title(title)
    seg_text = " | ".join(_norm(s) for s in segments
                          if not _NEUTRAL_LEAD.match(_norm(s)))   # not "(feat. DJ Club)"
    for label in _markers(seg_text, q_outside, _SOFT_MARKERS):
        if label not in hard:
            hard.append(label)
    for pattern, label in _SOFT_MARKERS:                  # "Acoustic Version" in the core
        with_version = r"(?:" + pattern + r")\s+(?:version|ver|session|sessions)\b"
        if (re.search(with_version, _norm(title))
                and not re.search(pattern, q_outside) and label not in hard):
            hard.append(label)
    soft = []
    if not is_requested_artist:
        compact = "".join(_tokens(item.get("artist") or ""))
        if any(m in compact and m not in qn.replace(" ", "") for m in _ARTIST_MARKERS):
            hard.append("karaoke / tribute / cover act")
    album = item.get("album") or ""
    if album and _norm(album) != _norm(title):
        for label in _markers(_norm(album), qn, _HARD_MARKERS):
            if label not in hard:
                soft.append(f"album looks like a {label} release")
    return hard, soft


# --- duration ----------------------------------------------------------------

def duration_seconds(value: Any) -> Optional[float]:
    """Seconds from a number or 'm:ss' string; values above 3 hours are milliseconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r"\d+(?::\d{1,2}){1,2}", value):
            secs = 0
            for part in value.split(":"):
                secs = secs * 60 + int(part)
            return float(secs) or None
        try:
            value = float(value)
        except ValueError:
            return None
    try:
        secs = float(value)
    except (TypeError, ValueError):
        return None
    if secs <= 0:
        return None
    return secs / 1000.0 if secs > 3 * 3600 else secs


def format_duration(seconds: Optional[float]) -> str:
    if not seconds:
        return ""
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# --- evaluation --------------------------------------------------------------

@dataclass
class Match:
    item: Dict[str, Any]
    score: float
    confidence: str
    artist_role: str
    title_match: str
    warnings: List[str] = field(default_factory=list)
    duration_delta: Optional[float] = None

    @property
    def url(self) -> Optional[str]:
        return self.item.get("url")


_ARTIST_POINTS = {PRIMARY: 4.0, CONTEXT: 1.5, PARTIAL: 0.5, UNREQUESTED: 0.0,
                  SECONDARY: -2.0, NONE: -4.0}


def evaluate(query: Any, item: Dict[str, Any],
             expected_duration: Optional[float] = None) -> Match:
    """Grade one candidate. ``query`` is a raw string or a :class:`Query`."""
    q = query if isinstance(query, Query) else resolve_query(query, [item])
    warnings: List[str] = []
    low = False

    role = _artist_role(q.artist, item)
    score = _ARTIST_POINTS[role]
    shown_artist = item.get("artist") or ", ".join(candidate_credits(item)) or "?"
    if role == NONE:
        low = True
        warnings.append(f"different artist ({shown_artist})")
    elif role == SECONDARY:
        low = True
        warnings.append(f"{q.artist} is only a secondary credit — likely a cover")
    elif role == PARTIAL:                  # "Queen" vs "Queen Latifah": not identity
        low = True
        warnings.append(f"different artist, only shares a word ({shown_artist})")
    elif role == CONTEXT:
        warnings.append("artist not confirmed (no artist field)")
    elif role == UNREQUESTED:
        warnings.append("query names no artist — check the artist")

    level, points, extras = _title_match(q.title, item.get("title", ""))
    score += points
    hard, soft = _version_flags(item, q, role in (PRIMARY, CONTEXT))
    if level == WEAK:
        low = True
        warnings.append("title does not match")
    elif level == PARTIAL_TITLE:
        warnings.append("title only partly matches")
    elif level == REORDERED:
        warnings.append("title words in a different order")
    elif level == EXTRA and not hard:      # a remix/cover label already explains it
        warnings.append("extra title info: " + "; ".join(extras))
    _, segments = _split_title(item.get("title", ""))
    score -= 0.05 * sum(1 for s in segments if _segment_is_neutral(s))  # prefer plain

    if role not in (PRIMARY, UNREQUESTED) and q.artist:
        cand_title = _tokens(item.get("title", ""))
        if any(_contains_seq(cand_title, f) for f in _artist_token_forms(q.artist)):
            warnings.append(f"title mentions {q.artist} — likely a cover / tribute")

    if hard:
        low = True
        score -= 6.0 + 1.0 * (len(hard) - 1)
        warnings.extend(f"possible {label}" for label in hard)
    if soft:
        score -= 1.5 * len(soft)
        warnings.extend(soft)

    delta = None
    duration_off = False
    actual = duration_seconds(item.get("duration"))
    expected = duration_seconds(expected_duration)
    if actual and expected:
        delta = actual - expected
        gap = abs(delta)
        if gap <= 3:
            score += 0.5
        elif gap <= 10:
            pass
        elif gap <= max(30.0, 0.15 * expected):
            score -= 1.5
            duration_off = True
            warnings.append(f"duration differs by {int(round(gap))}s")
        else:
            score -= 4.0
            low = True
            warnings.append(f"duration differs by {int(round(gap))}s")

    if low:
        confidence = LOW
    elif (role == PRIMARY and level == EXACT and not soft and not duration_off):
        confidence = HIGH
    else:
        confidence = MEDIUM
    return Match(item, round(score, 3), confidence, role, level, warnings, delta)


def rank(query: str, items: Iterable[Dict[str, Any]],
         expected_duration: Optional[float] = None) -> List[Match]:
    """Grade every candidate, best first: confidence, then score, then search order."""
    items = [it for it in items if isinstance(it, dict)]
    q = resolve_query(query, items)
    graded = [evaluate(q, it, expected_duration) for it in items]
    return sorted(graded, key=strength, reverse=True)


def strength(match: Match) -> Tuple[int, float]:
    """Sort key: confidence first, score second."""
    return _CONF_ORDER[match.confidence], match.score


def _same_recording(a: Match, b: Match) -> bool:
    da, db = duration_seconds(a.item.get("duration")), duration_seconds(b.item.get("duration"))
    return (da is not None and db is not None and abs(da - db) <= SAME_RECORDING_SECONDS
            and _norm(a.item.get("title", "")) == _norm(b.item.get("title", ""))
            and [_artist_key(c) for c in candidate_credits(a.item)]
            == [_artist_key(c) for c in candidate_credits(b.item)])


def choose_from(ranked: Sequence[Match], margin: float = AMBIGUITY_MARGIN) -> Optional[Match]:
    """The automatic pick from an already ranked list: a HIGH match that is clearly
    better than every other HIGH match (or provably the same recording), else None."""
    high = [m for m in ranked if m.confidence == HIGH]
    if not high:
        return None
    best = high[0]
    for other in high[1:]:
        if best.score - other.score >= margin:
            break
        if other.url == best.url or _same_recording(best, other):
            continue
        return None                       # two different, equally good candidates
    return best


def choose(query: str, items: Iterable[Dict[str, Any]],
           expected_duration: Optional[float] = None,
           margin: float = AMBIGUITY_MARGIN) -> Optional[Match]:
    """Automatic selection used by downloads: HIGH confidence or nothing."""
    return choose_from(rank(query, items, expected_duration), margin)


# --- compatibility helpers ---------------------------------------------------

def score(query: str, item: Dict[str, Any]) -> float:
    return evaluate(query, item).score


def artist_matches(query: str, item: Dict[str, Any]) -> bool:
    """True when the requested artist is the candidate's primary credit (or the query
    names no artist). A secondary credit or a shared word is not enough."""
    q = parse_query(query)
    return _artist_role(q.artist, item) in (PRIMARY, CONTEXT, UNREQUESTED)


def pick_best(query: str, items: List[Dict[str, Any]],
              require_artist: bool = False, min_score: Optional[float] = None,
              min_margin: float = 0.0,
              expected_duration: Optional[float] = None) -> Optional[str]:
    """Backward-compatible wrapper. With ``min_score`` (automatic mode) this is
    :func:`choose`: HIGH confidence or ``None``. Without it, it only *orders*
    candidates (the historical behaviour, kept for callers that present a choice)."""
    if not items:
        return None
    if min_score is not None:
        best = choose(query, items, expected_duration, max(min_margin, AMBIGUITY_MARGIN))
        return best.url if best else None
    ranked = rank(query, items, expected_duration)
    if require_artist and parse_query(query).artist:
        ranked = [m for m in ranked if m.artist_role in (PRIMARY, CONTEXT)]
    return ranked[0].url if ranked else None


__all__ = [
    "HIGH", "MEDIUM", "LOW", "Match", "Query", "parse_query", "resolve_query",
    "evaluate", "rank", "strength", "choose", "choose_from", "duration_seconds",
    "format_duration",
    "candidate_credits", "artist_matches", "pick_best", "score",
]
