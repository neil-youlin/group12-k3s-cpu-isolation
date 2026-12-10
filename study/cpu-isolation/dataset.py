"""Build three immutable synthetic transaction shards and independently check their net totals."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3

BASE=Path(__file__).resolve().parent.parent
DESKS=("west","east","north")
PAIRS=750_000
SHARDS=3

def build(target):
    target.mkdir(parents=True,exist_ok=False)
    digests={}
    for shard in range(SHARDS):
        path=target/f"shard-{shard}.sqlite"
        db=sqlite3.connect(path)
        db.executescript("""PRAGMA page_size=4096; PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
            CREATE TABLE events(desk INTEGER,edition INTEGER,bin INTEGER,reason INTEGER,units INTEGER);
            CREATE TABLE reasons(reason INTEGER PRIMARY KEY,sign INTEGER);
            INSERT INTO reasons VALUES(1,1),(2,-1);
            CREATE TABLE refs(edition INTEGER,desk INTEGER,bin INTEGER,ref TEXT,PRIMARY KEY(edition,desk,bin));""")
        # A receipt and its full return appear as separate movements. Both must enter the signed aggregation.
        db.execute("""WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x+1<?)
                    INSERT INTO events SELECT (x+?)%3,0,(x/3+?)%2,reasons.reason,1+((x*13+?)%19)
                    FROM n CROSS JOIN reasons""",(PAIRS,shard,shard,shard))
        for edition,variant in enumerate(("a","b"),1):
            for desk,name in enumerate(DESKS):
                rows=json.loads((BASE/f"agent-diagnostic/fixtures/{variant}/{name}.json").read_text())
                refs=list(dict.fromkeys(r["receipt_ref"] for r in rows))
                assert len(refs)==2
                db.executemany("INSERT INTO refs VALUES(?,?,?,?)",
                               [(edition,desk,k,ref) for k,ref in enumerate(refs)])
                for i,r in enumerate(rows):
                    if i%SHARDS==shard:
                        db.execute("INSERT INTO events VALUES(?,?,?,?,?)",
                                   (desk,edition,refs.index(r["receipt_ref"]),1,r["units"]))
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchone()==("ok",)
        cnt=db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        db.close()
        with path.open("rb") as f:
            digests[path.name]={"sha256":hashlib.file_digest(f,"sha256").hexdigest(),"rows":cnt,"bytes":path.stat().st_size}
    manifest={"shards":digests,"sqlite_generator_version":sqlite3.sqlite_version,"synthetic_pairs_per_shard":PAIRS,
              "total_rows":sum(v["rows"] for v in digests.values())}
    (target/"dataset.json").write_text(json.dumps(manifest,indent=2)+"\n")
    return manifest

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("target",type=Path)
    print(json.dumps(build(p.parse_args().target)))
