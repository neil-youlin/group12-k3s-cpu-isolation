"""Rerun only the native CPU-resize extension, or finalize its already completed owned study."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE=Path(__file__).resolve().parent;BASE=HERE.parent;FIXED=BASE/"cpu-isolation"
sys.path.insert(0,str(FIXED))
from run_lab import identity,poweroff,test_namespaces,verify_staged
PY=[sys.executable,"-Bu"]

def finish(run):
    current=identity()
    if current is None:raise RuntimeError("no active disposable guest to finalize")
    sandbox=json.loads((run/"sandbox.json").read_text())
    proc=(Path("/proc")/str(current["qemu_pid"])/"cmdline").read_bytes().decode().split("\0")[:-1]
    if proc!=sandbox["qemu_args"]:raise ValueError("guest differs from the measured run")
    poweroff(current,run)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("mode",choices=("run","finish"));p.add_argument("out",type=Path)
    a=p.parse_args();out=a.out.resolve()
    if a.mode=="finish":
        finish(out);return
    out.mkdir(parents=True,exist_ok=False)
    if identity():raise RuntimeError("existing guest active; use the documented individual entry points if prepared")
    subprocess.run([*PY,FIXED/"run_lab.py","prepare"],cwd=BASE,check=True)
    owner=identity()
    target=out/"preflight";model=out/"matched"
    try:
        verify_staged()
        subprocess.run([*PY,HERE/"preflight.py",target],cwd=BASE,check=True)
        if not json.loads((target/"result.json").read_text())["proceed"]:
            print("Preflight recorded. Measurement stopped before real tasks.");return
        subprocess.run([*PY,HERE/"study.py",model,target],cwd=BASE,check=True)
        subprocess.run([*PY,HERE/"summarize_resize.py",target,model,out/"derived"],cwd=BASE,check=True)
    finally:
        for r in (model,target):
            if (r/"environment.json").is_file() and (r/"sandbox.json").is_file():
                finish(r);break
        else:poweroff(owner,out)

if __name__=="__main__":main()
