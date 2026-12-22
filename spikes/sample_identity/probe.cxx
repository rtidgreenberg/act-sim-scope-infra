#include "common.hpp"
#include "core/WanCodec.hpp"

using namespace spike;
using Id = rti::core::SampleIdentity;
using Info = dds::sub::SampleInfo;
using State = dds::sub::status::InstanceState;
using Time = dds::core::Time;
using Params = rti::pub::WriteParams;

struct Observation {
    Info info;
    Id own() const { return info.extensions().original_publication_virtual_sample_identity(); }
    Id related() const { return info.extensions().related_original_publication_virtual_sample_identity(); }
};

Observation receive(Reader &reader, const Data &expected, State state, Data *payload = nullptr)
{
    Observation result;
    until(reader.topic_description().name(), [&] {
        for (const auto &sample : reader.take()) {
            require(sample.info().state().instance_state() == state, "wrong lifecycle state");
            require(sample.info().valid() == (state == State::alive()), "wrong validity");
            if (sample.info().valid()) {
                require(sample.data() == expected, "payload changed");
                if (payload) *payload = sample.data();
            }
            result.info = sample.info();
            return true;
        }
        return false;
    });
    return result;
}

Id send(Writer &writer, const Data &data, State state, Time stamp, Id related,
        Id identity = Id::unknown())
{
    Params params;
    params.source_timestamp(stamp).replace_automatic_values(true);
    if (identity != Id::unknown())
        params.identity(identity);
    if (related != Id::unknown())
        params.related_sample_identity(related);
    if (state == State::alive()) {
        writer.extensions().write(data, params);
    } else {
        const auto handle = writer.lookup_instance(data);
        require(handle != dds::core::null, "unknown lifecycle key");
        params.handle(handle);
        if (state == State::not_alive_disposed())
            writer.extensions().dispose_instance(params);
        else
            writer.extensions().unregister_instance(params);
    }
    return params.identity();
}

void matched(Writer &writer, int count)
{
    until("discovery", [&] { return writer.publication_matched_status().current_count() == count; });
}

