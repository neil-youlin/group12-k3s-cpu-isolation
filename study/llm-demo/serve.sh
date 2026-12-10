#!/usr/bin/env bash
set -euo pipefail
# The host supplies verified local assets and a fresh, private socket directory.
runtime=$(realpath -e "$1")
weights=$(realpath -e "$2")
ipc=$(realpath -e "$3")
[[ $(stat -c '%a:%u' "$ipc") == "700:$(id -u)" ]]

gpu=$(nvidia-smi -i 0 --query-gpu=name --format=csv,noheader)
[[ $gpu == 'NVIDIA GeForce RTX 2060' ]]
bus=$(nvidia-smi -i 0 --query-gpu=pci.bus_id --format=csv,noheader)
pci=${bus: -12}
pci=${pci,,}
minor=$(awk '/^Device Minor:/ {print $NF}' "/proc/driver/nvidia/gpus/$pci/information")
[[ $minor =~ ^[0-9]+$ ]]
sysgpu=$(readlink -f "/sys/bus/pci/devices/$pci")
card=$(realpath -e "/dev/dri/by-path/pci-$pci-card")
render=$(realpath -e "/dev/dri/by-path/pci-$pci-render")

box=(bwrap --unshare-all --unshare-user --disable-userns --cap-drop ALL --die-with-parent --new-session
     --clearenv --setenv PATH /usr/bin:/usr/sbin --setenv HOME /tmp
     --setenv LANG C.UTF-8 --setenv LD_LIBRARY_PATH /llama
     --setenv VK_DRIVER_FILES /usr/share/vulkan/icd.d/nvidia_icd.json
     --ro-bind /usr/bin /usr/bin --ro-bind /usr/sbin /usr/sbin
     --ro-bind /usr/lib /usr/lib --ro-bind /usr/lib64 /usr/lib64
     --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64
     --ro-bind /etc/ld.so.cache /etc/ld.so.cache
     --ro-bind /usr/share/vulkan/icd.d/nvidia_icd.json /usr/share/vulkan/icd.d/nvidia_icd.json
     --ro-bind /usr/share/glvnd/egl_vendor.d/10_nvidia.json /usr/share/glvnd/egl_vendor.d/10_nvidia.json
     --ro-bind /usr/share/egl/egl_external_platform.d /usr/share/egl/egl_external_platform.d
     --ro-bind /usr/share/nvidia /usr/share/nvidia
     --proc /proc --dev /dev --tmpfs /dev/shm --tmpfs /tmp
     --ro-bind /sys/devices/system/cpu /sys/devices/system/cpu
     --ro-bind "$sysgpu" "$sysgpu" --ro-bind "$sysgpu" "/sys/bus/pci/devices/$pci"
     --ro-bind /sys/class/drm /sys/class/drm --ro-bind /sys/module/nvidia /sys/module/nvidia
     --dev-bind "/dev/nvidia$minor" "/dev/nvidia$minor" --dev-bind /dev/nvidiactl /dev/nvidiactl
     --dev-bind /dev/nvidia-uvm /dev/nvidia-uvm --dev-bind /dev/nvidia-modeset /dev/nvidia-modeset
     --dev-bind "$card" "$card" --dev-bind "$render" "$render"
     --ro-bind "$runtime" /llama --ro-bind "$weights" /models/model.gguf
     --bind "$ipc" /ipc --chdir /tmp)

if [[ ${4:-} == probe ]]; then
    exec "${box[@]}" /usr/bin/env VK_LOADER_DEBUG=warn,error /llama/llama-server --verbosity 5 --list-devices
fi

# The bridge is inside the same network namespace. Its UNIX socket is visible
# only in the per-run mode-0700 directory. The server sees only private lo.
exec "${box[@]}" /bin/sh -ec '
    ip -brief address >&2
    ip route >&2
    socat UNIX-LISTEN:/ipc/model.sock,mode=0600,fork TCP4:127.0.0.1:18321 &
    exec /llama/llama-server -m /models/model.gguf --alias group12 --device Vulkan0 \
        -ngl all -c 2048 -np 1 -t 4 --host 127.0.0.1 --port 18321 --offline --no-ui --verbosity 4
'
