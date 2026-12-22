#!/bin/sh
# Installs Ubuntu packages on a GitHub runner:  sh scripts/apt_install_on_github.sh vlc xvfb
#
# The runner's first mirror is Azure's. It takes half a minute, or it sends 20 kB a second (22
# December 2026: one build cancelled after 20 minutes, the next held up for 11). apt goes to the
# next mirror only when one is silent, never when one is slow. So each mirror gets a time to
# download in; what has arrived by then is kept, and the next mirror sends the rest.
set -eu
mirrors=${APT_MIRRORS:-/etc/apt/apt-mirrors.txt}

apt() {
  limit=$1
  shift
  # Without a pause between retries: after one, the apt of 24.04 can wait for ever (Launchpad
  # bug 2003851).
  sudo timeout -k 10 "$limit" apt-get -o Acquire::Retries=3 -o Acquire::Retries::Delay=false \
    -o Acquire::http::Timeout=15 -o Acquire::https::Timeout=15 "$@"
}

mirror=1
for seconds in 90 240 240; do
  if apt "$seconds" update && apt "$seconds" install -y --download-only "$@"; then
    break
  fi
  echo "::warning::Ubuntu's mirror number $mirror was too slow or failed; the next one goes on"
  # The list says "<address> priority:1" and so on, the lowest first: this one goes last.
  moved=$(sed "s/priority:$mirror\$/priority:1$mirror/" "$mirrors")
  printf '%s\n' "$moved" | sudo tee "$mirrors" > /dev/null
  mirror=$((mirror + 1))
done
# From what was downloaded. If no mirror managed it in time, this has as long as the step has.
apt 1200 install -y "$@"
