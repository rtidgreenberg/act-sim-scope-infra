from common import *
import sys


def values(reader):
    return [s.data["id"] for s in reader.take() if s.info.valid]


def run(s,ms=50,n=1,active=1,profile="Event",iteration=0):
    case=f"s{s:02}_{ms}_{n}_{active}_{iteration}"
    flags={5:{"OBSERVE":"1","WATCH":"1"},7:{"ADAPT":"1"},9:{"SIGNAL":"1"}}.get(s,{})
    root=config("combined",ms,profile=profile)
    if os.getenv("OVERLAY"):
        case+="_overlay"
        port=root.find(".//auto_topic_route/input")
        port.append(ET.parse("history.xml").getroot())
    if os.getenv("KEEP"):
        case+="_keep"
        port=root.find(".//auto_topic_route/input")
        port.find("auto_configure_qos").text="false"
        port.insert(3,ET.Element("datareader_qos",base_name="Probe::Event"))
    if s==14:
        os.environ["KEYED"]="1"
    if s==9:
        from adapter import install
        install(root)
        if os.getenv("BRIDGE"):
            flags["WATCH"]="1"
            case+="_bridge"
    with service(case,root,**flags) as (r,trace,proc):
        a,b=d.DomainParticipant(150,pq),d.DomainParticipant(152,pq)
        sub=d.Subscriber(b)
        pub=d.Publisher(a)
        wt=topic(b,"WanEnvelope","WanEnvelope")
        def sink():
            return d.DynamicData.DataReader(sub,wt,qos.datareader_qos_from_profile("Probe::"+profile))
        dest=sink()
        ts=[topic(a,"Probe%03d"%i) for i in range(n)]
        def source(t):
            return d.DynamicData.DataWriter(pub,t,qos.datawriter_qos_from_profile("Probe::Event"))
        ws=list(map(source,ts))
        if not wait(lambda: proc.poll()!=None or (dest.matched_publications and all(w.matched_subscriptions for w in ws)),18):
            r["timeout"]=True
        r["matched"]=sum(len(w.matched_subscriptions)==1 for w in ws)
        r["WAN"]=len(dest.matched_publications)
        if not r["WAN"] or not r["matched"]:
            a.close()
            b.close()
            return
        sleep(.4)
        if s==9: sleep(1)
        if s not in (5,9):
            for attempt in range(15):
                ws[0].write(sample(ts[0],-1))
                if wait(lambda: -1 in values(dest),.3):
                    break
            else:
                raise RuntimeError("No end-to-end readiness sample")
            sleep(.35)
            values(dest)
        if s in (4,14):
            # A separate participant avoids counting the source writer as gateway echo.
            c=d.DomainParticipant(150,pq)
            tc=topic(c,"Probe000")
            r["cycles"]=[]
            for i in range(8):
                if i:
                    ws[0]=source(ts[0])
                c.ignore_datawriter(ws[0].instance_handle)
                local=d.DynamicData.DataReader(d.Subscriber(c),tc,qos.datareader_qos_from_profile("Probe::Event"))
                matched=wait(lambda: len(local.matched_publications)==1 and bool(ws[0].matched_subscriptions),2)
                item=sample(ts[0],2*i)
                ws[0].write(item)
                sleep(.16)
                if s==14:
                    ws[0].dispose_instance(ws[0].lookup_instance(item))
                    sleep(.13)
                ws[0].write(sample(ts[0],2*i+1))
                sleep(.18)
                r["cycles"].append([matched,values(dest),values(local),metrics(proc.pid)])
                local.close()
                ws[0].close()
                wait(lambda: sum(" DROP_IN " in l for l in trace())>i,1)
            if s==14:
                active_writer=source(ts[0])
                assert wait(lambda:active_writer.matched_subscriptions)
                active_writer.write(sample(ts[0],99))
                r["stop_with_source"]=True
                # Leave source entities alive through the service context teardown.
                return
            c.close()
        elif s==5:
            ws[0].write(sample(ts[0],7))
            sleep(.6)
            r["before"]=len(trace())
            local=d.DynamicData.DataReader(ts[0])
            sleep(.6)
        else:
            sent={}
            times={}
            dup=[]
            def send(i,k=0):
                sent[i]=clock()
                ws[k].write(sample(ts[k],i))
            def drain():
                for i in values(dest):
                    if i<0: continue
                    if i in times:
                        dup.append(i)
                    times[i]=round((clock()-sent[i])*1000,2)
            before=metrics(proc.pid)
            start=clock()
            if s==15:
                for i in range(40):
                    send(i)
                send(60,1)
                sleep(.5)
                drain()
                r["before_close"]=len(times)
                dest.close()
                sleep(.4)
                for i in range(40,50):
                    send(i)
                sleep(.3)
                dest=sink()
                wait(lambda: dest.matched_publications)
                sleep(.5)
                send(50,1)
            elif s==9:
                send(1)
                stop=clock()+.3
                while clock()<stop:
                    drain()
                    sleep(.001)
                r["first_300ms"]=len(times)
                if not os.getenv("BRIDGE"):
                    fd=os.open("pulse",os.O_WRONLY|os.O_NONBLOCK)
                    os.write(fd,b"x")
                    os.close(fd)
            elif s==12:
                for i in range(5):
                    for k in range(active):
                        send(i*active+k,k)
                    stop=clock()+.1
                    while clock()<stop:
                        drain()
                        sleep(.001)
            else:
                for j in range(100):
                    if s==13:
                        for k in range(30):
                            send(1000+30*j+k)
                    send(j,active-1)
                    while clock()<start+.01*(j+1):
                        drain()
                        sleep(.001)
            until=clock()+.7
            while clock()<until:
                drain()
                sleep(.001)
            end=metrics(proc.pid)
            r.update(elapsed=round(clock()-start,3),cpu_s=round(end[0]-before[0],3),
                     rss_kib=end[1],threads=end[2],sent=len(sent),received=len(times),
                     missing=sorted(sent.keys()-times.keys()),duplicates=dup)
            lat=sorted(v for i,v in times.items() if s!=13 or i<100)
            if lat:
                r.update(p95=lat[int(.95*(len(lat)-1))],maximum=max(lat))
            if s==13:
                r["markers"]=len(lat)
            if s==7:
                r["switches"]=[l for l in trace() if " PERIOD " in l]
            if s==15:
                r["seen_ms"]=times
                r["blocked"]=sum(" BLOCK " in l for l in trace())
        a.close()
        b.close()
        sleep(.25)


s=int(sys.argv[1])
if s==11:
    for ms in ((50,) if os.getenv("HISTORY") else (1,5,10,20,50,100)):
        run(s,ms)
elif s==12:
    for n in (1,16,64,256):
        for active in sorted({1,n}):
            run(s,20,n,active)
elif s==13:
    run(s,20,2,2)
elif s==14:
    for i in range(2):
        run(s,iteration=i)
elif s==15:
    run(s,20,2,profile="Bounded")
else:
    run(s,0 if s==9 else 50)
