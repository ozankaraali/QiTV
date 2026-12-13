"""2.17.8: a real word the Turkish spelling model doubts is listened to again.

The Turkish model writes what it hears: where the sound is unclear it writes a word that does
not fit ("mutsuz" for *mutlu*, "birbirinden" for *birbirine*). The second reading (2.17.5,
services.captions.parakeet_reading) reads a word nobody has again; a wrong word that is a real
word passes it. The owner, 2026-12-13: could the spelling model "fix the rereading issues, like
wrong words ... from the context it can catch words correct".

It cannot write the word: it knows what fits, not what was said. Measured that day on what the
pipeline wrote where the text is known (six TV recordings, 13 hours of read speech): taking the
best common word one letter away where the line read better with it changed right words as
often as it put wrong ones right. But it can say where to listen: at a real word it doubted,
the Turkish model wrote something else on a second listening for 54-59 % of the wrong words
and 7-14 % of the right ones.

So, when a line is written (`Doubt.fix`):

- the spelling model (BERTurk, services.captions.de_da) scores each word where it stands: its
  pieces masked one at a time, read between the line before and the words that follow as far
  as they are known (the next line, or what the writer has read past this one). A word in
  lower case, of letters only, that the word list has, with a score under SCORE is doubted. A
  capitalised word is left: names are rare to the model and unsteady to the ear, and were
  what a second listening damaged. A word the list lacks has had its second reading;
- the sound from AROUND_S before the first doubted word to as long after the last is read once
  more with LEAD_S of silence before it, which makes the Turkish model decide again;
- where that reading has another common word in a doubted word's place, between words both
  readings have (the line's, and those around it), and the line reads better with it by more
  than MARGIN, that word is written.

The sound decides the word; the spelling model only says where to listen and whether the
answer fits.

Measured as built (2026-12-13, each recording whole through the worker): 13 h of read speech,
1,973 words doubted (four in ten really wrong), 1,614 listenings, another common word heard
for 265, 173 written: 137 the word that was said, 13 another wrong word, 5 right words changed,
18 in lines wrong around them. Six TV recordings (41 min): 176 listenings, 10 written: 5 right,
1 another wrong word, 1 right word changed, 3 in lines wrong around them. In real time on TV
0.06 s of processor time more for each second of sound (0.21-0.24 s in all; 2.16.7's Moonshine
with its language model took 0.36-0.39 s), a listening every 12 s. SCORE only trades
listenings for words put right (about 4 for each 100 listenings from -14 to -8, the damage the
same); MARGIN 5 for 3 halved the right words changed for 4 % fewer put right.

No Qt, no model of its own: the spelling model's tokenizer and scorer, the word list, and a
`listen(lo, hi)` the worker gives (the run's sound read again by the Turkish reader).
"""

from __future__ import annotations

from array import array
from collections import deque
from difflib import SequenceMatcher
import logging
import os
import time
from typing import Any, Callable, Optional, Sequence

from services.captions import de_da
from services.captions.known_words import KnownWords, fold

logger = logging.getLogger(__name__)

RATE = 16000
SCORE = -10.0  # a word with a lower score where it stands is doubted
MARGIN = 5.0  # the line reads better with the second listening's word by more than this
AROUND_S = 2.0  # the sound read again: from this long before the doubted words to after
LEAD_S = 0.6  # the silence before it (parakeet_reading.AGAIN_LEADS_S: the longer one)
LONGEST_S = 12.0  # one listening reads no more sound: past it, the most doubted word's only
SPAN_S = 0.15  # a word heard this far outside the line's time may still be the line's
AFTER = 12  # the words after the line read with it
STRETCH = 3  # the words of the line one differing stretch may cover
KEEP_S = 40.0  # the run's sound kept for a second listening
GAP_S = 0.05  # two blocks of sound this far apart are not one stretch
SCORE_S = 0.15  # what scoring a line takes, until it is measured
LISTEN_S = 0.8  # and a listening with its check
SWITCH = "QITV_TURKISH_LISTEN_AGAIN"

