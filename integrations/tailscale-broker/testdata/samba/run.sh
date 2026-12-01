#!/bin/sh
# Starts a disposable Samba server on loopback and runs the adapter test on it.
set -eu
cd "$(dirname "$0")"
docker build -q -t t3os-broker-samba-test .
container=$(docker run -d --rm -p 127.0.0.1:14450:445 t3os-broker-samba-test)
cleanup() {
  result=$?
  trap - EXIT
  if [ "$result" -ne 0 ]; then
    docker logs "$container" >&2 || true
  fi
  docker stop "$container" >/dev/null || true
  exit "$result"
}
trap cleanup EXIT
sleep 3
cd ../..
DEBUG=1 SMB_TEST_CONTAINER="$container" go test -tags 'ts_omit_webclient smbintegration' -count=1 -run TestSamba .
