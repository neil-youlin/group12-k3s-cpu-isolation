"""Read Linux cgroup v2 controls and cumulative counters at the supplied directory."""
from pathlib import Path
import time
CG=Path("/sys/fs/cgroup")

def cgroup(folder=CG):
    def fields(name):
        return {k:int(v) for k,v in (line.split() for line in (folder/name).read_text().splitlines())}
    return {"guest_ns":time.monotonic_ns(),"weight":int((folder/"cpu.weight").read_text()),
            "max":(folder/"cpu.max").read_text().strip(),"stat":fields("cpu.stat"),
            "memory_current":int((folder/"memory.current").read_text()),"memory_max":(folder/"memory.max").read_text().strip(),
            "memory_events":fields("memory.events"),"cpus_effective":(folder/"cpuset.cpus.effective").read_text().strip()}