# (pieces, places) -> the log-probability of the piece at each place, that place alone masked
Each = Callable[[Sequence[int], Sequence[int]], list[float]]
# (from, to on the timeline) -> the words read again there, (text, start, end) on the timeline;
# None when that sound is not here
Listen = Callable[[float, float], Optional[list[tuple[str, float, float]]]]


def plain(word: str) -> bool:
    """A written word the rule may doubt: letters only, none of them a capital."""
    core = de_da.edges(word)[1]
    return core.isalpha() and not any(char.isupper() for char in core)


def dressed(old: str, new: str) -> str:
    """`new` with the marks `old` has around it (the line's own commas and full stops stay)."""
    head, _core, tail = de_da.edges(old)
    return head + de_da.edges(new)[1] + tail


def spans(words: Sequence[str], first: float, end: float) -> list[tuple[float, float]]:
    """About when each word of a line said from `first` to `end` is said: by its letters."""
    letters = [max(1, len(fold(word))) for word in words]
    total, done, out = sum(letters), 0, []
    for weight in letters:
        lo = first + (end - first) * done / total
        done += weight
        out.append((lo, first + (end - first) * done / total))
    return out


def proposals(
    words: Sequence[str], heard: Sequence[str], doubted: Sequence[int], known: KnownWords
) -> list[tuple[int, str]]:
    """What a second listening (`heard`: its words of the same sound) would put in the place
    of the doubted words of `words`: (which word, the word instead). The two are matched word
    by word (folded); where they differ by as many words on both sides, no more than STRETCH,
    with words they share on both sides of it (where both begin or both end there, on the
    other side), a doubted word gives way to the common word in its place. Only the doubted
    word: writing the whole stretch as heard put no more words right and changed more right
    ones (measured, 2026-12-13)."""
    first = [fold(word) for word in words]
    second = [fold(word) for word in heard]
    codes = SequenceMatcher(None, first, second, autojunk=False).get_opcodes()
    found: list[tuple[int, str]] = []
    for n, (tag, i1, i2, j1, j2) in enumerate(codes):
        if tag != "replace" or i2 - i1 != j2 - j1 or i2 - i1 > STRETCH:
            continue
        before = n > 0 and codes[n - 1][0] == "equal"
        after = n + 1 < len(codes) and codes[n + 1][0] == "equal"
        at_start = i1 == 0 and j1 == 0
        at_end = i2 == len(first) and j2 == len(second)
        if not (before or after) or not (before or at_start) or not (after or at_end):
            continue
        for k in range(i2 - i1):
            at, new = i1 + k, heard[j1 + k]
            said = second[j1 + k]
            if at in doubted and said.isalpha() and said != first[at] and known.common(new):
                found.append((at, dressed(words[at], new)))
    return found


class Sound:
    """The run's latest sound as it was placed on the timeline: `between(lo, hi)` gives a
    stretch of it. One thread's (the writer's)."""

    def __init__(self, keep_s: float = KEEP_S) -> None:
        self._blocks: deque[tuple[float, array]] = deque()
        self._keep = keep_s
        self._seconds = 0.0

    @classmethod
    def of(cls, at: float, samples: array) -> Sound:
        sound = cls(float("inf"))
        sound.add(at, samples)
        return sound

    def add(self, at: float, samples: array) -> None:
        self._blocks.append((at, samples))
        self._seconds += len(samples) / RATE
        while len(self._blocks) > 1:
            oldest = len(self._blocks[0][1]) / RATE
            if self._seconds - oldest < self._keep:
                break
            self._blocks.popleft()
            self._seconds -= oldest

    def between(self, lo: float, hi: float) -> Optional[tuple[float, array]]:
        """The sound from `lo` to `hi` as far as it is here: (where it begins, the samples);
        None with less than a quarter of a second of it, or when it is not one stretch."""
        out = array("f")
        begin: Optional[float] = None
        reach = 0.0
        for at, samples in self._blocks:
            stop = at + len(samples) / RATE
            if stop <= lo or at >= hi:
                continue
            if begin is not None and abs(at - reach) > GAP_S:
                return None
            a = max(0, round((lo - at) * RATE))
            b = min(len(samples), round((hi - at) * RATE))
            if begin is None:
                begin = at + a / RATE
            out.extend(samples[a:b])
            reach = stop
        if begin is None or len(out) < RATE // 4:
            return None
        return begin, out


