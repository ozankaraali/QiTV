# QiTV 2.17.4

QiTV 2.17.4 gets AI caption lines out in time on channels whose sound comes a segment at a time
(HLS): in speech with no pause between the words, lines came after they were said, or never
showed.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.17.4

### AI captions
- **Lines in fast speech no longer come late on HLS channels (Turkish model).** While someone
  speaks without a pause (a quarrel, speech over music), QiTV reads what was said so far, writes
  its first line, and reads again once more sound has come. An HLS channel's sound comes a whole
  segment at a time: the rest of what that reading had heard waited for the next segment, and
  was written after the picture had passed it. What a reading heard after the line it wrote is
  now written when its time comes, if no newer reading has come by then.
- **Measured** with QiTV's own caption code, in real time, on a six-minute recording of a
  drama (6 s segments, the picture 10 s behind live): of 158 lines 15 came after their words
  had ended; now none. The words written are the same (a larger speech model as the referee:
  11.4 % of words differed before, 10.6 % now). With sound that comes all the time, as most
  channels' does, no line came late before or after, and the words are unchanged; the same on
  two recordings of talk.
- **Not checked:** in the app on a live channel; the measurements ran the caption process's
  code on recorded sound.
- The same was true of 2.16.7 and earlier, less often (8 of 169 lines on that recording).
