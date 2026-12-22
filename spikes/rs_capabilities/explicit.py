from common import *

for variant in ("single","coupled","shared","sessions","domains"):
    root=config("explicit")
    dr=root.find(".//domain_route")
    for i in range(1 if variant=="single" else 2):
        owner=dr
        if i and variant=="domains":
            owner=copy.deepcopy(dr)
            owner.set("name","other")
            owner.remove(owner.find("session"))
            root.find("routing_service").append(owner)
        s=session(owner,"other") if i and variant in ("sessions","domains") else dr.find("session")
        if i and variant=="coupled":
            # Add a required second output to Alpha's route.
            port=copy.deepcopy(route.find("output"))
            port.set("name","second")
            port.find("topic_name").text=names[i]
            port.find("registered_type_name").text="Type1"
            route.append(port)
            continue
        route=ET.SubElement(s,"topic_route",name=names[i])
        proc=copy.deepcopy(ET.parse("base.xml").find(".//auto_topic_route/processor"))
        route.append(proc)
        for side in ("input","output"):
            port=ET.SubElement(route,side,name=side,participant="lan_a")
            ET.SubElement(port,"topic_name").text=names[i]
            ET.SubElement(port,"registered_type_name").text="Type"+str(i)
            ET.SubElement(port,"creation_mode").text=domain
    with service("s08_"+variant,root,DRAIN="1") as (r,trace,p):
        a=d.DomainParticipant(150,pq)
        def attach(i):
            t=topic(a,names[i],"Type"+str(i))
            w=d.DynamicData.DataWriter(t)
            reader=d.DynamicData.DataReader(t)
            return t,w,reader
        t,w,reader=attach(0)
        wait(lambda:len(w.matched_subscriptions)==2,3)
        for j in range(5):
            w.write(sample(t,j))
            sleep(.4)
        r["alpha_only"]=len(trace())
        r["matches"]=[len(w.matched_subscriptions),len(reader.matched_publications)]
        if variant!="single":
            beta=attach(1)
            sleep(.8)
            w.write(sample(t,9))
            beta[1].write(sample(beta[0],10))
            sleep(.6)
        a.close()
        sleep(.2)
