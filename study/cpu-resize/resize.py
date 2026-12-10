"""Shared scope for resize experiments; use existing private guest management transport."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import threading
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
BASE=HERE.parent;FIXED=BASE/"cpu-isolation"
sys.path.insert(0,str(FIXED))
from analyse import bg_rate
from lab import StudyCluster,SETTINGS,NS,clock,agent,call,save,Window,GuestClock,until

class ResizeCluster(StudyCluster):
    def __init__(self,initial="500m",envelope=False):
        super().__init__();self.initial=initial;self.envelope=envelope
    def setup(self):
        data=super().setup()
        self.background_spec["containers"][0]["resizePolicy"]=[{"resourceName":"cpu","restartPolicy":"NotRequired"}]
        if self.envelope:
            # Same immutable Pod CPU ceiling for both arms. Only its container will be resized.
            self.background_spec["resources"]={"limits":{"cpu":"3"},"requests":{"cpu":"250m"}}
        data["resize_bg_template"]=deepcopy(self.background_spec)
        return data
    def create_bg(self,arm):
        assert arm=="D"
        with patch.dict(SETTINGS[arm],{"limit":self.initial}):
            return super().create_bg(arm)

def stage():
    command="cd /home/bench/g12-iso && cat > resize_operator.py"
    call([str(BASE/"guest"),command],stdin=(HERE/"operator_guest.py").read_text())

class Control:
    def __init__(self,cluster,bg):
        self.lock=threading.Lock()
        self.proc=subprocess.Popen([str(BASE/"guest"),"exec python3 -Bu /home/bench/g12-iso/resize_operator.py "+
                                  " ".join((cluster.bg_ns,bg["uid"],bg["container_id"]))],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE,text=True,bufsize=1)
        self.hello=self.read()
    def read(self):
        line=self.proc.stdout.readline()
        if not line:raise RuntimeError(self.proc.stderr.read().strip())
        return json.loads(line)
    def op(self,cmd):
        assert cmd in ("500m","3","identity","quota")
        with self.lock:
            start=clock();self.proc.stdin.write(cmd+"\n");self.proc.stdin.flush();r=self.read()
            return {"command":cmd,"host_send_ns":start,"host_done_ns":clock(),"data":r}
    def close(self):
        if self.proc.poll() is None:
            self.proc.stdin.write("done\n");self.proc.stdin.flush()
        self.proc.stdin.close();self.proc.wait(timeout=6)
