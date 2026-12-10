#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ -s active-run && -S "$(cat active-run)/guest.qmp" ]]; then echo "Experiment guest already active" >&2; exit 1; fi
: "${GROUP12_VM_CACHE:?set GROUP12_VM_CACHE to the absolute lab cache directory}"
cache=$GROUP12_VM_CACHE
run=$(mktemp -d /tmp/g12agents.XXXXXX)
printf '%s\n' "$run" >active-run
cd "$run"
base="$cache/generic.qcow2"
echo "d597a8b422a0fa7f7cf1a0477d23be7f7514f32e57ccb8d0c69156e1be4a7e1712fb64aee6298520d70aa573b801d0cfe3392ab5de39829728760c0cf99ef4ec  $base" | sha512sum -c
ssh-keygen -q -t ed25519 -N '' -f client
mkdir seed
printf 'instance-id: g12-agents-v1\nlocal-hostname: sandbox-k3s\n' >seed/meta-data
cat >seed/user-data <<CLOUD
#cloud-config
users:
  - name: bench
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
    lock_passwd: true
    ssh_authorized_keys:
      - $(cat client.pub)
ssh_pwauth: false
CLOUD
xorriso -as mkisofs -quiet -o seed.iso -V cidata -J -r seed
qemu-img create -q -F qcow2 -f qcow2 -b "$base" guest.qcow2 12G
qemu-system-x86_64 -name g12-agent-sandbox -accel kvm -cpu host -m 4608 -smp 3 -nodefaults -display none -serial "file:$run/guest.serial" -drive "file=$run/guest.qcow2,if=virtio,format=qcow2" -drive "file=$run/seed.iso,media=cdrom,readonly=on" -netdev "user,id=management,restrict=on,hostfwd=tcp:127.0.0.1:39273-:22" -device "virtio-net-pci,netdev=management,mac=52:54:00:26:12:31" -qmp "unix:$run/guest.qmp,server=on,wait=off" -pidfile "$run/guest.pid" -daemonize
sshopt=(-i "$run/client" -o BatchMode=yes -o ConnectTimeout=3 -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$run/known_hosts")
for i in $(seq 1 45); do ssh "${sshopt[@]}" -p 39273 bench@127.0.0.1 true 2>/dev/null && break; sleep 2; done
scp "${sshopt[@]}" -P 39273 -- "$cache/kube/k3s" "$cache/kube/k3s-airgap-images-amd64.tar.zst" "$cache/kube/python-oci.tar" bench@127.0.0.1:
ssh "${sshopt[@]}" -p 39273 bench@127.0.0.1 'sudo install -m 0755 k3s /usr/local/bin/k3s && sudo mkdir -p /var/lib/rancher/k3s/agent/images && sudo cp k3s-airgap-images-amd64.tar.zst python-oci.tar /var/lib/rancher/k3s/agent/images && sudo systemd-run --unit=g12agent-k3s /usr/local/bin/k3s server --node-ip=10.0.2.15 --advertise-address=10.0.2.15 --flannel-iface=ens2 --disable=traefik --disable=servicelb --disable=metrics-server'
