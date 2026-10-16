#!/bin/sh
# Runs the role twice against a systemd Debian bookworm container, installing from
# this checkout's committed HEAD. The second run must report changed=0.
# The container is unprivileged (no host serial ports or sound cards) and ft8d runs
# on the simulated radio, so a radio plugged into this computer is never touched.
#   ansible/test/run.sh            KEEP=1 ansible/test/run.sh   (leave the container)
set -eu
cd "$(dirname "$0")/.."
docker build -q -t ft8d-role-test test >/dev/null
docker rm -f ft8d-role-test >/dev/null 2>&1 || true
docker run -d --name ft8d-role-test --cgroupns=host \
  -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock \
  -v "$(git rev-parse --show-toplevel)":/src:ro ft8d-role-test >/dev/null
ansible-playbook -i test/inventory.yml site.yml "$@"
echo "=== second run: must be changed=0"
ansible-playbook -i test/inventory.yml site.yml "$@" | tail -4
[ "${KEEP:-0}" = 1 ] || docker rm -f ft8d-role-test >/dev/null
