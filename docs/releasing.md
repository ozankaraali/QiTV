# How a version goes out

For whoever makes QiTV's next release, person or agent. Nothing here is secret; the repository is
public and must stay free of keys, passwords and account data.

## A release, step by step
1. The version in `pyproject.toml` and `uv.lock`, and its notes in `docs/release-notes-<version>.md`:
   word for word the text of the release on GitHub.
2. If the phone page changed (`services/remote/web/`), the relay comes first (see `AGENTS.md`).
3. Push to `main`. `.github/workflows/main.yml` runs the tests, builds for Linux, Windows and both
   kinds of Mac, signs the Mac apps, starts the signed apps on both kinds of Mac, and publishes
   `v<version>` as a **pre-release**. About 20 minutes.
4. The owner tries it and marks it as the latest release:
   `gh release edit v<version> --prerelease=false --latest`. Only then do Check for Updates and
   qitv.app offer it (`services/update_checker.py` asks for the latest release). Never do this
   without the owner's word.

**Every push to `main` publishes**, and with a version that is already out it would replace that
version's files. What is no release (this page, a comment) goes with `[skip ci]` in the message of
the last commit pushed, or waits for the next version.

To try the workflow without releasing: push a branch, then
`gh workflow run main.yml --ref <branch>`. There the Mac apps are signed ad hoc, without the
certificate, and the release job does not run.

## The keys
| What | Where GitHub has it | What for |
|---|---|---|
| Developer ID certificate with its private key, and its password | environment `mac-signing`, open to `main` alone: `APPLE_DEVELOPER_ID_P12_B64`, `APPLE_DEVELOPER_ID_PASS` | signs QiTV for Macs. **Valid until 28 January 2028** |
| Apple's API key | the same environment: `APPLE_NOTARY_KEY_B64`, `APPLE_NOTARY_KEY_ID`, `APPLE_NOTARY_ISSUER` | sends the signed app to Apple's check (notarization) |
| `GH_TOKEN` | the repository's secrets | publishes the release |
| `QITV_OPENSUBTITLES_KEY`, `QITV_TMDB_TOKEN` | the repository's secrets | built into the app (`scripts/write_build_keys.py`) |

GitHub never shows a secret again. The owner keeps the originals of Apple's, outside this
repository; ask the owner, never look for them, print them or put them into a file here.

- **The certificate runs out in January 2028.** Apps signed before then keep running. For new
  ones the owner makes a new certificate of the same kind in the **same Apple team**, and the two
  secrets are replaced (`gh secret set <name> --env mac-signing`). The team stands in
  `scripts/qitv-mac.requirement`; that file never changes, or every Mac asks its owner for all
  permissions again.
- **A key got out:** the owner revokes it with Apple (the API key in App Store Connect, the
  certificate in the developer account) and replaces the secret.
- The sign job runs only what this repository and macOS bring. No package manager, no downloaded
  tool, no pull request may reach it (`tests/test_mac_signing.py` watches over that).

## When a step fails
A failed job cancels the run and nothing is published. `gh run rerun <run> --failed` runs only
what is missing.

- **Linux, "Install VLC and xcb dependencies" is slow:** GitHub's Ubuntu mirror crawls at times.
  `scripts/apt_install_on_github.sh` goes to the next mirror by itself and says so in a warning.
- **sign-macos gives up waiting:** Apple's check mostly takes minutes, at times hours; the script
  waits 30 minutes for the app and 30 for the image. Run it again later.
- **Apple refuses the app:** its answer in the log names the file. Mostly a new library that is
  signed too late or not at all: `scripts/sign_mac.py` signs from the inside out.
- **check-macos fails though sign-macos went well:** the hardened runtime forbids the app
  something. Find out what the app does; `scripts/qitv-mac.entitlements` is widened only when
  nothing else helps.
- **Windows** is not signed. The README tells people what Windows says and what to press.
