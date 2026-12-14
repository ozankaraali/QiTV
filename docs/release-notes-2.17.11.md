# QiTV 2.17.11

QiTV 2.17.11 has a picture at once as the pointer moves along the time-shift bar: while a
channel plays it now keeps a small picture of it every half minute.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## New in 2.17.11

### The card over the time-shift bar
- **A picture wherever the pointer goes.** Until now the card got its picture only once the
  pointer rested on a point, about a second later: QiTV read that piece of the buffer and had
  VLC decode a frame of it. A pointer moving along the bar had none. Now, as the buffer grows,
  QiTV takes a picture of what the channel shows every half minute and keeps it. The card
  shows the one nearest the pointer at once (within a minute of the point), and the point's
  own picture replaces it about a second after the pointer rests, as before. A picture made
  for a rested pointer is kept as well.
- **What it costs.** Measured on an Apple M3 Pro: a picture takes 0.3 s of one processor core
  from a 1080p channel at 50 frames a second (a test stream at 8 Mbit/s) and 0.05 s from a
  320×180 one, so about a hundredth of a core every half minute. A kept picture is a JPEG of
  6 to 9 KB on the test pictures; the newest 720 stay (six hours), so some megabytes of memory.
  As before, a picture is read from what QiTV holds through its own local server: no
  connection to a provider is opened for it.
- **Where it does not reach.** Before the buffer (what the channel's server keeps, a
  provider's archive) the card shows a point's own picture only, after the pointer rested, as
  before. A channel played without time-shift, and radio, have no pictures.
- **One at a time.** A rested pointer's picture goes before the half minute's, which is then
  asked for again. A channel whose pieces gave no picture three times in a row is tried every
  ten minutes only, until one gives a picture again.

## How it was checked
- The playback smoke test plays a local test channel through the time-shift buffer with real
  VLC. It has a new step: some 20 seconds in, the card must have a picture for a second nobody
  pointed at. It passed on a Mac from source (a 384×216 picture, one kept). The step runs for
  the packaged apps on macOS, Windows and Linux when a release is built.
- Tests of the picture store (every half minute, the nearest within a minute, the oldest go
  first, a rested pointer first), of the live session (the buffer's newest piece that starts
  with a picture) and of the controls (the kept one only inside the buffer).

## Not checked
- A real channel: the costs above are from test streams, one of them made at 1080p50.
- By hand in a window: how the card looks as the pointer moves along the bar.
- Slow computers.
