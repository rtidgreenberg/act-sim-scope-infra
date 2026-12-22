"""Compare handles across two LANs without submitting foreign handles to DDS."""
import json
import time
import rti.connextdds as d

qos = d.QosProvider("example/qos/act_qos_profiles.xml")
pq = qos.participant_qos_from_profile("ACT_QOS_LIB::lan_router_participant")
wq = qos.datawriter_qos_from_profile("ACT_QOS_LIB::lan_event")
rq = qos.datareader_qos_from_profile("ACT_QOS_LIB::lan_event")


def wait_for(test):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        if test():
            return
        time.sleep(.02)
    raise TimeoutError("DDS discovery or delivery")


def receive(reader):
    items = []

    def take():
        items.extend((s.info.instance_handle, s.info.valid, str(s.info.state.instance_state))
                     for s in reader.take())
        return items

    wait_for(take)
    return items[-1]


def probe(kind):
    t = d.StructType(kind)
    if kind != "Single":
        t.add_member(d.Member("number", d.Int32Type(), is_key=True))
    if kind == "Composite":
        t.add_member(d.Member("name", d.StringType(64), is_key=True))
    t.add_member(d.Member("version", d.Int32Type()))
    data = d.DynamicData(t)
    if kind != "Single":
        data["number"] = 17
    if kind == "Composite":
        data["name"] = "primary"
    a, b = [d.DomainParticipant(i, pq) for i in (150, 151)]
    try:
        src, dst = [d.DynamicData.Topic(p, kind, t) for p in (a, b)]
        writers = [d.DynamicData.DataWriter(d.Publisher(a), src, wq) for _ in range(2)]
        incoming = d.DynamicData.DataReader(d.Subscriber(a), src, rq)
        wait_for(lambda: all(w.matched_subscriptions for w in writers))
        for generation in range(2):
            sink = d.DynamicData.DataReader(d.Subscriber(b), dst, rq)
            out = d.DynamicData.DataWriter(d.Publisher(b), dst, wq)
            wait_for(lambda: out.matched_subscriptions)
            result = dict(kind=kind, generation=generation)
            for version, w in enumerate(writers, 1):
                data["version"] = version
                w.write(data)
                remote, valid, _ = receive(incoming)
                assert valid
                if version == 1:
                    result["before_nil"] = out.lookup_instance(data) == d.InstanceHandle.nil
                    first = remote
                else:
                    result["same_source_handle"] = first == remote
                out.write(data)
                assert receive(sink)[1]
                local = out.lookup_instance(data)
                result["equal"] = remote == local
                result["empty_lookup_matches"] = out.lookup_instance(d.DynamicData(t)) == local
            for action in ("dispose_instance", "unregister_instance"):
                getattr(out, action)(local)
                try:
                    handle, valid, state = receive(sink)
                except TimeoutError:
                    if kind != "Single":
                        raise
                    result[action] = "no notification within 5 seconds"
                else:
                    assert not valid and handle == local
                    result[action] = state
                out.write(data)
                assert receive(sink)[1]
                local = out.lookup_instance(data)
            print(json.dumps(result))
            sink.close()
            out.close()
    finally:
        b.close()
        a.close()


for name in ("Keyed", "Composite", "Single"):
    probe(name)
