"""Validate evidence integrity. With no arguments also check the recorded findings."""
import json
from pathlib import Path
import sys

counts=[4,4,6,1,2,50,3,5,2,1,15,7,3,4,2]


def count(row,event):
    return sum(e.split()[1]==event for e in row["events"])


def check(path,recorded):
    num=int((path.parent.name if recorded else path.stem)[1:3])
    rows=[json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows)==counts[num-1],path
    for r in rows:
        if "case" in r:
            assert r["exit"]==0 and not r.get("timeout"),r["case"]
            assert all("WATCH_ERROR" not in e for e in r["events"])
            if "sent" in r:
                assert r["sent"]==r["received"]+len(r["missing"])
                assert r["WAN"]==1 and not r["duplicates"]
        if "cycles" in r:
            for i,(matched,wan,local,metrics) in enumerate(r["cycles"]):
                assert matched and wan==local==[2*i,2*i+1] and metrics[2]>1
    if recorded:
        if num in (1,2):
            for r in rows:
                assert sum(r["writers"])==count(r,"OUT")==[1,4][num-1]
        if num==3:
            for r in rows:
                assert r["readers"]==[2]*4 and {e.split()[2] for e in r["events"] if " DATA " in e}=={"Probe"+str(i) for i in range(4)}
                assert count(r,"OUT")== (4 if "named" in r["case"] else 1)
        if num==5:
            assert count(rows[0],"READY")==1 and rows[1]["own_listener"]
        if num==6:
            assert len(set(r["case"] for r in rows))==50
            for r in rows:
                n=r.get("before_reader",r.get("before_writer"))
                started=any(" START " in e for e in r["events"][:n])
                i,j=map(int,r["case"].split("_")[1])
                assert started==((j if "before_reader" in r else i) in (1,2,4))
                assert count(r,"START")==1
        if num==7:
            assert all("PERIOD 50" in r["switches"][-1] for r in rows)
        if num==8:
            for r in rows:
                assert any(" START " in e for e in r["events"][:r["alpha_only"]])==("coupled" not in r["case"])
        if num==9:
            assert [r["first_300ms"] for r in rows]==[0,1]
            assert all(r["received"]==count(r,"SIGNAL")==1 for r in rows)
        if num==10:
            assert rows[0]["query"]==[[1,True]] and rows[0]["widened"]==[]
        if num==11:
            assert all(r["received"]==100 for r in rows[6:12]+rows[-1:])
        if num==12:
            assert all(r["received"]==r["sent"] and r["matched"]==int(r["case"].split("_")[2]) for r in rows)
        if num==13:
            assert [r["markers"] for r in rows]==[50,100,100]
        if num==14:
            assert all(sum("INVALID Probe000 1" in e for e in r["events"])==8 for r in rows)
        if num==15:
            assert rows[1]["blocked"]==28 and "50" in rows[1]["seen_ms"]
    print(f"S{num:02}: {len(rows)} records checked")
    return len(rows)


if __name__=="__main__":
    paths=list(map(Path,sys.argv[1:]))
    if not paths:
        paths=sorted(Path(__file__).parent.glob("s??_*/results.jsonl"))
        assert len(paths)==15
    print(sum(check(p,len(sys.argv)==1) for p in paths),"records")
