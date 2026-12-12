# QiTV 2.17.5

QiTV 2.17.5 makes the Turkish AI captions write fewer words that are no words: a word nobody
uses is read a second time.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.17.5

### AI captions
- **Fewer made-up words in Turkish captions.** The Turkish model (since 2.17.0) writes what it
  hears piece by piece and has no dictionary: now and then it wrote a word nobody has
  ("niyedi" for *neydi*, "avkado", "şoker" for *joker*). QiTV now
  looks each written word up in a list of Turkish word forms. The sound around a word that is
  not on it is read again, shifted by a little silence, and when that reading has a common word
  in its place, that word is written. Every other word stays as the first reading wrote it.
- **The list comes with QiTV** (3.9 MB; nothing more is downloaded and nothing leaves the
  computer): the 2.6 million word forms that the Turkish subtitles of OpenSubtitles v2024 (the
  OPUS collection) have twice or more. Only one of the 948 thousand forms they have ten times
  or more takes a word's place. The file holds no subtitle text; `THIRD-PARTY-NOTICES.md`
  credits its source.
- **Measured** with QiTV's own caption code on six recordings, 41 minutes (two dramas, studio
  talk, an elderly speaker, a quiz show, commercials), a larger speech model as the referee: 28
  words were replaced. The referee has the new word in 12 of those places, the old one in 1
  (a name written as two words that it writes as one), neither in 15. On the three recordings
  the rules were not tuned on: 15 replaced, 10 as the referee has them. Words that are not on
  the list fell from 79 to 51; most of the rest are names, and words that no second reading
  had differently. The share of words that differ from the referee's stayed or fell a little
  on each recording (11.6 → 11.6 %, 21.5 → 21.5 %, 44.5 → 44.5 %, 29.4 → 29.2 %, 55.9 →
  55.0 %, 24.2 → 23.1 %).
- **Lines come as timely as before.** In real time (6 s segments, the picture 10 s behind
  live) on four of the recordings, 25 minutes: no line came after its words had ended, with the
  second reading or without, and lines showed as soon after their first word (the median within
  0.02 s of before on each). The 117 second readings took 16 s of the 25 minutes.
- **What it does not do.** Where the speech is unclear the second reading guesses too: it
  writes a real word, not always the one that was said ("Çünkü" where the referee heard
  *şükür ki*). A wrong word that is a word ("yüzünden" for *yüzüne*) is not noticed. A language
  model in the model's own decoding was measured as well (in NeMo): at no weight did it lower
  the errors, since it put a more frequent word in a right word's place more often than it
  repaired one, so it is not used.
- **Not checked:** in the app on a live channel, and in the packaged apps themselves. The
  measurements ran the caption process's code on recorded sound, on a Mac. The list is in the
  three build specs (a test checks each), and a small program packaged the same two ways (one
  folder, one file) found and loaded it from the process it started, on a Mac. Without the
  list the captions work as in 2.17.4, and the log says so.
- `QITV_TURKISH_SECOND_READING=off` in the environment turns the second reading off.