class Doubt:
    """Scores a line's words and has the doubted ones listened to again.

    `looked` lines were scored, `doubted` words were under SCORE, `listened` second listenings
    were made and `replaced` words written from them; `seconds` is what all of it took.
    `score_s` and `listen_s` are what a scoring and a listening have taken so far, which `fix`
    leaves room for before `until`."""

    def __init__(
        self,
        tokenizer: Any,
        each: Each,
        known: KnownWords,
        score: float = SCORE,
        margin: float = MARGIN,
    ) -> None:
        self._tokenizer = tokenizer
        self._each = each
        self._known = known
        self.score = score
        self.margin = margin
        self.looked = 0
        self.doubted = 0
        self.listened = 0
        self.replaced = 0
        self.seconds = 0.0
        self.score_s = SCORE_S
        self.listen_s = LISTEN_S

    def candidate(self, word: str) -> bool:
        """A written word that may be doubted: plain, and one the word list has."""
        return plain(word) and not self._known.doubtful(word)

    def _around(
        self, before: Sequence[str], words: Sequence[str], after: Sequence[str]
    ) -> tuple[list[str], list[str]]:
        """The words read with a line: the first of those after it (no more than AFTER) and
        the last of the line before, as many as fit beside `words` (half the room each, and
        what one leaves is the other's)."""
        room = de_da.LONGEST - len(self._tokenizer.line(words)[0])
        sizes_after = [len(self._tokenizer.ids(word)) for word in after[:AFTER]]
        sizes_before = [len(self._tokenizer.ids(word)) for word in reversed(before)]

        def fits(sizes: list[int], most: int) -> int:
            used = count = 0
            for size in sizes:
                if used + size > most:
                    break
                used, count = used + size, count + 1
            return count

        n_before = fits(
            sizes_before, max(0, room - sum(sizes_after[: fits(sizes_after, room // 2)]))
        )
        n_after = fits(sizes_after, max(0, room - sum(sizes_before[:n_before])))
        return list(before[len(before) - n_before :]), list(after[:n_after])

    def _read(
        self,
        words: Sequence[str],
        lead: Sequence[str],
        tail: Sequence[str] = (),
        only: Optional[Sequence[int]] = None,
    ) -> Optional[list[float]]:
        """Each word's score (the sum of its pieces', each masked in turn) read after `lead`
        and before `tail`; with `only`, those words' alone (the others 0). None for a line
        too long."""
        pieces, owner = self._tokenizer.line([*lead, *words, *tail])
        if len(pieces) > de_da.LONGEST:
            return None
        first, last = len(lead), len(lead) + len(words)
        wanted = None if only is None else {first + index for index in only}
        places = [
            place
            for place, word in enumerate(owner)
            if first <= word < last and (wanted is None or word in wanted)
        ]
        scores = [0.0] * len(words)
        for place, got in zip(places, self._each(pieces, places)):
            scores[owner[place] - first] += got
        return scores

    def fix(
        self,
        text: str,
        first: float,
        end: float,
        listen: Listen,
        until: Optional[float] = None,
        before: str = "",
        after: str = "",
    ) -> str:
        """`text` (a line said from `first` to `end` on the timeline) with each doubted word a
        second listening hears otherwise, and that reads better so, written as heard; as it is
        when nothing changes. `before` is the line said just before it, `after` the words that
        follow it as far as they are known. Each step is taken only while it would be done by
        `until` (time.monotonic), at what one has taken."""
        words = text.split()
        may = [index for index, word in enumerate(words) if self.candidate(word)]
        if not may or len(words) < 2 or end <= first:
            return text
        if until is not None and time.monotonic() + self.score_s >= until:
            return text
        started = time.perf_counter()
        try:
            lead, tail = self._around(before.split(), words, after.split())
            scores = self._read(words, lead, tail, may)
            took = time.perf_counter() - started
            self.score_s = 0.8 * self.score_s + 0.2 * took
            if scores is None:
                return text
            self.looked += 1
            picked = [index for index in may if scores[index] < self.score]
            if not picked:
                return text
            self.doubted += len(picked)
            if until is not None and time.monotonic() + self.listen_s >= until:
                return text
            once = time.perf_counter()
            try:
                return self._listened(words, lead, tail, scores, picked, first, end, listen) or text
            finally:
                took = time.perf_counter() - once
                self.listen_s = 0.8 * self.listen_s + 0.2 * took
        finally:
            self.seconds += time.perf_counter() - started

    def _listened(
        self,
        words: list[str],
        lead: Sequence[str],
        tail: Sequence[str],
        scores: Sequence[float],
        picked: list[int],
        first: float,
        end: float,
        listen: Listen,
    ) -> str:
        """The line after a second listening at its doubted words, "" when it stays."""
        places = spans(words, first, end)
        lo, hi = places[picked[0]][0] - AROUND_S, places[picked[-1]][1] + AROUND_S
        if hi - lo > LONGEST_S:
            picked = [min(picked, key=lambda index: scores[index])]
            lo, hi = places[picked[0]][0] - AROUND_S, places[picked[0]][1] + AROUND_S
        again = listen(lo, hi)
        if again is None:
            return ""
        self.listened += 1
        found = self._heard_instead(words, lead, tail, picked, first, end, again)
        if not found:
            return ""
        whole = self._read(words, lead, tail)
        if whole is None:
            return ""
        base, changed = sum(whole), False
        for index, new in found:
            other = [*words[:index], new, *words[index + 1 :]]
            got = self._read(other, lead, tail)
            if got is None:
                continue
            better = sum(got) - base
            logger.debug(
                "AI captions: listened again: %r for %r %s (by %.1f)",
                new,
                words[index],
                "is written" if better > self.margin else "stays unwritten",
                better,
            )
            if better > self.margin:
                words, base, changed = other, sum(got), True
                self.replaced += 1
        return " ".join(words) if changed else ""

    def _heard_instead(
        self,
        words: Sequence[str],
        lead: Sequence[str],
        tail: Sequence[str],
        picked: Sequence[int],
        first: float,
        end: float,
        again: Sequence[tuple[str, float, float]],
    ) -> list[tuple[int, str]]:
        """What a listening (`again`: its words and their times) has in the place of the line's
        doubted words (`proposals`). The words around the line hold it where the listening
        heard them too: a word of the line before, heard a moment late, is not the line's
        first word ("ve materyalde" heard for "... ve" / "materyal de ..." made "materyal" a
        "ve" when only the times said what was the line's). Where it heard nothing before the
        line, or nothing is known after it, the line's own edge holds it: what was heard
        outside its time is left out there."""
        lo, hi = first - SPAN_S, end + SPAN_S
        middles = [(word, (start + stop) / 2) for word, start, stop in again]
        before = list(lead) if any(middle < lo for _word, middle in middles) else []
        after = list(tail) if any(middle > hi for _word, middle in middles) else []
        heard = [
            word for word, middle in middles if (before or middle >= lo) and (after or middle <= hi)
        ]
        shift = len(before)
        found = proposals(
            [*before, *words, *after], heard, [shift + index for index in picked], self._known
        )
        return [(index - shift, new) for index, new in found]


def switched_off() -> bool:
    return os.environ.get(SWITCH, "").strip().lower() in ("off", "0", "no", "false")
