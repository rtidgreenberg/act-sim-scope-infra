"""Independent positive control on a reader the probe owns."""
from common import *
import threading


class Listener(d.DynamicData.NoOpDataReaderListener):
    def __init__(self):
        super().__init__()
        self.ready=threading.Event()

    def on_data_available(self,reader):
        self.ready.set()


p=d.DomainParticipant(150,pq)
t=topic(p,"ProbeListener")
listener=Listener()
r=d.DynamicData.DataReader(d.Subscriber(p),t,qos.datareader_qos_from_profile("Probe::Event"),
                           listener,d.StatusMask.DATA_AVAILABLE)
w=d.DynamicData.DataWriter(t)
assert wait(lambda:w.matched_subscriptions)
w.write(sample(t,7))
out={"own_listener":listener.ready.wait(2),"seen":[s.data["id"] for s in r.take() if s.info.valid]}
p.close()
print(json.dumps(out))
