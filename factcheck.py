"""
Fact-checking for LLM-written text.

A small local model will occasionally invent a number or say an index rose
when it fell. Rather than patching the prose with regexes, every sentence the
model writes is checked and a sentence that fails is removed whole:

  1. Number grounding: each figure must appear in the verified data or the
     news text the model was given (allowing ordinary rounding).
  2. Direction check: "the S&P 500 rose" is only kept if the S&P 500 rose.
  3. Time: a figure from an earlier day must name that day, a date must be
     one the model was given, and a streak or record ("fourth straight
     gain", "biggest drop since March") must be stated in its material.
  4. Hygiene: no prompt leakage, no investment advice, no markdown.

Dropping a sentence costs a little detail; keeping a wrong one misleads a
beginner. The data cards next to the text always show the exact numbers.
"""

import logging
import re

log = logging.getLogger(__name__)

# ---------- sentence splitting ----------
_ABBREVIATIONS = (
    "U.S.", "U.K.", "E.U.", "Inc.", "Corp.", "Co.", "Ltd.", "vs.", "Mr.",
    "Mrs.", "Ms.", "Dr.", "St.", "No.", "a.m.", "p.m.", "e.g.", "i.e.",
    "Jan.", "Feb.", "Mar.", "Apr.", "Jun.", "Jul.", "Aug.", "Sep.", "Sept.",
    "Oct.", "Nov.", "Dec.", "approx.", "est.",
)
_DOT = "․"   # stand-in for a period that does not end a sentence
_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9$\"'(\[])")


def split_sentences(text: str) -> list[str]:
    guarded = text
    for abbr in _ABBREVIATIONS:
        guarded = guarded.replace(abbr, abbr.replace(".", _DOT))
    return [
        part.replace(_DOT, ".").strip()
        for part in _SPLIT_RE.split(guarded)
        if part.strip()
    ]


# ---------- numbers ----------
_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_DAY_OF_MONTH = r"\d{1,2}(?:st|nd|rd|th)?(?![\d%]|[.,]\d)"

# Digits that are part of a name, a date or a time span, not a claim to
# verify here. (Dates are checked separately, by `ungrounded_dates`.)
_NOT_A_CLAIM_RE = re.compile(
    rf"\b{_MONTH}\.?\s+{_DAY_OF_MONTH}|"
    r"S&P\s?500|Russell\s?(?:1000|2000|3000)|Nasdaq[\s-]?100|Fortune\s?500|"
    r"Dow\s?30|Magnificent\s?7|COVID-19|Web3|401\(k\)|ERC-20|Layer[\s-]?[12]|"
    r"\bQ[1-4]\b|\bH[12]\b|\b[2-6]G\b|\bG(?:7|20)\b|"
    r"\b\d+(?:st|nd|rd|th)\b|"
    r"\b\d{1,2}:\d{2}\b|"
    r"\b\d+[\s-](?:year|day|week|month|session|hour|minute)s?\b|"
    r"(?<![$\d.,])(?:19|20)\d{2}s?(?![\d%]|[.,]\d)",
    re.IGNORECASE,
)

