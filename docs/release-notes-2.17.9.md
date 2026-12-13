# QiTV 2.17.9

QiTV 2.17.9 no longer shows a channel's AI captions on the channel tuned after it.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Fixed in 2.17.9

### AI captions
- **A channel's lines stay with that channel.** After a tune with AI captions on, the lines
  written for the channel before could show again on the new one, each when the new picture
  reached its second, and the new channel's own lines were joined to them: one caption held
  words of both. Turning captions off and on cleared it.
- **Why.** When a channel's stream closes, the captions that read it ask to be started again a
  second later. Four times a second QiTV looks at what plays, and on a new channel it drops
  the lines written and starts anew. Where the restart came first, in the quarter of a second
  after the new channel was ready, it read the new channel as a continuation of the old one
  and kept the old lines on its timeline. A speech model that finished loading just after a
  tune did the same. Now whatever starts the captions looks at which channel plays first, and
  another channel always starts with no lines.
- **Since when.** Since AI captions read live channels (2.9.0); it did not come with 2.17.8.
  It needs the restart to fall into that quarter of a second, so most tunes never showed it.
- **How it was found and checked.** In the log of the app where it happened, two caption runs
  began 53 ms apart from the same second of the new channel: the restart, then one more for
  the "seek" from the old channel's place back to the new one's. A test now makes the same
  sequence (the old lines stayed and two runs began before the fix; no lines and one run
  after), and another does it with a model that loads after a tune.

## Not checked
- In the running app: the fault needs a restart inside a quarter of a second, which was not
  provoked by hand; the tests drive the app's own captions code through that sequence.
- The packaged apps, and Windows and Linux.
