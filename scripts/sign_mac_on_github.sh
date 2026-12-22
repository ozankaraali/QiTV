#!/bin/sh
# Signs QiTV for Macs on one of GitHub's computers (.github/workflows/main.yml, sign-macos), with the
# certificate and the key that were handed to it. On a Mac of one's own scripts/sign_mac.py does.
#
#     sh scripts/sign_mac_on_github.sh universal|intel   (dist/QiTV.app and dist/window.dmg are there)
#     sh scripts/sign_mac_on_github.sh clean             (always, afterwards)
#
# On main every run is a release: it is signed with the certificate and has Apple's word, or the job
# fails. On any other branch (Actions, Run workflow) it is signed ad hoc, for trying.
set -eu

HELD="$RUNNER_TEMP/qitv-signing"
KEYCHAIN="$HELD/signing.keychain-db"
SIGNS="$(cd "$(dirname "$0")" && pwd)/sign_mac.py"

if [ "$1" = clean ]; then
  # (it may have been made half, or not at all)
  security delete-keychain "$KEYCHAIN" 2>/dev/null || true
  rm -rf "$HELD"
  exit 0
fi

ARCH=$1
sign() {
  /usr/bin/python3 -I "$SIGNS" dist/QiTV.app --zip "dist/qitv-macos-$ARCH.zip" \
    --window dist/window.dmg --dmg "dist/qitv-macos-$ARCH.dmg"
}

ALL="APPLE_DEVELOPER_ID_P12_B64 APPLE_DEVELOPER_ID_PASS APPLE_NOTARY_KEY_B64 APPLE_NOTARY_KEY_ID APPLE_NOTARY_ISSUER"
MISSING=
for name in $ALL; do
  eval "value=\${$name:-}"
  [ -n "$value" ] || MISSING="$MISSING $name"
done
unset value

if [ "${GITHUB_REF:-}" != refs/heads/main ]; then
  if [ "$MISSING" != " $ALL" ]; then
    echo "::error::The certificate or Apple's key is in reach of a branch that is not main. They belong in the environment mac-signing, for main alone, and nowhere else in this repository's settings."
    exit 1
  fi
  echo "::warning::This QiTV is signed ad hoc, for trying only: the certificate is for main alone."
  sign
  exit 0
fi
if [ -n "$MISSING" ]; then
  echo "::error::QiTV for Macs is not signed, so there is no release. Missing in the environment mac-signing:$MISSING"
  exit 1
fi

mkdir -m 700 "$HELD"
printf '%s' "$APPLE_DEVELOPER_ID_P12_B64" | base64 --decode > "$HELD/id.p12"
printf '%s' "$APPLE_NOTARY_KEY_B64" | base64 --decode > "$HELD/notary.p8"

# A keychain for this once, with a password that nobody hears of.
LOCK=$(openssl rand -hex 24)
security create-keychain -p "$LOCK" "$KEYCHAIN"
security set-keychain-settings -lut 7200 "$KEYCHAIN"
security unlock-keychain -p "$LOCK" "$KEYCHAIN"
security import "$HELD/id.p12" -k "$KEYCHAIN" -f pkcs12 -P "$APPLE_DEVELOPER_ID_PASS" -T /usr/bin/codesign >/dev/null
rm -f "$HELD/id.p12"
# (or macOS would ask somebody whether codesign may use the key)
security set-key-partition-list -S apple-tool:,apple: -s -k "$LOCK" "$KEYCHAIN" >/dev/null
# codesign finds a key only in a keychain that is on this list.
security list-keychains -d user -s "$KEYCHAIN" $(security list-keychains -d user | tr -d '"')

FOUND=$(security find-identity -v -p codesigning "$KEYCHAIN") || FOUND=
QITV_SIGN=$(printf '%s\n' "$FOUND" | awk '/"Developer ID Application: / { print $2 }')
case "$QITV_SIGN" in
  "" | *[!0-9A-F]*)
    echo "::error::There has to be one valid \"Developer ID Application\" certificate in APPLE_DEVELOPER_ID_P12_B64, and there is none or more than one. (None is also said when Apple's certificate above it is not on this computer.)"
    exit 1 ;;
esac

QITV_NOTARY_KEY="$HELD/notary.p8"
QITV_NOTARY_KEY_ID=$APPLE_NOTARY_KEY_ID
QITV_NOTARY_ISSUER=$APPLE_NOTARY_ISSUER
export QITV_SIGN QITV_NOTARY_KEY QITV_NOTARY_KEY_ID QITV_NOTARY_ISSUER
unset $ALL
sign