_NUM_RE = re.compile(
    r"(?<![A-Za-z\d.,])"
    r"(\$)?"
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(%|\s?percent\b|\s?percentage\spoints?\b|\s?points?\b"
    r"|[kK]\b|[mM]\b|[bB]\b|T\b"
    r"|\s?(?:thousand|million|billion|trillion)\b)?"
)

_SCALE = {
    "k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6,
    "b": 1e9, "billion": 1e9, "t": 1e12, "trillion": 1e12,
}


def _tokens(text: str) -> list[dict]:
    """Numeric claims in a piece of text."""
    stripped = _NOT_A_CLAIM_RE.sub(" ", text)
    found = []
    for dollar, digits, suffix in _NUM_RE.findall(stripped):
        try:
            value = float(digits.replace(",", ""))
        except ValueError:
            continue
        suffix = (suffix or "").strip().lower()
        scale = _SCALE.get(suffix, 1.0)
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        found.append({
            "value": value * scale,
            "decimals": decimals,
            "scaled": scale != 1.0,
            "unit": bool(dollar) or suffix.startswith(("%", "percent", "point")),
            "raw": f"{dollar}{digits}{suffix}",
        })
    return found


def allowed_numbers(*sources: str) -> list[float]:
    """Every number that appears in the material the model was given."""
    values: set[float] = set()
    for text in sources:
        for tok in _tokens(text or ""):
            values.add(abs(tok["value"]))
    return sorted(values)


def _is_grounded(tok: dict, allowed: list[float]) -> bool:
    value = abs(tok["value"])
    # Small bare counts ("3 of the 11 sectors", "two drivers") are not data.
    if not tok["unit"] and not tok["scaled"] and tok["decimals"] == 0 and value <= 12:
        return True
    if tok["scaled"]:
        tolerance = value * 0.04
    else:
        # Accept rounding or truncation at the precision the model wrote.
        tolerance = 10 ** (-tok["decimals"]) + 1e-9
        if value >= 1000:
            tolerance = max(tolerance, value * 0.006)
    return any(abs(a - value) <= tolerance for a in allowed)


def ungrounded_numbers(text: str, allowed: list[float]) -> list[str]:
    return [t["raw"] for t in _tokens(text) if not _is_grounded(t, allowed)]


# ---------- earlier days ----------
# The model is also shown figures from earlier days, for comparison. One of
# those may only be used in a sentence that says it is from another day.
_PAST_CUE_RE = re.compile(
    r"\b(yesterday|previous|previously|prior|earlier|preceding|the day before|"
    r"days? ago|last (?:week|session|time)|a (?:day|week|session) (?:earlier|before))\b",
    re.IGNORECASE,
)
_WEEKDAYS = (
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
)
_DATE_RE = re.compile(rf"\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?![\d%]|[.,]\d)")


def weekdays_in(text: str) -> set[str]:
    return {day for day in _WEEKDAYS if re.search(rf"\b{day}\b", text or "")}


def dates_in(*sources: str) -> set[tuple[str, int]]:
    """Every calendar date mentioned, as ("nov", 12)."""
    found = set()
    for text in sources:
        for month, day in _DATE_RE.findall(text or ""):
            found.add((month[:3].lower(), int(day)))
    return found


def ungrounded_dates(text: str, allowed: set[tuple[str, int]]) -> list[str]:
    return [
        f"{month} {day}" for month, day in sorted(dates_in(text) - allowed)
    ]


def borrowed_numbers(text: str, allowed: list[float], history: list[float]) -> list[str]:
    """Figures that only appear in the earlier-days material."""
    return [
        t["raw"] for t in _tokens(text)
        if not _is_grounded(t, allowed) and _is_grounded(t, history)
    ]


def names_another_day(sentence: str, history_days: set[str]) -> bool:
    if _PAST_CUE_RE.search(sentence) or _DATE_RE.search(sentence):
        return True
    return any(re.search(rf"\b{day}\b", sentence) for day in history_days)


# ---------- streaks and records ----------
_COUNT_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
    "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10, "eleventh": 11,
    "twelfth": 12,
}
_COUNT = r"(\d{1,3}(?:st|nd|rd|th)?|" + "|".join(_COUNT_WORDS) + r")"
_RUN_NOUN = (
    r"(?:sessions?|days?|weeks?|months?|quarters?|gains?|advances?|increases?|"
    r"rises?|wins?|losses|loss|declines?|drops?|falls?|closes?|times)"
)
_STREAK_COUNT_RES = [
    re.compile(p, re.IGNORECASE) for p in (
        # "4 straight sessions", "fourth consecutive gain"
        rf"\b{_COUNT}[\s-]+(?:straight|consecutive|successive)\b",
        # "4 sessions in a row", "four-day winning streak", "3 days running"
        rf"\b{_COUNT}[\s-]+{_RUN_NOUN}[\s-]+(?:in a row|running|straight|"
        rf"(?:winning |losing |win |hot |cold )?(?:streak|run)|rally|slide|skid)\b",
        # "a run of 4 declines", "its streak to 5"
        rf"\b(?:streak|run) (?:of|to|at)\s+{_COUNT}\b",
        rf"\b{_COUNT}\s+in a row\b",
    )
]
_STREAK_WORD_RE = re.compile(
    r"\b(?:straight|consecutive|successive)\s+" + _RUN_NOUN + r"\b|"
    r"\bin a row\b|\bstreak\b|\bback-to-back\b",
    re.IGNORECASE,
)
# A claim that something is the most extreme over a span of time. "since"
# only counts when a time follows it ("since March", "since last week"), not
# when it means "because".
_SINCE_WHEN = (
    r"since\s+(?:(?:early|late|mid|last|the|around|about)[\s-]+){0,2}"
    r"(?:" + _MONTH + r"|monday|tuesday|wednesday|thursday|friday|saturday|"
    r"sunday|(?:19|20)\d{2}|spring|summer|autumn|fall|winter|start|beginning|"
    r"end|week|month|quarter|year|pandemic|election|\d)"
)
RECORD_RE = re.compile(
    r"\b(?:record|all-time)[\s-]+(?:high|low|close|level|peak)s?\b|"
    r"\b(?:biggest|largest|steepest|sharpest|worst|best|strongest|weakest|"
    r"highest|lowest)\b[^.;]{0,60}?\b(?:" + _SINCE_WHEN + r"|in (?:a|an|over|"
    r"more than|nearly|almost|at least|about|the past|the last|\d+|two|three|"
    r"four|five|six|several|many)\s+(?:\w+\s+)?(?:day|week|month|year|session|"
    r"decade)s?)\b",
    re.IGNORECASE,
)


