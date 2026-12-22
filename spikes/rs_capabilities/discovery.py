from common import *
import itertools
import sys


def test(case,kind,early=False,pair=None,distinct=False):
    p=d.DomainParticipant(150,pq)
    ts=[topic(p,name,"Type"+str(i) if distinct else "ProbeType")
        for i,name in enumerate(names[:1] if pair else names)]
    def endpoints():
        return [d.DynamicData.DataReader(t) for t in ts]
    readers=endpoints() if early else []
    with service(case,config(kind,pair=pair),DRAIN="1") as (r,trace,proc):
        if not early:
            sleep(.7)
        if pair and early:
            sleep(1.5)
            r["before_writer"]=len(trace())
        writers=[]
        if kind in ("matrix","split","sessions","named"):
            writers=[d.DynamicData.DataWriter(t) for t in ts]
            sleep(.5)
            if not early:
                if pair:
                    writers[0].write(sample(ts[0],0))
                    sleep(.25)
                r["before_reader"]=len(trace())
        if not early:
            readers=endpoints()
        wait(lambda: proc.poll()!=None or all(len(x.matched_publications)>int(bool(writers)) for x in readers),2)
        sleep(.35)
        r["writers"]=[len(x.matched_publications) for x in readers]
        r["readers"]=[len(x.matched_subscriptions) for x in writers] if not pair else []
        for t,w in zip(ts,writers):
            w.write(sample(t,1))
        sleep(.25)
        r["enabled"]=len(trace())
        p.close()
        sleep(.45)
        r["removed"]=len(trace())


s=int(sys.argv[1])
if s==6:
    for i,j in itertools.product(range(5),repeat=2):
        early=os.getenv("EARLY")=="1"
        test(f"s06_{i}{j}_{int(early)}","matrix",early,pair=(modes[i],modes[j]))
else:
    for kind in {1:["output"],2:["exact"],3:["split","sessions","named"]}[s]:
        for early in (False,True):
            for distinct in ((True,False) if s!=3 else (True,)):
                test(f"s{s:02}_{kind}_{int(early)}_{int(distinct)}",kind,early,distinct=distinct)
