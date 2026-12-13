# QiTV 2.17.7

QiTV 2.17.7 writes a Turkish "de" or "da" apart where it was said as a word of its own
("kahve de eklendi", which came as "kahvede eklendi"). A small Turkish language model, which
comes with the Turkish speech model, reads the sentence to tell.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## New in 2.17.7

### AI captions
- **A "de/da" that was said as a word is written apart.** In Turkish the word *de/da* (too,
  also: "Ahmet de geliyor") is written apart and the ending *-de/-da* (at, in: "kalemim
  Ahmet'te") on its word. Said, the two sound alike, and the Turkish speech model writes what
  it hears: now and then the word came out as the ending. Which one was said takes reading the
  sentence, so a language model now reads it: BERTurk, a Turkish model of the Bavarian State
  Library's digital library team, run on your computer like the speech model. Where a line
  reads better with "de/da" apart, it is written apart.
- **It is careful.** A wrong split is the same kind of mistake, so most words are never looked
  at: 8,266 forms that are nearly always the ending ("evde", "üzerinde", "sonrasında") are
  kept as they are, and so is every word with an apostrophe ("Sivas'ta"). The others, about one
  word in 170, are read twice, the line alone and the line after the one said before it, and
  are written apart only where both readings say so clearly. A separate "de/da" is never
  attached.
- **Measured** on what QiTV's own captions wrote where the right answer is known: six TV
  recordings and 13 hours of read speech with its text, 62,000 words. The speech model had
  attached a said "de/da" 13 times among the words that are looked at; 7 are now written apart
  (1 of 3 on the TV recordings, 6 of 10 in the read speech). Of the 322 looked-at words that
  were right, none was split. About half of these mistakes stay: "Kimseye de muhtaçta" and
  "belgedeki usulsüzlükte tespit edildi" are still written so.
- **It comes by itself.** The model is a download of 130 MB beside the Turkish speech model,
  whose own download is 647 MB: together 777 MB the first time. With the Turkish model already
  here, it comes in the background the next time Turkish captions run, without a question, and
  captions run meanwhile. If it does not come, only the log says so and lines stay as the
  speech model writes them.
- **What it costs while Turkish captions run:** some 330 MB of memory and, for a word it looks
  at, 0.14 s on an Apple M3 Pro. A line is never late for it: a word is read only while that is
  done 0.3 s before the line is due, and a line whose time is up is shown as written.
  `QITV_TURKISH_DE_DA=off` switches it off. The log's line for each run of captions tells how
  many words it read and how many it wrote apart.

## Checked since 2.17.6
- **Lines show with their words on a real channel too.** 2.17.6's notes said the new timing was
  not checked on a real channel. It now is: two minutes of one, the app run from source, the
  sound VLC played timed word by word by a larger speech model and set against when each of 25
  lines came up. The clock places a line 0.05 s after its first word (the middle; half of them
  between 0.04 s before and 0.19 s after). Without 2.17.6's correction it would have been
  1.30 s before. The channel's clock stepped back 6 s and on again during the run, and the
  captions read on.
- In all, a line came up 0.65 s after its first word (the middle), because a line also waits,
  up to a second, for the one before it to be read (since 2.9.5), and the screen is looked at
  four times a second. In fast dialogue a line can come up to a second after its first word.
  Before 2.17.6 the early clock hid this wait. Not changed in this version.

## Not checked
- The spelling model in the packaged apps, and on Windows and Linux: it was run from source on
  a Mac, through the same runtime library that runs the translation model on all three.
