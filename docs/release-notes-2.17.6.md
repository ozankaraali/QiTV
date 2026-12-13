# QiTV 2.17.6

QiTV 2.17.6 shows AI caption lines with the words they belong to (they came up to a second and a
half before them), holds the picture 1.5 s nearer to live while the Turkish model writes, writes
a line said under loud music that was skipped, and writes spans of numbers as one.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.17.6

### AI captions
- **A line shows when its words are said, not before.** On a live channel QiTV asks VLC how far
  into the stream it is and shows each line at its words' time. VLC counts from the stream's
  first clock mark; QiTV counted a stream from its first picture, which a broadcaster sends
  some time after that mark. Lines showed that much early: 0.7 s on a stream made with common
  tools, 0.9 to 1.5 s on the segments of one channel looked at. QiTV now reads the clock mark
  too and takes the difference off.
- **Measured in the app** on two test channels (a sentence every 6.5 s, the sound VLC plays
  timed against the line on the screen): lines came up 0.68 s before the voice on a channel
  whose pictures start 0.7 s after its clock, and 1.65 s before on one where they start 1.5 s
  after. Now 0.09 s before and 0.00 s (the middle of ten and eleven sentences; all but the
  first within 0.25 s). With the stream's clock stepping back 6 s and on again, as some
  providers' does: within 0.25 s of the voice.
- **Nearer to live with the Turkish model.** While AI captions are on, the picture stays some
  seconds behind live so that a line is ready when its words come: 10 s on a fast computer, 8 s
  on others. With the Turkish model (and no translation) it is now 8.5 s and 6.5 s. Measured in
  the app on a channel of unbroken speech (6 s segments): no line came after its words at 10,
  8.5 or 6.5 s, apart from the first lines after turning captions on, as before. The other
  models keep their distance: at 8.5 s the general model's lines came after their words 4
  times in 20 (once in 17 at 10 s).
- **A line said under loud music is written.** QiTV reads sound that its voice detector takes
  for speech. Under loud music the detector lets go of a voice in the middle of a sentence and
  the rest was not read: of *"… döküldüğü yerde senin evlatların sağ mı kalacak"* only the words
  before it came. Now sound that follows a voice at nearly the voice's loudness (no more than
  15 dB under it) is read on, for up to 3 s. On that scene both lines are written (two of
  their words still as the model hears them). On six recordings, 41 minutes, a larger speech
  model as the referee: 26.8 % of words differed before, 26.6 % now (20 fewer missing, 8 more
  that the referee does not have; four recordings a little better, two a little worse).
  Twenty minutes of music with nobody speaking: no line, before or now.
- **Spans of numbers.** *"yirmi sekiz-otuz yedi yılları arasında"* is written "28-37" (it came
  as "20 sekiz-otuz yedi"), and a span of years said short, *"bin dokuz yüz yirmi sekiz otuz
  yedi arasında"*, "1928-37 arasında" (it came as "1928 37"). A number whose words fell on two
  lines is written as one: "1957'de", where "1950" ended one line and "yedide" began the next.
- **Not changed:** a "de" or "da" written onto the word before it ("muhtaçta" for *muhtaç da*):
  four words of the 3,007 the model wrote on the six recordings. A rule from counts of 248
  million subtitle lines does not find them: where it is sure it changes nothing the model
  wrote, and where it is less sure it splits ten right words for two of the four.
- **Not checked:** on a real channel after these changes, and in the packaged apps. Captions on
  a kept buffer and on a provider's archive show as before (the clock mark is not kept there).
- The log's line for each run of captions also tells how much loud sound after a voice was read.
