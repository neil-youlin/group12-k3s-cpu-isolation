"""Trusted host adapter. Only validated action IDs reach the fixed, zero-argument tools."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import subprocess
from time import perf_counter
import uuid

import yaml

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
EXT = "extensions.agents.x-k8s.io/v1beta1"
FIXTURE = b"group12-synthetic-input\n"
TOOL_ARGV = {
    "file_sha256": ["python", "-c", "import hashlib; print(hashlib.sha256(open('/work/input','rb').read()).hexdigest())"],
    "file_bytes": ["python", "-c", "print(len(open('/work/input','rb').read()))"],
}
# Health check is an operator-only operation. It creates no connections.
CHECK = """import errno, json, os, socket
result = {}
for name in ('AF_INET','AF_INET6','AF_UNIX'):
    try:
        s = socket.socket(getattr(socket, name), socket.SOCK_STREAM)
    except OSError as e:
        assert e.errno == errno.EPERM, e
        result[name] = 'EPERM'
    else:
        s.close()
        raise RuntimeError(name + ' enabled')
assert not os.path.exists('/var/run/secrets/kubernetes.io/serviceaccount/token')
assert os.getuid() == 1000
print(json.dumps(dict(result, uid=os.getuid(), serviceaccount_token=False)))"""


def call(argv, *, stdin=None, timeout=60):
    # Keep the operator's terminal for stage prompts. SSH otherwise forwards
    # and consumes stdin even when the remote kubectl operation is read-only.
    p = subprocess.run(argv, input=stdin if stdin is not None else "", text=True,
                       capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} failed: {p.stderr.strip()}")
    return p.stdout.strip()


def kube(*args, ns=None, obj=None):
    scope = ["-n", ns] if ns else []
    return call([str(BASE / "k"), *scope, *args], stdin=json.dumps(obj) if obj else None)


def resource(kind, name, spec=None, api="v1"):
    obj = {"apiVersion": api, "kind": kind, "metadata": {"name": name}}
    if spec is not None:
        obj["spec"] = spec
    return obj


def elapsed(t):
    return round((perf_counter() - t) * 1000, 2)


class Sandbox:
    def __init__(self):
        self.ns = "g12-llm-" + uuid.uuid4().hex[:10]
        self.created = False

    def k(self, *args, obj=None):
        return kube(*args, ns=self.ns, obj=obj)

    def prepare(self):
        node = json.loads(kube("get", "node", "sandbox-k3s", "-o", "json"))
        controller = json.loads(kube("get", "deploy", "agent-sandbox-controller", "-n",
                                     "agent-sandbox-system", "-o", "json"))
        image = controller["spec"]["template"]["spec"]["containers"][0]["image"]
        if (not image.endswith("agent-sandbox-controller:v1.0.3") or
                controller["status"].get("readyReplicas") != 1):
            raise RuntimeError("expected ready v1.0.3 controller")
        workload = (BASE / "workload.yaml").read_bytes()
        if hashlib.sha256(workload).hexdigest() != "f058d74bfd6176df5ccf8bb572313a360bbb76af2361ed31e215436d03c87eb7":
            raise RuntimeError("baseline workload differs from measured fixture")
        docs = list(yaml.safe_load_all(workload))
        pod_template = next(o["spec"]["podTemplate"] for o in docs if o["kind"] == "SandboxTemplate")
        kube("create", "-f", "-", obj=resource("Namespace", self.ns))
        self.created = True
        policy = resource("NetworkPolicy", "no-network", {"podSelector": {}, "policyTypes": ["Ingress","Egress"]},
                          "networking.k8s.io/v1")
        self.k("create", "-f", "-", obj=policy)

        # Extract the actual container runtime's default profile from a synthetic
        # operator-only Pod. Use the same image, identity and resource limits.
        self.k("create", "-f", "-", obj=resource("Pod", "profile-source", pod_template["spec"]))
        self.k("wait", "--for=condition=Ready", "pod/profile-source", "--timeout=45s")
        src = json.loads(self.k("get","pod","profile-source","-o","json"))
        cid = src["status"]["containerStatuses"][0]["containerID"].removeprefix("containerd://")
        if not re.fullmatch(r"[0-9a-f]{64}", cid):
            raise ValueError("invalid CRI container ID")
        profile = json.loads(call([str(BASE/"guest"), f"sudo python3 - {cid} {self.ns}"],
                                  stdin=(HERE / "guest_profile.py").read_text()))
        self.k("delete", "pod", "profile-source", "--timeout=30s")
        hardened = deepcopy(pod_template)
        hardened["spec"]["securityContext"]["seccompProfile"] = {
            "type":"Localhost", "localhostProfile":profile["file"]}
        template = resource("SandboxTemplate", "replay", {
            "podTemplate":hardened, "networkPolicyManagement":"Unmanaged"}, EXT)
        self.k("create","-f","-",obj=template)
        self.k("create","-f","-",obj=resource("SandboxWarmPool","pool",{
            "replicas":0,"sandboxTemplateRef":{"name":"replay"}}, EXT))
        # Untimed claim verifies the actual admission and kernel behavior.
        claim = self.new_claim()
        try:
            pod = self.bind(claim)
            guard = json.loads(self.k("exec",pod["metadata"]["name"],"-c","tools","--","python","-c",CHECK))
            policies = json.loads(self.k("get","networkpolicies","-o","json"))["items"]
            if len(policies) != 1 or policies[0]["spec"] != policy["spec"]:
                raise RuntimeError("unexpected network policy union")
        finally:
            self.release(claim)
        return {"namespace":self.ns, "node":node["metadata"]["name"], "kubelet":node["status"]["nodeInfo"]["kubeletVersion"],
                "controller":image, "pool_replicas":0, "policy":policies[0]["spec"], "profile": profile,
                "pod_probe":guard, "admitted_pod_spec":pod["spec"], "probe_uid":pod["metadata"]["uid"]}

    def new_claim(self):
        name = "request-" + uuid.uuid4().hex[:10]
        self.k("create","-f","-",obj=resource("SandboxClaim",name,{"warmPoolRef":{"name":"pool"}},EXT))
        return name

    def bind(self, name):
        self.k("wait","--for=condition=Ready","sandboxclaim/"+name,"--timeout=45s")
        box = json.loads(self.k("get","sandboxclaim",name,"-o","json"))["status"]["sandbox"]["name"]
        return json.loads(self.k("get","pod",box,"-o","json"))

    def run_tool(self, action, record, show=None):
        argv = TOOL_ARGV[action]
        t = perf_counter()
        record["claim"] = self.new_claim()
        record["create_ms"] = elapsed(t)
        if show:
            show(f"  已建立 SandboxClaim {record['claim']}，等待 Ready")
        pod = self.bind(record["claim"])
        record["ready_lookup_ms"] = elapsed(t)
        box = pod["metadata"]["name"]
        record.update(pod=box, uid=pod["metadata"]["uid"], pod_created=pod["metadata"]["creationTimestamp"])
        if show:
            show(f"  Pod {box} 就緒，UID {record['uid']}")
        start_exec = perf_counter()
        value = self.k("exec", box, "-c", "tools", "--", *argv)
        record["exec_ms"] = elapsed(start_exec)
        record["sandbox_ms"] = elapsed(t)
        valid = r"[0-9a-f]{64}" if action == "file_sha256" else r"[0-9]{1,12}"
        if not re.fullmatch(valid, value):
            raise ValueError("malformed result from fixed tool")
        return value

    def release(self, claim):
        self.k("delete", "sandboxclaim", claim, "--ignore-not-found", "--timeout=30s")

    def close(self):
        if self.created:
            kube("delete", "namespace", self.ns, "--timeout=50s")
            call([str(BASE / "guest"), f"sudo rm -f -- /var/lib/kubelet/seccomp/{self.ns}.json"])
