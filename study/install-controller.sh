#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[ -s upstream.yaml ] || curl -fLsS --max-time 30 https://github.com/kubernetes-sigs/agent-sandbox/releases/download/v1.0.3/sandbox-with-extensions.yaml -o upstream.yaml
[ -s index.upstream.json ] || curl -fLsS --max-time 30 -H 'Accept: application/vnd.oci.image.index.v1+json' https://registry.k8s.io/v2/agent-sandbox/agent-sandbox-controller/manifests/v1.0.3 -o index.upstream.json
[ -s controller-oci.tar ] || { echo "The lab requires a staged controller-oci.tar." >&2; exit 1; }
for i in $(seq 1 55); do ./k get node sandbox-k3s >/dev/null 2>&1 && break; sleep 1; done
./k wait --for=condition=Ready node/sandbox-k3s --timeout=70s
./guest 'sudo /usr/local/bin/k3s ctr -n k8s.io images import -' <controller-oci.tar
./k apply -f - <upstream.yaml
./k -n agent-sandbox-system rollout status deploy/agent-sandbox-controller --timeout=70s
./k apply -f - <workload.yaml
./guest 'cat > /home/bench/measure.py' <measure.py
./guest 'cat > /home/bench/burst.py' <burst.py
printf '%s\n' '{"apiVersion":"extensions.agents.x-k8s.io/v1beta1","kind":"SandboxWarmPool","metadata":{"name":"pool","namespace":"g12-agent-bench"},"spec":{"replicas":0,"sandboxTemplateRef":{"name":"replay"}}}' | ./k apply -f -