int main() try {
    dds::core::QosProvider qos("spikes/serialized_wan_envelope/qos.xml");
    dds::core::QosProvider app("spikes/serialized_wan_envelope/application_types.xml");
    dds::core::QosProvider types("example/datamodel/gen/ActTypes.xml");
    dds::core::QosProvider state_qos("example/qos/act_qos_profiles.xml");
    const auto type = app->type("MoveCommand");
    const auto frame_type = types->type("WanFrame");
    router::WanCodec codec(types, false);
    codec.register_dynamic_type("Probe", "MoveCommand", type);
    auto src = participant(81, qos), ingress = participant(81, qos);
    auto tx = participant(82, qos), rx = participant(82, qos);
    auto egress = participant(83, qos), sink = participant(83, qos);
    auto native = participant(84, qos);
    auto input = reader(ingress, Topic(ingress, "Probe", type), qos);
    auto control = reader(native, Topic(native, "Probe", type), qos);
    auto wan = writer(tx, Topic(tx, "Binary", frame_type), qos);
    auto wire = reader(rx, Topic(rx, "Binary", frame_type), qos);
    auto output = writer(egress, Topic(egress, "Probe", type), qos);
    auto final_reader = reader(sink, Topic(sink, "Probe", type), qos);
    matched(wan, 1);
    matched(output, 1);
    Data data(type);
    router::WanMetadata meta;
    meta.global = true;
    meta.instance_id = "test-key";
    std::vector<Id> origins;
    int number = 0;
    auto relay = [&](Writer &producer, const std::string &label, State state, Id request) {
        const Time stamp(1700000000 + ++number, 125000000);
        const auto emitted = send(producer, data, state, stamp, request);
        Data local_sample(type);
        const auto first = receive(input, data, state, &local_sample);
        const auto origin = first.own();
        const auto direct = receive(control, data, state);
        const bool valid = state == State::alive();
        const auto frame = valid ? codec.pack("Probe", local_sample, meta) : codec.key_frame("Probe", meta);
        const bool unregister = state == State::not_alive_no_writers();
        if (unregister) {
            bool rejected = false;
            try {
                send(wan, frame, state, stamp, origin);
            } catch (const dds::core::InvalidArgumentError &error) {
                rejected = std::string(error.what()).find("related_sample_identity") != std::string::npos;
            }
            require(rejected, "expected 7.7 unregister related-identity rejection");
        }
        const auto link = unregister ? origins.back()
                : first.related() == Id::unknown() ? origin : first.related();
        send(wan, frame, state, first.info.source_timestamp(), link);
        Data received(frame_type);
        const auto middle = receive(wire, frame, state, &received);
        // The invalid-data path uses the previously known key, not a payload.
        const auto restored = valid ? codec.unpack(received).data : data;
        send(output, restored, state, middle.info.source_timestamp(), middle.related());
        const auto last = receive(final_reader, data, state);
        const bool timestamps = first.info.source_timestamp() == stamp
                && middle.info.source_timestamp() == stamp && last.info.source_timestamp() == stamp;
        std::cout << label << " origin=" << origin << " physicalSN="
                  << first.info.extensions().publication_sequence_number()
                  << " emitted=" << (emitted == origin) << " WAN=" << middle.own()
                  << " final=" << last.own() << " related=" << last.related()
                  << " timestamps=" << timestamps << " native_own=" << (direct.own() == origin)
                  << " native_related=" << (direct.related() == request)
                  << " native_time=" << (direct.info.source_timestamp() == stamp) << std::endl;
        if (unregister) {
            require(origin.sequence_number().value() == -1 && timestamps
                    && direct.info.source_timestamp() == stamp, "unregister semantics");
            std::cout << "unregister prior link WAN=" << (middle.related() == link)
                      << " final=" << (last.related() == link) << std::endl;
            require(middle.related() == Id::unknown() && last.related() == Id::unknown(),
                    "unregister related identity behavior changed");
            return;
        }
        require(origin != Id::unknown() && origin == emitted, "origin mismatch");
        require(first.related() == request && middle.related() == link && last.related() == link,
                "lost correlation");
        require(origin != middle.own() && origin != last.own() && middle.own() != last.own(),
                "expected independent identities");
        require(timestamps, "timestamp mismatch");
        require(direct.own() == origin && direct.info.source_timestamp() == stamp
                && direct.related() == request, "native identity");
        if (request != Id::unknown())
            require(last.related() != origin, "expected occupied related slot");
        if (valid) origins.push_back(origin);
    };
    Topic local(src, "Probe", type);
    auto robot = writer(src, local, qos);
    matched(robot, 2);
    data.value<std::string>("id", "A");
    meta.source_id = "A";
    relay(robot, "write", State::alive(), Id::unknown());
    relay(robot, "reply", State::alive(), origins.front());
    relay(robot, "dispose", State::not_alive_disposed(), Id::unknown());
    relay(robot, "revive", State::alive(), Id::unknown());
    relay(robot, "unregister", State::not_alive_no_writers(), Id::unknown());
    robot.close();
    auto other = participant(81, qos);
    auto second = writer(other, Topic(other, "Probe", type), qos);
    matched(second, 2);
    data.value<std::string>("id", "B");
    meta.source_id = "B";
    relay(second, "second", State::alive(), Id::unknown());
    auto restarted = writer(src, local, qos);
    matched(restarted, 2);
    data.value<std::string>("id", "A");
    meta.source_id = "A";
    relay(restarted, "restart", State::alive(), Id::unknown());
    for (size_t i = 0; i < origins.size(); ++i)
        for (size_t j = 0; j < i; ++j)
            require(origins[i] != origins[j], "duplicate identity");
    require(origins.front().writer_guid() != origins.back().writer_guid(), "writer GUID reused");

    // Independent control: keep the reply's identity AND the request it references.
    const Time reply_stamp(1700000008, 125000000);
    const auto reply = send(restarted, data, State::alive(), reply_stamp, origins.back());
    Data local_reply(type);
    const auto incoming = receive(input, data, State::alive(), &local_reply);
    const auto native_reply = receive(control, data, State::alive());
    require(incoming.own() == reply && native_reply.own() == reply
            && native_reply.related() == origins.back(), "native reply metadata");
    const auto frame = codec.pack("Probe", local_reply, meta);
    send(wan, frame, State::alive(), incoming.info.source_timestamp(),
         incoming.related(), incoming.own());
    Data wire_reply(frame_type);
    const auto binary = receive(wire, frame, State::alive(), &wire_reply);
    require(binary.own() == reply && binary.related() == origins.back(), "binary reply metadata");
    send(output, codec.unpack(wire_reply).data, State::alive(), binary.info.source_timestamp(),
         binary.related(), binary.own());
    const auto delivered = receive(final_reader, data, State::alive());
    require(delivered.own() == reply && delivered.related() == origins.back()
            && delivered.info.source_timestamp() == reply_stamp, "restored reply metadata");
    std::cout << "explicit virtual identity and existing request link OK" << std::endl;
    const auto stamp = Time(1700000007, 125000000);
    const auto state_profile = "ACT_QOS_LIB::lan_state";
    Writer history(dds::pub::Publisher(tx), Topic(tx, "Replay", frame_type),
                   state_qos.datawriter_qos(state_profile));
    send(history, frame, State::alive(), stamp, origins.back());
    Reader late(dds::sub::Subscriber(rx), Topic(rx, "Replay", frame_type),
                state_qos.datareader_qos(state_profile));
    const auto replay = receive(late, frame, State::alive());
    require(replay.related() == origins.back() && replay.info.source_timestamp() == stamp,
            "late reader lost provenance");
    std::cout << "late reader OK" << std::endl;
    for (int i = 0; i < 10; ++i) {
        const auto original = send(restarted, data, State::alive(), stamp, Id::unknown());
        require(receive(input, data, State::alive()).own() == original, "wire source");
        require(receive(control, data, State::alive()).own() == original, "native wire control");
        for (int mode = 0; mode < 3; ++mode) {
            const auto link = mode == 1 ? original : Id::unknown();
            const auto own = mode == 2 ? original : Id::unknown();
            send(wan, frame, State::alive(), stamp, link, own);
            const auto sample = receive(wire, frame, State::alive());
            require(sample.related() == link && (sample.own() == original) == (mode == 2),
                    "wire control failed");
            std::cout << "WIRE " << sample.info.publication_handle() << " "
                      << sample.info.extensions().publication_sequence_number()
                      << " " << mode << std::endl;
        }
    }
    return 0;
} catch (const std::exception &error) {
    std::cerr << "FAILED: " << error.what() << std::endl;
    return 1;
}
