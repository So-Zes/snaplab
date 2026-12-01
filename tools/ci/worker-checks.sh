#!/bin/sh
# After `SNAPLAB_WORKER=yes sh install.sh` on a Linux runner (x86-64 or ARM64): check what SnapCode needs, the way
# the "snaplab" account sees it. Used by tools/ci/install-and-test.yml:  sh tools/ci/worker-checks.sh <port>
set -eu
port=${1:-18500}
repo=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
w="$HOME/.snaplab/linux-worker"
worker() {
  ssh -F /dev/null -i "$w/identity" -o IdentitiesOnly=yes -o UserKnownHostsFile="$w/known_hosts" \
    -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes -o BatchMode=yes snaplab@127.0.0.1 "$@"
}
echo "== $(uname -m) ($(dpkg --print-architecture)), memory pages of $(getconf PAGESIZE) bytes"
test -f "$w/ready.json"
curl -fsS "http://127.0.0.1:$port/healthz"; echo
echo '== The snaplab account: sandbox, Node.js, Pi, Codex, Chrome'
worker 'bwrap --ro-bind / / --unshare-user --unshare-pid --dev /dev --proc /proc true && echo sandbox-ok'
# shellcheck disable=SC2016  # expanded by the worker account's shell
worker 'export PATH="$HOME/.local/bin:$PATH"; node --version && pi --version && codex --version && /usr/local/bin/chromium --version'
echo '== Chrome inside a job sandbox (remote_worker.isolated_command in a limited systemd scope)'
tar -C "$repo/snaplab/harnesses" -cf - remote_worker.py browser.mjs capture.mjs capture.py keep.py \
  | worker 'rm -rf ci-job && mkdir -p ci-job/.snaplab ci-job/config && tar -C ci-job/.snaplab -xf -'
worker 'python3 -I - ci-job' < "$repo/tools/ci/sandbox_check.py"
echo '== Search by meaning on this machine (numpy, onnxruntime, tokenizers and the pinned model)'
"$repo/.venv/bin/python" - "$repo" <<'EOF'
import sys, tempfile
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from snaplab import embedder
folder = Path(tempfile.mkdtemp()) / "e5"
assert embedder.ensure_model(folder, log=print), "the model did not download"
v = embedder.E5(folder).encode(["Raspberry Pi で SnapLab を動かす", "SnapLab runs on a Raspberry Pi"], query=True)
print("vectors", v.shape, "similarity", round(float(v[0] @ v[1]), 3))
assert v.shape == (2, 384) and float(v[0] @ v[1]) > 0.5
EOF
