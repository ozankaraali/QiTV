# QiTV 2.17.0

QiTV 2.17.0 upgrades Turkish AI captions to QiTV's new Turkish Parakeet TDT 0.6B model
([qitv-asr-tr-parakeet](https://huggingface.co/ozankaraali/qitv-asr-tr-parakeet), CC BY 4.0):
more accurate on live TV drama, talk shows, music, and mixed Turkish/English speech, faster on CPU
without a separate language model or beam search, and aligned to speech with native 80 ms word
timestamps.

**Download QiTV from [qitv.app](https://qitv.app), which picks the right build for your
computer, or from [Releases](https://github.com/ozankaraali/QiTV/releases). Please don't use
others' distributions, which may have malware.**

## New in 2.17.0

### AI captions: Turkish Parakeet TDT 0.6B
- **New Turkish speech model (`qitv-asr-tr-parakeet`).** Replaces the previous Moonshine Medium +
  LSTM language-model stack with a 600M-parameter FastConformer-TDT model fine-tuned on Turkish
  and English speech (int8 ONNX with fp32 depthwise convolutions for full non-VNNI x86 parity;
  647 MB download, once).
- **Stronger accuracy with greedy decoding alone.** On held-out benchmarks, word error rate drops
  to 7.75% on FLEURS Turkish (down from 8.22% with Moonshine 4-beam + LM), 19.49% on conversational
  YouTube talk (down from 22.48%), 17.13% on noisy TV drama (down from 17.71%), 34.22% on sung
  lyrics (down from 35.28%), and 6.89% on English speech — with zero repetition loops on long 45 s
  monologues.
- **Native 80 ms word timestamps & smoother live cue delivery.** Captions now use the transducer's
  own frame-level word timings directly instead of spreading words proportionally across voiced
  windows, emit continuous monologues earlier ahead of the picture so lines aren't missed live,
  and keep quiet/whispered lines instead of dropping them on low voice-detector share.
- **Automatic Hub updates & clean coexistence.** QiTV tracks `encoder.int8.onnx`,
  `decoder.int8.onnx`, and `joiner.int8.onnx` on Hugging Face once a day as before, while storing
  the model in its own `qitv-asr-tr-parakeet/` folder so older 2.x installs keep their previous
  model untouched.
