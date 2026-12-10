"""Three checksum workers process a bounded synthetic backlog during one scheduled interval."""
import hashlib
import json
from pathlib import Path
import threading
import time
from metrics import cgroup

BIN=50_000_000
SIZE=4*1024*1024
DATA=bytes(range(256))*(SIZE//256)
EXPECTED="2b07811057df887086f06a67edc6ebf911de8b6741156e7a2eb1416a4b8b1b2e"

def wait_until(ns):
    left=(ns-time.monotonic_ns())/1e9
    if left>0: time.sleep(left)

def main():
    # Use an independent, pinned known answer. Every completed chunk is checked.
    assert hashlib.sha256(DATA).hexdigest()==EXPECTED
    work=Path("/work");(work/"ready").touch()
    limit=time.monotonic()+120
    while not (work/"arm.json").exists() and time.monotonic()<limit: time.sleep(.01)
    start,stop=json.loads((work/"arm.json").read_text())
    assert 0<stop-start<=110_000_000_000 and time.monotonic_ns()<start
    n=(stop-start+BIN-1)//BIN
    per_worker=[[0]*n for _ in range(3)]
    bad=[0]*3
    def hash_rows(index):
        wait_until(start)
        while time.monotonic_ns()<stop:
            value=hashlib.sha256(DATA).hexdigest()
            tick=time.monotonic_ns()
            if tick>=stop: break
            if value==EXPECTED:
                per_worker[index][(tick-start)//BIN]+=1
            else: bad[index]+=1
    threads=[threading.Thread(target=hash_rows,args=(i,)) for i in range(3)]
    before=cgroup()
    for thread in threads: thread.start()
    for thread in threads: thread.join()
    result=dict(start_ns=start,stop_ns=stop,bin_ns=BIN,chunk_bytes=SIZE,workers=3,
                bins=[sum(v) for v in zip(*per_worker)],wrong=sum(bad),before=before,after=cgroup(),sha256=EXPECTED)
    print(json.dumps(result,separators=(",",":")),flush=True)
    time.sleep(60)

if __name__=="__main__":
    main()
