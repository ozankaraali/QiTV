# QiTV 2.17.8

QiTV 2.17.8 listens a second time where a Turkish caption has a word that does not fit its
sentence, and writes what it hears then where the sentence reads better with it: "Hepsi de bana
saldırı vardır" becomes "Hepsi de bana saygı vardır".

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## New in 2.17.8

### AI captions
- **A word that does not fit is listened to again.** The Turkish speech model writes what it
  hears. Where the sound is unclear it can write a real word that was not said: "saldırı" for
  *saygı*, "birbirinden" for *birbirine*, "içedir" for *içerir*. Since 2.17.5 a word nobody
  has is read a second time; a wrong word that is a real word passed that. Now the Turkish
  language model that came with 2.17.7 (BERTurk) reads each line, between the line before it
  and the words that follow, and marks the words that do not fit there. The speech model
  listens once more to the sound around a marked word, and where it hears another word in that
  place, and the line reads better with it, that word is written.
- **The sound decides the word.** The language model knows what fits, not what was said:
  letting it choose a better-fitting word that looks alike changed right words as often as it
  put wrong ones right (measured before this was built). So it only says where to listen and
  whether the answer fits. A capitalised word is never doubted (names are rare to the language
  model, and were what a second listening damaged), and a new word is taken only between words
  that both listenings have.
- **Measured** on what QiTV's own captions wrote where the right text is known, the recordings
  of 2.17.7's measure, each played whole through the captions' code. In 13 hours of read
  speech (59,000 words, 2,529 of them a wrong word in a right word's place) 173 words were
  replaced: 137 are now the word that was said, 13 are another wrong word, 5 were right before,
  and 18 stand in lines that were wrong around them. In six TV recordings (41 minutes, 3,035
  words, 190 such wrong words) 10 were replaced: 5 are now right, 1 is another wrong word, 1
  was right before ("düştü" became "güçlü"), and 3 stand in lines that were wrong around them.
- **In real time,** as the app plays, the same TV recordings gave 10 replaced words: read
  against the reference, 7 are now right, 2 are another wrong word and 1 was right before. The
  app itself, run from source on a test channel of Turkish speech for 162 s, listened again 14
  times and replaced 1 word; 1 of its 47 lines was late (2.17.7 had 2 of 41 late there).
- **Most wrong words stay.** About 5 % of those wrong words are put right in the read speech,
  under 3 % on the TV recordings. Four in ten of the words the language model doubts are
  really wrong, but on the second listening the speech model writes another word for only one
  in seven: mostly it hears the same thing twice.
- **What it costs.** Two eight-minute TV recordings were played in real time through three
  builds at once on an Apple M3 Pro. Processor time per second of sound: 0.36 and 0.39 s for
  2.16.7, which wrote Turkish with Moonshine and its language model; 0.15 and 0.17 s for
  2.17.7; 0.21 and 0.24 s for 2.17.8. So listening again adds 0.06 s of processor time to
  each second of sound, two fifths more than 2.17.7, and Turkish captions take three fifths
  of what they took with Moonshine. A line is scored once (0.08 to 0.10 s there, on two
  threads) and its doubted words are listened to in one go (about 0.23 s): about one line in
  three on TV, once every 12 s of sound.
- **A line is never late for it, and nothing new is downloaded.** A line is scored and
  listened to again only while that is done 0.6 s before the line is due, which leaves 2.17.7's
  "de/da" reading its time; a line whose time is up is shown as first written. In the
  real-time runs as many lines were late as with 2.17.7 (1 in each recording). It runs on the
  spelling model of 2.17.7, so it starts once that model is here.
  `QITV_TURKISH_LISTEN_AGAIN=off` switches it off. The log's line for each run of captions
  tells how often it listened again and how many words it replaced; the detailed log names
  each word.

## Not checked
- The packaged apps, and Windows and Linux: it was run from source on a Mac.
- Real time with nothing else running, for four of the six TV recordings: they were played
  while the machine was busy with other runs, and many lines were late there. A late line is
  not listened to again, so a quiet machine may replace more words than the 10 counted.
