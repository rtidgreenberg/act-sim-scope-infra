from common import *

a,b=[d.DomainParticipant(152,pq) for _ in range(2)]
ta,tb=[topic(p,"ProbeState") for p in (a,b)]
pub,sub=d.Publisher(a),d.Subscriber(b)
wp=qos.datawriter_qos_from_profile("Probe::State")
rp=qos.datareader_qos_from_profile("Probe::State")
w=d.DynamicData.DataWriter(pub,ta,wp)
cft=d.DynamicData.ContentFilteredTopic(tb,"select",d.Filter("id > %0",["5"]))
r=d.DynamicData.DataReader(sub,cft,rp)
assert wait(lambda:w.matched_subscriptions)
def observe(reader):
    sleep(1)
    return [s.data["id"] for s in reader.take() if s.info.valid]
w.write(sample(ta,1))
out={"excluded":observe(r)}
cft.filter_parameters=["0"]
out["widened"]=observe(r)
out["params"]=list(cft.filter_parameters)
q=d.TopicQuery.select_all(r)
sleep(1)
out["query"]=[[s.data["id"],s.info.topic_query_guid==q.guid] for s in r.take() if s.info.valid]
out["dispatch"]=wp.topic_query_dispatch.enable
q.close()
r.close()
r=d.DynamicData.DataReader(sub,cft,rp)
out["new_reader"]=observe(r)
w.close()
r.close()
w=d.DynamicData.DataWriter(pub,ta,wp)
r=d.DynamicData.DataReader(sub,cft,rp)
out["restart"]=observe(r)
w.write(sample(ta,2))
out["republish"]=observe(r)
a.close()
b.close()
print(json.dumps(out))
