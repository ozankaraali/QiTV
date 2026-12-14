# QiTV 2.17.10

QiTV 2.17.10 gives the Turkish speech model a second writer that spells what the model heard,
and shows short Turkish sentences that follow each other as one caption.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## New in 2.17.10

### AI captions
- **A second writer for Turkish.** The Turkish speech model hears well and writes with a small
  memory of what it wrote and no grammar, so now and then it writes a word nobody has, or a
  "mi" or "de" on the wrong side of a space. A second writer was trained on the same model's
  hearing, which stays as it is: an attention decoder (66 million weights) that reads the
  frames the model's encoder makes of the sound and writes in Turkish and English pieces. With
  it, QiTV reads each stretch of sound once; the model's own writer gives the words and their
  times, and where the two writers differ by a little, the decoder's spelling is written.
- **It respells, it does not rewrite.** The decoder is free to write anything, and on TV it
  does at times: in 41 minutes of recordings it went round in a loop once and wrote 28 words
  nobody said. The model's own writer cannot: each of its pieces is tied to a moment of the
  sound. So a stretch where the two differ is the decoder's only when it is short (three of the
  model's words at most, and about as many of the decoder's); a longer one stays as the model
  heard it, and a reading in which the decoder repeats itself is left as it was.
- **Measured.** On seven Turkish test lists together 9.71 % of the words are wrong with it and
  10.91 % without, and 612 written words are no Turkish words where 920 were. In the captions'
  own code on six TV recordings (41 minutes, another speech model, Whisper large-v3, as the
  referee) 25.8 % of the referee's words differ with it and 26.5 % without. By ear: 200
  stretches of those recordings where this and 2.16.7's captions wrote different words were
  listened to without knowing which was which; this was right in 64, 2.16.7 in 37, both in 4,
  neither in 85. Of the 520 words typed as really said there this has 57 %, 2.17.9 56 %,
  2.16.7 47 % and the referee 58 %. So on TV the decoder's own part is small: it spells better,
  it does not hear better.
- **What it costs.** 82 MB more to download with the Turkish model, which the question's size
  counts. No more processor time: QiTV now runs the model's graphs itself and the encoder,
  four fifths of the work, is read once for both writers (in real time on an Apple M3 Pro 0.18
  to 0.22 s of processor time per second of sound, 0.19 to 0.23 s before), and the median line
  came within 0.05 s of when it did before.
- **For an install that already has the Turkish model** the decoder comes unasked, once,
  while Turkish captions run and nothing else downloads, and is read the next time captions
  start. Without it, or when it does not load, the model writes as in 2.17.9.
  `QITV_TURKISH_DECODER=off` switches it off. The log says at each start of captions whether
  the decoder writes, and for each run how many readings it wrote.
- **How it was made** is in the model's repository on Hugging Face (`onnx/attention` in
  `qitv-asr-tr-parakeet`): its files, how to run it, how it was trained, what was tried and
  left out.
- **Short sentences that follow each other show as one caption.** The captions join a short
  line to the one before it when it starts within 0.3 s of that line's end and the two fit two
  rows. The Turkish model's lines each started 0.3 s before their first word, which after a
  short pause is before the end of the line before, so the captions took them for no lines to
  join: each sentence took the one before it off the screen. Now a line that follows closely
  starts where the line before ended. Six minutes of a drama recording were played in real
  time through the captions' code and their lines put together by the captions' joining rule:

  | | captions | median length | on screen (median) | under 1.2 s | two sentences or more |
  |---|---|---|---|---|---|
  | 2.17.9 | 147 | 23 characters | 1.9 s | 31 | 4 % |
  | 2.17.10 | 81 | 51 characters | 3.9 s | 1 | 56 % |
  | 2.16.7 (Moonshine) | 78 | 44 characters | 4.2 s | 5 | 47 % |

  No line came late (12 did with 2.16.7, whose lines had no word times of their own).
- **The rest of a sentence is not left alone.** A sentence too long for one line is cut in
  two; its rest, often one word, joins the line before whenever the captions still can, also
  when that line is about to show. Two rows hold about 112 characters at their smallest size,
  at every size of the window (the text grows with it), so lines are put together up to 105
  characters, not 84 as the writer assumed at first.

## Not checked
- The packaged apps, and Windows and Linux: it was run from source on a Mac. How much two rows
  hold was measured with the Mac's caption font and, on the Mac, with a wide font in its place
  (nothing under 100 characters failed to fit there); where a font holds less than 105, a line
  moved to join the one before shows alone and up to 0.3 s after its first word.
- The decoder's download from the Hub by the running app. The app's downloader fetched
  stand-in files from a local server in the tests (with the Turkish model, alone for an install
  from before, and with one file missing). On a copy of a Mac's real model folder, with the
  network closed, it ran the unasked update, checked the five decoder files there against the
  pinned checksums and fetched nothing; the pinned addresses answer with the pinned sizes and
  checksums.
- Slow computers: the processor time was measured on one Mac.