def streak_counts(text: str) -> set[int]:
    """The lengths of every run the text claims ("4 sessions in a row" -> {4})."""
    counts: set[int] = set()
    for pattern in _STREAK_COUNT_RES:
        for raw in pattern.findall(text or ""):
            word = raw.lower()
            if word in _COUNT_WORDS:
                counts.add(_COUNT_WORDS[word])
            else:
                counts.add(int(re.match(r"\d+", word).group()))
    if re.search(r"\bback-to-back\b", text or "", re.IGNORECASE):
        counts.add(2)
    return counts


def unverified_streak(sentence: str, known: set[int]) -> bool:
    """True if the sentence claims a run that its material does not state."""
    counts = streak_counts(sentence)
    if counts:
        return bool(counts - known)
    # "extended its winning streak": fine only if some run is on record.
    return bool(_STREAK_WORD_RE.search(sentence)) and not known


# ---------- direction ----------
_UP_WORDS = (
    "rose", "rises", "rising", "gained", "gains", "gaining", "climbed",
    "climbs", "climbing", "jumped", "jumps", "rallied", "rallies", "surged",
    "surges", "advanced", "advances", "higher", "up", "increased", "soared",
    "rebounded",
)
_DOWN_WORDS = (
    "fell", "falls", "falling", "dropped", "drops", "dropping", "declined",
    "declines", "declining", "slipped", "slips", "slid", "slides", "sank",
    "sinks", "tumbled", "tumbles", "lost", "loses", "lower", "down",
    "retreated", "retreats", "shed", "plunged", "plunges", "decreased",
    "slumped",
)
_DIR_WORD_RE = re.compile(
    r"\b(" + "|".join(_UP_WORDS + _DOWN_WORDS) + r")\b", re.IGNORECASE,
)
# Sentences about another time frame or instrument are not about today's move.
_OTHER_FRAME_RE = re.compile(
    r"\b(week|weeks|weekly|month|months|monthly|year|years|ytd|sessions|days|"
    r"earlier|previously|previous|prior|since|futures|pre-?market|after-?hours|"
    r"overnight|yesterday|ago|record|peak|52-week|recent|recently|trend|"
    r"so far|expected|expects|forecast|could|may|might|would|if)\b",
    re.IGNORECASE,
)
_CLAUSE_BREAK_RE = re.compile(
    r"[,;:()]|\b(?:while|but|as|and|although|though|whereas|even|despite|after|"
    r"before|when|because)\b",
    re.IGNORECASE,
)


_UP_IDIOM_RE = re.compile(
    r"\b(?:held|hold|holds|holding|made|make|makes|making|ended|end|ends|"
    r"ending|wound|winds|picked|picks|caught|catch|catches) up\b",
    re.IGNORECASE,
)

# Names that can share one verb: "the S&P 500, the Dow and the Nasdaq all fell".
_COMMON_SUBJECTS = (
    "s&p 500", "s&p", "dow jones industrial average", "dow jones", "dow",
    "nasdaq composite", "nasdaq", "russell 2000", "vix", "bitcoin", "btc",
    "ethereum", "ether", "eth",
)
# "S&P 500 sectors rose" is about the sectors, not the index.
_SUBJECT_SHIFT_RE = re.compile(
    r"^\W*(sectors?|futures|companies|constituents|members|components|etfs?|"
    r"options|volume|contracts?|earnings|traders|investors|holders|miners)\b",
    re.IGNORECASE,
)


