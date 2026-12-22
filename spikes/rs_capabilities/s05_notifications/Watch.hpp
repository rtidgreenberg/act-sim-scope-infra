// Observe readiness only. All takes remain on the hub's session thread.

class Watch {
    dds::core::cond::GuardCondition stop;
    std::thread worker;
public:
    explicit Watch(Reader reader) : worker([this,reader]() mutable {
        try {
            dds::sub::cond::ReadCondition ready(reader,dds::sub::status::DataState::any());
            dds::core::cond::StatusCondition status(reader);
            dds::core::cond::WaitSet ws;
            ws += stop;
            ws += ready;
            ws += status;
            TRACE("WATCH listener=" << bool(reader.get_listener()));
            bool checking = true;
            while (!stop.trigger_value()) {
                ws.wait(dds::core::Duration::infinite());
                if (stop.trigger_value()) break;
                auto data = reader.status_changes() & dds::core::status::StatusMask::data_available();
                if (checking && status.trigger_value()) {
                    TRACE("STATUS data=" << data.any());
                    // Other enabled status bits may remain asserted. Never reset
                    // the service's mask or consume its status notifications.
                    ws -= status;
                    checking = false;
                }
                if (!ready.trigger_value()) continue;
                TRACE("READY data=" << data.any());
                if (std::getenv("SIGNAL")) {
                    int fd = ::open("pulse",O_WRONLY|O_NONBLOCK);
                    if (fd>=0) {
                        auto n=::write(fd,"x",1);
                        TRACE("PULSE " << n);
                        ::close(fd);
                    }
                }
                break; // One-shot to avoid re-signalling before the hub takes.
            }
        } catch (const std::exception &e) { TRACE("WATCH_ERROR " << e.what()); }
    }) {}
    ~Watch() {
        stop.trigger_value(true);
        worker.join();
    }
};
