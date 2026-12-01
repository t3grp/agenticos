#!/bin/sh
# Starts a disposable Samba server on loopback and runs the adapter test on it.
set -eu
cd "$(dirname "$0")"
docker build -q -t t3os-broker-samba-test .
container=$(docker run -d --rm -p 127.0.0.1:14450:445 t3os-broker-samba-test)
trap 'docker stop "$container" >/dev/null' EXIT
sleep 3
cd ../..
SMB_TEST_CONTAINER="$container" go test -tags 'ts_omit_webclient smbintegration' -count=1 -run TestSamba .