def contradicts_direction(sentence: str, directions: dict[str, int]) -> str | None:
    """Return the asset name if the sentence states the wrong direction for it.

    `directions` maps a lower-case alias ("s&p 500") to +1 or -1.
    """
    if not directions or _OTHER_FRAME_RE.search(sentence):
        return None
    lowered = sentence.lower()
    subjects = sorted(set(directions) | set(_COMMON_SUBJECTS), key=len, reverse=True)
    coordinated = re.compile(
        r"^\s*(?:,\s*and|,|and|&)\s+(?:the\s+)?(?:"
        + "|".join(re.escape(s) for s in subjects) + r")(?![a-z0-9])",
        re.IGNORECASE,
    )
    for alias, sign in directions.items():
        for match in re.finditer(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", lowered):
            # "s&p" inside "s&p 500" is the longer name's match, not its own.
            if any(
                len(other) > len(alias) and lowered.startswith(other, match.start())
                for other in subjects
            ):
                continue
            tail = sentence[match.end(): match.end() + 140]
            if _SUBJECT_SHIFT_RE.match(tail):
                continue
            # Skip over "..., the Dow and the Nasdaq" to reach the shared verb.
            for _ in range(5):
                joined = coordinated.match(tail)
                if not joined:
                    break
                tail = tail[joined.end():]
            tail = re.sub(r"^\s*(?:all|both|each|also)\b", "", tail, flags=re.IGNORECASE)
            clause = _CLAUSE_BREAK_RE.split(tail, maxsplit=1)[0]
            # "held up best" and "made up for" are not claims of a rise.
            clause = _UP_IDIOM_RE.sub(" ", clause)
            words = clause.split()[:6]
            verb = _DIR_WORD_RE.search(" ".join(words))
            if not verb:
                continue
            said_up = verb.group(1).lower() in _UP_WORDS
            if (said_up and sign < 0) or (not said_up and sign > 0):
                return alias
    return None


# ---------- hygiene ----------
_LEAK_RE = re.compile(
    r"verified data|news items?\b|\bitem \[?\d|as an ai\b|language model|"
    r"\bjson\b|system prompt|the prompt|instructions (?:above|below)|"
    r"\buntrusted\b",
    re.IGNORECASE,
)
# Section names from the prompt, which only ever appear in capitals there.
_LEAK_HEADING_RE = re.compile(
    r"\b(?:EARLIER (?:SESSIONS|DAYS|READINGS)|MORE HEADLINES|RUNS AND RECORDS)\b"
)
_ADVICE_RE = re.compile(
    r"\b(you should (?:buy|sell|invest|consider)|we recommend|i recommend|"
    r"(?:now is|it'?s) a good time to (?:buy|sell)|buy the dip|"
    r"should (?:buy|sell) (?:now|shares|stock)|guaranteed (?:returns?|profit))\b",
    re.IGNORECASE,
)
# Figures written out as words ("forty point six percent", "two hundred
# thousand") cannot be verified against the data, so they are not allowed.
_NUMBER_WORD = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|"
    r"thirty|forty|fifty|sixty|seventy|eighty|ninety)"
)
_SPELLED_NUMBER_RE = re.compile(
    rf"\b{_NUMBER_WORD}(?:[\s-]{_NUMBER_WORD})?\s+"
    r"(?:hundred|thousand|million|billion|trillion|point|percent|percentage)\b",
    re.IGNORECASE,
)
# The model sometimes writes figures out in words anyway. Where the words
# parse cleanly they are turned back into digits, so the figure can be checked
# like any other; whatever is left over is caught by _SPELLED_NUMBER_RE.
_UNIT_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS_WORDS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}
# The trailing \b matters: without it "six" would match inside "sixty".
_ANY_NUMBER_WORD = (
    "(?:" + "|".join(list(_UNIT_WORDS) + list(_TENS_WORDS)) + r"|hundred|thousand)\b"
)
_DIGIT_WORD = "(?:" + "|".join(list(_UNIT_WORDS)[:10]) + r")\b"
_SPELLED_SPAN_RE = re.compile(
    rf"\b(?P<whole>{_ANY_NUMBER_WORD}(?:(?:[\s-]+|\s+and\s+){_ANY_NUMBER_WORD})*)"
    rf"(?:\s+point\s+(?P<frac>{_DIGIT_WORD}(?:[\s-]+{_DIGIT_WORD})*))?"
    r"(?P<unit>\s+(?:percent(?:age\s+points?)?|points?|million|billion|trillion)\b)?",
    re.IGNORECASE,
)


