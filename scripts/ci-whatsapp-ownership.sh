#!/usr/bin/env bash
# Disposable merge-queue fixture: synthetic sockets and certificates only.
set -euo pipefail

fixture=/bridge-ownership-proof
if [[ -e "$fixture" ]]; then
  echo 'Refusing to replace an existing ownership fixture' >&2
  exit 1
fi
sudo install -d -o root -g root -m 0755 "$fixture"
trap 'sudo rm -rf -- "$fixture"' EXIT
sudo cp -a integrations/whatsapp-bridge/. "$fixture/"
sudo chmod -R a+rX "$fixture"
# cp -a also copies the source directory's ownership and mode.
sudo chown root:root "$fixture"
sudo chmod 0755 "$fixture"
test "$(stat -c '%u:%g:%a' "$fixture")" = '0:0:755'
sudo install -o root -g root -m 0644 /dev/null "$fixture/owner.lock"
sudo install -o root -g root -m 0644 /dev/null "$fixture/owner.lock.replacement"
sudo install -o root -g nogroup -m 0660 /dev/null "$fixture/owner.lock.journal"
stat -c 'path=%n uid=%u gid=%g mode=%a links=%h' / "$fixture" "$fixture/owner.lock" "$fixture/owner.lock.journal"
node_path="$(command -v node)"

# The standalone checks never contact a backend; they prove inode and socket
# ownership refusal. The combined suite uses the real signed mTLS/DB harness.
sudo env WHATSAPP_TEST_LOCK_FILE="$fixture/owner.lock" WHATSAPP_TEST_NODE="$node_path" \
  /usr/bin/python3 "$fixture/test_node_ownership.py"
export WHATSAPP_COMBINED_LOCK="$fixture/owner.lock"
export WHATSAPP_COMBINED_NODE="$node_path"
report="${RUNNER_TEMP:?}/whatsapp-combined-junit.xml"
uv run --directory backend pytest -q -n 0 --no-cov --junitxml="$report" \
  tests/integration/test_whatsapp_personal_combined_fence.py::test_paused_owned_start_unlink_closure_death_restart \
  tests/integration/test_whatsapp_personal_combined_fence.py::test_real_admission_http_lost_response_writes_fake_socket_once \
  tests/integration/test_whatsapp_personal_combined_fence.py::test_recovery_admission_unlink_restart_and_fresh_generation
python3 - "$report" <<'PY'
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
cases = root.findall(".//testcase")
if len(cases) != 3 or any(case.find("skipped") is not None for case in cases):
    raise SystemExit("Expected all three synthetic ownership scenarios without skips")
PY
