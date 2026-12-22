# QiTV 2.18.0

QiTV 2.18.0 downloads the speech model of the language you want first, lets you pick that
language before AI captions are on, and replaces a library that had serious security holes.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## Security
- **The JSON library is replaced.** QiTV read and wrote JSON with `orjson`: what providers send,
  its settings, its caches. Four vulnerabilities were published in it this month
  (CVE-2026-120506, CVE-2026-111186, CVE-2026-111182, CVE-2026-111189), among them writes past
  the end of a buffer, and no version of it has them fixed. What a provider sends reaches that
  code, so a malicious provider could have made use of them; no such case is known. QiTV now
  uses [`meteorjson`](https://github.com/trailofbits/meteorjson), a copy of the same library
  with the four fixed, by the security company Trail of Bits. Settings, favorites and caches
  stay as they are, and older 2.x versions still read them.
- `meteorjson` is meant to bridge the time: it is maintained until 31 May 2027, and QiTV will
  move to another library before then.

- **QiTV for Mac is signed and notarized.** Apple has checked it for malware, and macOS checks
  that nobody changed it since. A new download opens with one question instead of a visit to
  System Settings. If you update from an older QiTV, macOS may ask once more for what you had
  allowed, such as devices on your home network or a folder of yours; from this version on, your
  answer stays through updates. Settings, favorites, recordings and default apps stay as they are.

## New in 2.18.0

### AI captions
- **The language first, then its model.** Until now the first download was always the general
  speech model, whatever you watched, and a language's own model came after it. Now, when the
  language is known and has a model of its own, that model alone is downloaded: Turkish captions
  start after 773 MB, where they took the general model (891 MB or 2.4 GB) and then the Turkish
  one. The speed test that picks the general model's size is skipped as well. The general model
  is asked for once you want a language that needs it, or Auto.
- **Language and Translate to before captions are on.** Both rows show in the Subtitles panel
  at once. Picking a language or a translation there turns AI captions on with it.
- **Each download asks first.** A yes to the first question no longer counts for every other
  language's model: each says its size and asks once.
- **One speech model in memory.** The captions held the general model beside the language's
  own. Now the one in use is loaded, and the other is let go when the language changes; the
  first words after such a change wait until the model is loaded.
- **"Preparing…" says how far it is** while a downloaded archive is unpacked, and shows while
  the speed test runs.
- **The Turkish spelling model is gone.** Since 2.17.7 a second model (136 MB) read whether a
  "de/da" is a word of its own, and since 2.17.8 where to listen to a word again. The attention
  decoder of 2.17.10 now writes the Turkish words, so it is no longer downloaded or run. An
  install that has it keeps the files (`qitv-mlm-tr-berturk` in the AI captions folder) unused;
  they can be deleted.

## How it was checked
- The whole test suite on a Mac (10,469 tests). Two of its files fail on that Mac with and
  without this change: a click in the audio screen's corner, and the visualizer's samples, which
  need an ffmpeg with libvorbis.
- `meteorjson`: its source was compared with orjson 3.13.0's for each of the four. The wrong
  object key was reproduced with orjson and does not happen with it. A small app packaged with
  PyInstaller on a Mac reads and writes JSON with it.
- The captions' own code with the real models, on synthetic speech: Turkish loads in 1.4 s
  without the general model; going to English took 4.7 s for the first line (the 1.7B model
  loads then) and back to Turkish 1.4 s; one model was in memory after each.

## Not checked
- On a Mac with a Bluetooth speaker: macOS should no longer ask for the microphone, which QiTV
  never needed, and the sound should play as before.
- The first download of a language's own model alone, from the Hub: the tests use stand-in
  files.
- Turkish captions on real channels without the spelling model: a "de/da" written onto the word
  before it, which that model set apart at times, may show more often.
- By hand in a window: the two rows before captions are on.