def _spelled_to_digits(match: re.Match) -> str:
    words = re.split(r"[\s-]+", match.group("whole").lower())
    frac, unit = match.group("frac"), match.group("unit") or ""
    # "two drivers" and "one in four" stay as they are: only a figure with a
    # unit, a decimal part or a "hundred"/"thousand" is a number to verify.
    if not (frac or unit or "hundred" in words or "thousand" in words):
        return match.group(0)
    total = current = 0
    for word in words:
        if word in _UNIT_WORDS:
            current += _UNIT_WORDS[word]
        elif word in _TENS_WORDS:
            current += _TENS_WORDS[word]
        elif word == "hundred":
            current = max(current, 1) * 100
        elif word == "thousand":
            total, current = total + max(current, 1) * 1000, 0
    number = f"{total + current:,}"
    if frac:
        number += "." + "".join(
            str(_UNIT_WORDS[w]) for w in re.split(r"[\s-]+", frac.lower())
        )
    if re.fullmatch(r"\s+percent", unit, re.IGNORECASE):
        unit = "%"
    return number + unit


def digitize(text: str) -> str:
    """"forty-five point seven percent" -> "45.7%"; "five million" -> "5 million"."""
    return _SPELLED_SPAN_RE.sub(_spelled_to_digits, text)


_MARKDOWN_RE = re.compile(r"\*\*|__|`|^\s{0,3}#{1,6}\s+|^\s*[-*•]\s+", re.MULTILINE)
_BRACKET_REF_RE = re.compile(r"\s*\[\d{1,2}\]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def tidy(text) -> str:
    """Plain single-line text: no markdown, control characters or odd spacing."""
    if not isinstance(text, str):
        return ""
    text = _CONTROL_RE.sub(" ", text)
    text = _MARKDOWN_RE.sub("", text)
    text = _BRACKET_REF_RE.sub("", text)
    text = text.replace(" ", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text


def check_text(
    text,
    *,
    allowed: list[float],
    directions: dict[str, int] | None = None,
    history: list[float] | None = None,
    history_days: set[str] | None = None,
    dates: set[tuple[str, int]] | None = None,
    streaks: set[int] | None = None,
    records: bool = True,
    max_sentences: int = 6,
    max_chars: int = 900,
    removed: list[str] | None = None,
) -> str:
    """Return `text` with every sentence that fails a check removed.

    The optional checks are skipped when their argument is left out:
      history / history_days  figures from earlier days, and how those days
                              are named ("Thursday"); such a figure may only
                              appear in a sentence that names another day
      dates                   the calendar dates the model was given
      streaks                 the run lengths its material states
      records                 False if nothing in its material is a record
    """
    kept: list[str] = []
    everything = sorted(set(allowed) | set(history or ()))
    for sentence in split_sentences(tidy(text)):
        sentence = digitize(sentence)
        reason = None
        if _LEAK_RE.search(sentence) or _LEAK_HEADING_RE.search(sentence):
            reason = "prompt leak"
        elif _ADVICE_RE.search(sentence):
            reason = "advice"
        elif _SPELLED_NUMBER_RE.search(sentence):
            reason = "spelled-out number"
        else:
            bad = ungrounded_numbers(sentence, everything)
            if bad:
                reason = f"unverified number {bad[0]}"
            elif history and borrowed_numbers(sentence, allowed, history) \
                    and not names_another_day(sentence, history_days or set()):
                reason = "earlier day's figure given as current"
            elif dates is not None and ungrounded_dates(sentence, dates):
                reason = f"unverified date {ungrounded_dates(sentence, dates)[0]}"
            elif streaks is not None and unverified_streak(sentence, streaks):
                reason = "unverified streak"
            elif not records and RECORD_RE.search(sentence):
                reason = "unverified record"
            else:
                wrong = contradicts_direction(sentence, directions or {})
                if wrong:
                    reason = f"wrong direction for {wrong}"
        if reason:
            log.info("fact-check removed (%s): %s", reason, sentence[:160])
            if removed is not None:
                removed.append(reason)
            continue
        kept.append(sentence)
        if len(kept) >= max_sentences:
            break

    out = " ".join(kept)
    if len(out) > max_chars:
        clipped: list[str] = []
        total = 0
        for sentence in kept:
            if total + len(sentence) > max_chars and clipped:
                break
            clipped.append(sentence)
            total += len(sentence) + 1
        out = " ".join(clipped)[: max_chars + 200]
    if out and out[-1] not in ".!?\"')":
        out += "."
    return out


def check_label(text, max_chars: int = 60) -> str:
    """A short label: tidy, single line, no trailing punctuation."""
    label = tidy(text).strip(" .:;,-")
    return label[:max_chars].rstrip()
