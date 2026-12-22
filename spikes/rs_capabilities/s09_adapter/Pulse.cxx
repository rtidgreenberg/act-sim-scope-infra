#include <rti/routing/adapter/AdapterPlugin.hpp>
#include <rti/routing/adapter/StreamReaderListener.hpp>
#include <rti/routing/adapter/StreamReader.hpp>
#include <rti/routing/adapter/Connection.hpp>
#include <atomic>
#include <thread>
#include <fcntl.h>
#include <unistd.h>
#include <poll.h>

using namespace rti::routing;
using namespace rti::routing::adapter;

class PulseReader : public NoOpStreamReader<int,int> {
    int fd;
    std::atomic<bool> stopping{false};
    std::thread worker;
public:
    explicit PulseReader(StreamReaderListener *listener) {
        fd = open("pulse", O_RDWR | O_NONBLOCK);
        if (fd < 0) throw std::runtime_error("pulse FIFO unavailable");
        worker = std::thread([this,listener] {
            pollfd p{fd,POLLIN,0};
            while (!stopping) {
                char byte;
                if (poll(&p,1,100)>0 && ::read(fd,&byte,1)==1 && !stopping)
                    listener->on_data_available(this);
            }
        });
    }
    ~PulseReader() override {
        stopping = true;
        worker.join();
        close(fd);
    }
};

class PulseConnection : public Connection {
public:
    StreamReader *create_stream_reader(Session *,const StreamInfo &,
            const PropertySet &,StreamReaderListener *listener) override {
        return new PulseReader(listener);
    }
    void delete_stream_reader(StreamReader *r) override { delete r; }
};

class Pulse : public AdapterPlugin {
public:
    explicit Pulse(const PropertySet &) {}
    Connection *create_connection(StreamReaderListener *,StreamReaderListener *,
            const PropertySet &) override { return new PulseConnection; }
    void delete_connection(Connection *c) override { delete c; }
};
RTI_ADAPTER_PLUGIN_CREATE_FUNCTION_DECL(Pulse)
RTI_ADAPTER_PLUGIN_CREATE_FUNCTION_DEF(Pulse)
