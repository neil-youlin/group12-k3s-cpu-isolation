"""Four fixed read-only operations. All path and query choices are compiled into the adapter."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from metrics import cgroup
sys.path.insert(0,"/records")
import read_tool

DESKS=("west","east","north")
QUERY="""SELECT r.bin,r.ref,SUM(e.units*z.sign),COUNT(*)
FROM events e JOIN reasons z ON z.reason=e.reason
JOIN refs r ON r.edition=? AND r.desk=e.desk AND r.bin=e.bin
WHERE e.desk=? AND e.edition IN (0,?)
GROUP BY r.bin,r.ref ORDER BY r.bin"""

def scan(shard,edition,desk):
    conn=sqlite3.connect(f"file:/ledger/shard-{shard}.sqlite?mode=ro&immutable=1",uri=True)
    try:
        conn.execute("PRAGMA query_only=ON");conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA cache_size=-1024");conn.execute("PRAGMA automatic_index=OFF")
        return list(conn.execute(QUERY,(edition,desk,edition)))
    finally:
        conn.close()

def main(operation):
    assert operation=="dispatch" or operation in DESKS
    before=cgroup()
    cpu=time.process_time_ns();begin=time.monotonic_ns()
    txns=None
    if operation=="dispatch" or os.environ["G12_DATA_MODE"]=="light":
        stream=io.StringIO()
        with redirect_stdout(stream):
            read_tool.main(operation)
        result=json.loads(stream.getvalue())
        rows=result["rows"]
    else:
        edition={"a":1,"b":2}[os.environ["G12_EDITION"]]
        desk=DESKS.index(operation)
        with ThreadPoolExecutor(max_workers=3) as ex:
            shards=[f.result() for f in [ex.submit(scan,k,edition,desk) for k in range(3)]]
        rows=[]
        txns=0
        for index in (0,1):
            values=[s[index] for s in shards]
            assert len({(i,ref) for i,ref,_,_ in values})==1
            rows.append({"receipt_ref":values[0][1],"received_units":sum(v[2] for v in values)})
            txns+=sum(v[3] for v in values)
    end=time.monotonic_ns();used=time.process_time_ns()-cpu
    print(json.dumps({"rows":rows,"read_parse_ns":end-begin,"process_cpu_ns":used,
                      "guest_start_ns":begin,"guest_end_ns":end,"transactions":txns,
                      "before":before,"after":cgroup(),"sqlite_version":sqlite3.sqlite_version}))

if __name__=="__main__":
    main(sys.argv[1])
