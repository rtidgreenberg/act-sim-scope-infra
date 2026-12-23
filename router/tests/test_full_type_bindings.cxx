/*
 * (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
 * RTI grants Licensee a license to use, modify, compile, and create derivative
 * works of the software solely for use with RTI Connext DDS. Licensee may
 * redistribute copies of the software provided that all such copies are subject
 * to this license. The software is provided "as is", with no warranty of any
 * type, including any warranty for fitness for any purpose. RTI is under no
 * obligation to maintain or support the software. RTI shall not be liable for
 * any incidental or consequential damages arising out of the use or inability
 * to use the software.
 */

#include "ApplicationMetadata.hpp"
#include "GatewayModel.hpp"
#include "GatewayPorts.hpp"

#include <algorithm>
#include <cstdio>
#include <functional>

using Data = dds::core::xtypes::DynamicData;
using Properties = std::map<std::string, std::string>;

static std::size_t enabled_count(const act_rs::GatewayModel::Policies &policies)
{
    return std::count_if(policies.begin(), policies.end(),
            [](const act_rs::GatewayModel::Policies::value_type &entry) {
                return entry.second.enabled;
            });
}

static void check(bool result)
{
    if (!result)
        throw std::runtime_error("auto-route check failed");
}

static void rejected(const std::function<void()> &operation)
{
    try {
        operation();
    } catch (const std::exception &) {
        return;
    }
    throw std::runtime_error("invalid auto-route accepted");
}

static void check_registration(
        act_rs::GatewayModel model, router::WanCodec &codec, dds::core::QosProvider &types)
{
    using namespace act_rs;
    std::map<std::string, int> inputs;
    DiscoveredTopic topic { Direction::TX, "Retry", "DeviceCommand",
                            types->type("DeviceCommand"), "Event", 0 };
    GatewayPublication pending;
    pending.topic_name = topic.name;
    pending.enabled = true;
    pending.min_separation_ms = 250;
    model.apply_publications({ pending }, false);
    const auto prepare = [](const GatewayModel &) {};
    rejected([&] { GatewayPorts::attach(inputs, 1, model, codec, topic, prepare); });
    check(inputs.empty() && model.publications().empty() && model.config.routes.empty());

    topic.family = "Periodic";
    bool configured = false;
    rejected([&] {
        GatewayPorts::attach(inputs, 1, model, codec, topic, [&](const GatewayModel &next) {
            configured = next.tx_min_separation_ms(topic.name) == 250;
            throw std::runtime_error("injected reader QoS failure");
        });
    });
    check(configured && inputs.empty() && model.config.routes.empty());
    check(model.publications().empty() && model.tx_min_separation_ms(topic.name) == 0);
    DiscoveredTopic corrected { Direction::TX, "Retry", "DeviceStatus",
                                types->type("DeviceStatus"), "Periodic", 0 };
    GatewayPorts::attach(inputs, 2, model, codec, corrected, prepare);
    check(inputs.at(topic.name) == 2 && model.tx_min_separation_ms(topic.name) == 250);
    inputs.clear();
    rejected([&] { GatewayPorts::attach(inputs, 3, model, codec, topic, prepare); });
    check(inputs.empty() && model.config.routes.size() == 1);
    rejected([&] {
        GatewayPorts::attach(inputs, 4, model, codec, corrected, [](const GatewayModel &) {
            throw std::runtime_error("injected reattach failure");
        });
    });
    rejected([&] { GatewayPorts::attach(inputs, 5, model, codec, topic, prepare); });
    GatewayPorts::attach(inputs, 6, model, codec, corrected, prepare);
    check(inputs.at(topic.name) == 6 && model.config.routes.size() == 1);
}

static void check_pending_patches(const Properties &properties)
{
    act_rs::GatewayModel model(properties);
    GatewayPublication pub;
    pub.topic_name = "LatePublisher";
    pub.enabled = false;
    pub.wan_channel = "High_Periodic";
    pub.audience_scope = "control";
    pub.min_separation_ms = 250;
    model.apply_publications({ pub }, false);
    pub.enabled = true;
    pub.wan_channel.clear();
    pub.audience_scope.clear();
    pub.min_separation_ms = -1;
    model.apply_publications({ pub }, false);
    pub.wan_channel = "High_Event";
    rejected([&] { model.apply_publications({ pub }, false); });
    pub.wan_channel.clear();
    model.apply_publications({ pub }, true);
    check(model.register_discovered_topic(pub.topic_name, "Periodic", true));
    check(model.channel(pub.topic_name) == "High_Periodic");
    check(model.tx_min_separation_ms(pub.topic_name) == 250);
    check(model.metadata(pub.topic_name).control);

    GatewaySubscription sub;
    sub.topic_name = "LateSubscriber";
    sub.enabled = sub.all_sources = true;
    sub.wan_channel = "Low_State";
    sub.audience_scope = "teams";
    model.apply_subscriptions({ sub }, false);
    sub.wan_channel.clear();
    sub.audience_scope.clear();
    sub.all_sources = false;
    sub.source_nodes.push_back("Control_20");
    model.apply_subscriptions({ sub }, false);
    model.apply_subscriptions({ sub }, true);
    check(model.register_discovered_topic(sub.topic_name, "Periodic", false));
    check(model.channel(sub.topic_name) == "Low_State");
    check(model.subscriptions().at(sub.topic_name).audience == "teams");
    check(model.allowed_sources(sub.topic_name).count("Control_20") == 1);

    pub.min_separation_ms = -2;
    rejected([&] { model.apply_publications({ pub }, false); });
    pub.topic_name = "Undiscovered";
    rejected([&] { model.apply_publications({ pub }, false); });
    pub.min_separation_ms = 0;
    pub.topic_name.clear();
    rejected([&] { model.apply_publications({ pub }, true); });
    sub.topic_name.clear();
    rejected([&] { model.apply_subscriptions({ sub }, true); });
    check(model.publications().at("LatePublisher").enabled);
    check(model.subscriptions().at("LateSubscriber").enabled);
}

static void check_staged_rate_conflicts(const Properties &properties)
{
    GatewayPublication pub{};
    pub.topic_name = "SharedTopic";
    pub.enabled = true;
    pub.wan_channel = "High_Periodic";
    pub.min_separation_ms = 250;
    GatewaySubscription sub{};
    sub.topic_name = pub.topic_name;
    sub.enabled = sub.all_sources = true;
    sub.wan_channel = "High_Event";

    // A rejected replacement must preserve the first rule and leave
    // default enablement intact for the other direction.
    for (bool publish_first : { true, false }) {
        act_rs::GatewayModel model(properties);
        if (publish_first) {
            model.apply_publications({ pub }, false);
            rejected([&] { model.apply_subscriptions({ sub }, true); });
        } else {
            model.apply_subscriptions({ sub }, false);
            rejected([&] { model.apply_publications({ pub }, true); });
        }
        for (bool tx_first : { true, false }) {
            auto discovered = model;
            for (bool tx : { tx_first, !tx_first })
                check(discovered.register_discovered_topic(pub.topic_name, "Periodic", tx));
            check(discovered.channel(pub.topic_name) ==
                    (publish_first ? "High_Periodic" : "High_Event"));
            check(discovered.tx_min_separation_ms(pub.topic_name) == (publish_first ? 250u : 0u));
            check(discovered.publications().at(pub.topic_name).enabled);
            check(discovered.subscriptions().at(pub.topic_name).enabled);
        }
    }

    act_rs::GatewayModel tx(properties);
    tx.register_discovered_topic(pub.topic_name, "Periodic", true);
    tx.apply_publications({ pub }, false);
    rejected([&] { tx.apply_subscriptions({ sub }, false); });
    pub.min_separation_ms = 0;
    tx.apply_publications({ pub }, false);
    tx.apply_subscriptions({ sub }, false);
    check(tx.register_discovered_topic(pub.topic_name, "Periodic", false));
    check(tx.channel(pub.topic_name) == sub.wan_channel);

    act_rs::GatewayModel rx(properties);
    rx.register_discovered_topic(pub.topic_name, "Periodic", false);
    rx.apply_subscriptions({ sub }, false);
    pub.wan_channel.clear();
    pub.min_separation_ms = 250;
    rejected([&] { rx.apply_publications({ pub }, false); });
}

static void check_rate_rollback()
{
    struct Reader {
        dds::sub::qos::DataReaderQos current;
        int writes = 0;
        int reject = 0;
        dds::sub::qos::DataReaderQos qos() const { return current; }
        void qos(const dds::sub::qos::DataReaderQos &next)
        {
            current = next;
            if (++writes == reject)
                throw std::runtime_error("injected after mutation");
        }
    };
    const std::map<std::string, uint32_t> changes{{"A", 100}, {"B", 200}, {"Detached", 300}};
    for (int failure : { 0, 1, 2 }) {
        std::map<std::string, Reader> readers;
        const auto initial = readers["A"].qos();
        readers["B"].reject = failure;
        bool attempted = false;
        bool failed = false;
        try {
            act_rs::GatewayPorts::apply_rates(readers, changes, [&] {
                attempted = true;
                throw std::runtime_error("injected filter failure");
            });
        } catch (const std::runtime_error &e) {
            failed = true;
            check((std::string(e.what()).find("rollback failed for B") != std::string::npos)
                  == (failure == 2));
        }
        check(failed && attempted == (failure != 1));
        check(readers.size() == 2 && readers.at("A").qos() == initial);
        check(readers.at("B").qos() == initial);
        bool committed = false;
        act_rs::GatewayPorts::apply_rates(readers, changes, [&] { committed = true; });
        check(committed && !(readers.at("A").qos() == initial));
    }
}

static void check_filter_rollback(act_rs::GatewayModel model)
{
    using Filter = router::WanReceiveFilter;
    std::map<std::string, Filter> installed;
    for (const auto &channel : model.wan_channels())
        installed[channel] = { "initial " + channel, { "'old'" } };
    const auto original = installed;
    auto live = installed;
    model.register_discovered_topic("NewTopic", "Event", false);
    bool rollback = false;
    bool fail_restore = false;
    std::set<std::string> restored;
    const auto apply = [&](const std::string &channel, const Filter &filter) {
        if (rollback) {
            restored.insert(channel);
            if (fail_restore && channel == "High_State")
                throw std::runtime_error("injected restore failure");
        }
        live[channel] = filter;
        if (!rollback && channel == "High_Periodic") {
            rollback = true;
            throw std::runtime_error("injected after mutation " + std::string(300, 'x'));
        }
    };
    for (bool fail : { false, true }) {
        fail_restore = fail;
        rollback = false;
        restored.clear();
        rejected([&] { model.apply_filters(model, installed, apply); });
        check(restored.size() == model.wan_channels().size());
        check(model.receive_filter_error.find("High_Periodic") != std::string::npos);
        check(model.receive_filter_error.size() <= 255);
        check((model.receive_filter_error.find("ROLLBACK FAILED High_State")
               == 0) == fail);
        for (const auto &entry : original) {
            check(installed.at(entry.first).expression == entry.second.expression);
            check(installed.at(entry.first).parameters == entry.second.parameters);
            if (fail && entry.first == "High_State")
                continue;
            check(live.at(entry.first).expression == entry.second.expression);
            check(live.at(entry.first).parameters == entry.second.parameters);
        }
    }
    model.apply_filters(model, installed, [&](const std::string &channel, const Filter &filter) {
        live[channel] = filter;
    });
    check(model.receive_filter_error.empty());
    for (const auto &channel : model.wan_channels()) {
        check(installed.at(channel).expression == model.receive_filter(channel).expression);
        check(live.at(channel).parameters == model.receive_filter(channel).parameters);
    }
}

int main(int argc, char **argv)
{
    if (argc != 3)
        return 2;
    try {
        Properties properties { { "version", "1" },
                                { "types_uri", argv[2] },
                                { "role", "platform" },
                                { "router", "DeviceGateway" },
                                { "receive_policy", "static" },
                                { "wan_contract", "six_channel" },
                                { "monitoring", "false" } };
        act_rs::GatewayModel model(properties);
        {
            auto fixed = properties;
            fixed["types_uri"] = "types.xml";
            act_rs::GatewayModel fingerprint(fixed);
            const auto hash = fingerprint.config_hash(103, 102);
            check(hash == "315f07740b18432b59a39db654d91b04fb18bc54a66a66d4b09ccb4f4337f98d");
            check(hash != fingerprint.config_hash(104, 102));
            check(hash != fingerprint.config_hash(103, 104));
            fixed["route_role"] = "hub";
            check(hash == act_rs::GatewayModel(fixed).config_hash(103, 102));
        }
        dds::core::QosProvider types(argv[1]);
        dds::core::QosProvider infrastructure(argv[2]);
        router::WanCodec codec(infrastructure, false);
        check_registration(model, codec, types);
        check_filter_rollback(model);
        check_rate_rollback();
        check_pending_patches(properties);
        check_staged_rate_conflicts(properties);
        codec.register_dynamic_type("DeviceCommands", "DeviceCommand", types->type("DeviceCommand"));
        codec.register_dynamic_type("DeviceUpdates", "DeviceStatus", types->type("DeviceStatus"));
        for (bool tx : { true, false }) {
            check(model.register_discovered_topic("DeviceCommands", "Event", tx));
            check(model.register_discovered_topic("DeviceUpdates", "Periodic", tx));
        }
        check(!model.register_discovered_topic("DeviceCommands", "Event", true));
        check(model.config.routes.size() == 4);
        check(model.channel("DeviceUpdates")
              == "Low_Periodic");
        check(model.channel("DeviceCommands") == "High_Event");
        check(model.receive_filter("High_Event")
                      .expression.find("DeviceCommands")
              != std::string::npos);
        check(model.receive_filter("Low_Periodic")
                      .expression.find("DeviceUpdates")
              != std::string::npos);
        check(model.receive_filter("Low_State")
                      .expression.find("original_topic = ''")
              != std::string::npos);
        Data command(types->type("DeviceCommand"));
        command.value<std::string>("request_id", "request-9");
        command.value<int32_t>("opcode", -123);
        {
            auto bytes = command.loan_value("bytes");
            bytes.get().value<uint8_t>(1, 0);
            bytes.get().value<uint8_t>(2, 255);
        }
        Data status(types->type("DeviceStatus"));
        status.value<std::string>("device_id", "sensor-8");
        status.value<uint64_t>("serial", (uint64_t(1) << 60) + 13);
        {
            auto readings = status.loan_value("readings");
            auto reading = readings.get().loan_value(1);
            reading.get().value<std::string>("label", "voltage");
            auto values = reading.get().loan_value("values");
            values.get().value<double>(1, -0.125);
            values.get().value<double>(2, 123456.75);
        }
        for (const auto &entry : std::vector<std::pair<std::string, Data>> {
                     { "DeviceCommands", command },
                     { "DeviceUpdates", status } }) {
            auto metadata = model.metadata(entry.first);
            const auto index = act_rs::application::destination_index(
                    entry.second.type(), model.destination_field);
            check(index == 0);
            act_rs::application::add_sample_metadata(entry.second, index, metadata);
            check(metadata.destination_ids.empty());
            metadata.instance_id = "0123456789abcdef";
            check(metadata.source_id == "DeviceGateway" && metadata.global);
            const auto frame = codec.pack(entry.first, entry.second, metadata);
            const auto decoded = codec.unpack(frame);
            check(decoded.topic == entry.first && decoded.data == entry.second);
            const auto key = codec.unpack_key(codec.key_frame(entry.first, metadata));
            check(key.instance_id == metadata.instance_id);
            auto wrong = frame;
            wrong.value<std::string>("instance_id", "");
            rejected([&] { codec.unpack(wrong); });
            wrong = frame;
            wrong.value<uint32_t>("schema_version", 99);
            rejected([&] { codec.unpack(wrong); });
            wrong = frame;
            wrong.value<std::string>("source_id", "");
            rejected([&] { codec.unpack(wrong); });
            wrong = frame;
            auto payload = wrong.get_values<uint8_t>("payload");
            payload.at(4) ^= 1;
            wrong.set_values<uint8_t>("payload", payload);
            rejected([&] { codec.unpack(wrong); });
        }
        {
            Data mission(infrastructure->type("control_command"));
            check(!act_rs::application::destination_index(mission.type(), model.destination_field));
            auto custom = properties;
            custom["destination_field"] = "destination";
            act_rs::GatewayModel addressed(custom);
            const auto index = act_rs::application::destination_index(
                    mission.type(), addressed.destination_field);
            check(addressed.register_discovered_topic("Mission", "Event", true, index));
            check(addressed.register_discovered_topic("Mission", "Event", false, index));
            check(addressed.publications().at("Mission").audience == "addressed");
            check(addressed.subscriptions().at("Mission").audience == "addressed");
            const std::string scope = "addressed;exact:Observer;control";
            GatewayPublication pub;
            pub.topic_name = "Mission";
            pub.enabled = true;
            pub.min_separation_ms = -1;
            pub.audience_scope = scope;
            addressed.apply_publications({ pub }, false);
            GatewaySubscription sub;
            sub.topic_name = "Mission";
            sub.enabled = sub.all_sources = true;
            sub.audience_scope = "exact:DeviceGateway";
            addressed.apply_subscriptions({ sub }, false);
            check(addressed.publications().at("Mission").audience == scope);
            check(addressed.subscriptions().at("Mission").audience == "exact:DeviceGateway");
            addressed.update_teams({ "TEAM_A" });
            check(addressed.receive_filter("High_Event").parameters.size() == 1);

            mission.value<std::string>("destination", "Platform_30");
            mission.value<std::string>("run_id", "run-1");
            mission.value<uint64_t>("audit_sequence", (uint64_t(1) << 55) + 7);
            mission.value<int64_t>("sent_at_ns", 1700000000123456789LL);
            auto meta = addressed.metadata("Mission");
            act_rs::application::add_sample_metadata(
                    mission, addressed.publications().at("Mission").destination_index, meta);
            check(meta.control && !meta.global);
            check(meta.destination_ids == std::vector<std::string>({ "Observer", "Platform_30" }));
            meta.instance_id = "command-1";
            codec.register_dynamic_type("Mission", "control_command", mission.type());
            const auto frame = codec.pack("Mission", mission, meta);
            check(frame.value<std::string>("run_id").empty());
            check(frame.value<uint64_t>("audit_sequence") == 0);
            check(frame.value<int64_t>("sent_at_ns") == 0);
            check(codec.unpack(frame).data == mission);
            auto global = model.metadata("DeviceCommands");
            act_rs::application::add_sample_metadata(mission, 0, global);
            check(global.destination_ids.empty());
            for (int i = 0; i < 14; ++i)
                meta.destination_ids.push_back("Peer_" + std::to_string(i));
            act_rs::application::add_sample_metadata(mission, index, meta);
            check(meta.destination_ids.size() == 16);
            mission.value<std::string>("destination", "Platform_31");
            rejected([&] { act_rs::application::add_sample_metadata(mission, index, meta); });

            Data contact(infrastructure->type("contact_report"));
            contact.value<std::string>("source", "local");
            codec.register_dynamic_type("ContactReport", "contact_report", contact.type());
            global.instance_id = "contact-1";
            auto decoded = codec.unpack(codec.pack("ContactReport", contact, global));
            check(decoded.data == contact);
            check(decoded.source_id == "DeviceGateway");
        }
        {
            Data optional(types->type("OptionalCommand"));
            const auto index = act_rs::application::destination_index(
                    optional.type(), model.destination_field);
            router::WanMetadata meta;
            act_rs::application::add_sample_metadata(optional, index, meta);
            check(meta.destination_ids.empty());
            optional.value<std::string>("act_dest", "Robot_42");
            act_rs::application::add_sample_metadata(optional, index, meta);
            check(meta.destination_ids == std::vector<std::string>{ "Robot_42" });
            rejected([&] { act_rs::application::destination_index(command.type(), "opcode"); });

            auto missing = model;
            GatewayPublication pub;
            pub.topic_name = "DeviceCommands";
            pub.enabled = true;
            pub.min_separation_ms = -1;
            pub.audience_scope = "addressed";
            rejected([&] { missing.apply_publications({ pub }, false); });
            check(missing.publications().at(pub.topic_name).audience == "global");
            GatewaySubscription sub;
            sub.topic_name = "Pending";
            sub.enabled = sub.all_sources = true;
            sub.audience_scope = "addressed";
            missing.apply_subscriptions({ sub }, false);
            rejected([&] { missing.register_discovered_topic("Pending", "Event", false); });
            check(!missing.subscriptions().count("Pending"));
        }
        {
            act_rs::GatewayModel pending(properties);
            GatewayPublication pub;
            pub.topic_name = "devices.commands";
            pub.enabled = true;
            pub.wan_channel = "Low_Event";
            pub.audience_scope = "teams";
            pub.min_separation_ms = -1;
            pending.apply_publications({ pub }, true);
            GatewaySubscription sub;
            sub.topic_name = pub.topic_name;
            sub.enabled = true;
            sub.all_sources = false;
            sub.source_nodes.push_back("Control_20");
            sub.audience_scope = "global";
            pending.apply_subscriptions({ sub }, true);
            check(pending.register_discovered_topic(pub.topic_name, "Periodic", true));
            check(pending.channel(pub.topic_name) == "Low_Event");
            check(pending.register_discovered_topic(pub.topic_name, "Periodic", false));
            check(pending.channel(pub.topic_name) == "Low_Event");
            const auto filter = pending.receive_filter("Low_Event");
            check(filter.expression.find("devices.commands") != std::string::npos);
            check(filter.parameters.at(1) == "'Control_20'");
            pending.update_teams({ "TEAM_B" });
            pending.update_teams({ "TEAM_A", "DeviceGateway" });
            check(pending.active_teams() == std::vector<std::string>{ "TEAM_A" });
            const auto meta = pending.metadata(pub.topic_name);
            check(meta.destination_ids == std::vector<std::string>({ "DeviceGateway", "TEAM_A" }));
            check(pending.register_discovered_topic("Other", "Event", true));
            check(enabled_count(pending.publications()) == 1);
            check(pending.register_discovered_topic("Other", "Event", false));
            check(enabled_count(pending.subscriptions()) == 1);
            pub.topic_name = sub.topic_name = "Later";
            pending.apply_publications({ pub }, false);
            pending.apply_subscriptions({ sub }, false);
            pending.apply_publications({}, true);
            pending.apply_subscriptions({}, true);
            pending.register_discovered_topic("Later", "Periodic", true);
            pending.register_discovered_topic("Later", "Periodic", false);
            check(pending.channel("Later") == "Low_Periodic");
            check(enabled_count(pending.publications()) == 0);
            check(enabled_count(pending.subscriptions()) == 0);
            check(pending.allowed_sources("Later").empty());
            check(pending.allowed_sources("devices.commands").empty());
        }
        {
            auto next = properties;
            const std::string topic(255, 't');
            next["router"] = std::string(255, 'n');
            act_rs::GatewayModel boundary(next);
            check(boundary.register_discovered_topic(topic, "Event", true));
            router::WanCodec boundary_codec(infrastructure, false);
            boundary_codec.register_dynamic_type(topic, "DeviceCommand", command.type());
            auto sample = command;
            const auto &structure =
                    static_cast<const dds::core::xtypes::StructType &>(
                            sample.type());
            const auto key_bound =
                    static_cast<const dds::core::xtypes::StringType &>(
                            structure.member("request_id").type())
                            .bounds();
            sample.value<std::string>(
                    "request_id",
                    std::string(key_bound, 'k'));
            auto metadata = boundary.metadata(topic);
            metadata.instance_id = std::string(512, 'k');
            metadata.source_role = std::string(255, 'r');
            for (int index = 0; index < 16; ++index) {
                metadata.destination_ids.push_back(
                        std::string(252, 'd') + std::to_string(100 + index));
            }
            const auto frame = boundary_codec.pack(topic, sample, metadata);
            const auto decoded = boundary_codec.unpack(frame);
            check(decoded.topic == topic && decoded.data == sample);
            check(frame.value<std::string>("source_id") == metadata.source_id);
            check(frame.value<std::string>("source_role")
                  == metadata.source_role);
            check(frame.value<std::string>("run_id").empty());
            const auto audience = frame.value<Data>("audience");
            const auto destinations = audience.value<Data>("destination_ids");
            for (size_t index = 0; index < metadata.destination_ids.size();
                 ++index) {
                check(destinations.value<std::string>(
                              static_cast<uint32_t>(index + 1))
                      == metadata.destination_ids[index]);
            }
            const auto key = boundary_codec.unpack_key(
                    boundary_codec.key_frame(topic, metadata));
            check(key.instance_id == metadata.instance_id);
        }
        const auto invalid = [&](const std::string &key,
                                 const std::string &value) {
            auto next = properties;
            next[key] = value;
            rejected([&] { act_rs::GatewayModel bad(next); });
        };
        invalid("binding.command.topic_name", "DeviceCommands");
        invalid("route_role", "tx");
        invalid("route_role", "rx");
        invalid("route_topic", "DeviceCommands");
        invalid("auto_discover", "false");
        invalid("receive_policy", "bogus");
        invalid("wan_contract", "three_topic_union");
        invalid("wan_contract", "two_topic_union");
        invalid("node", "DeviceGateway");
        invalid("router", "");
        invalid("router", "Robot_30/gateway");
        invalid("destination_field", "");
        invalid("destination_field", "header.target");
        invalid("teams", "SEARCH,SEARCH");
        invalid("teams", "SEARCH, SQUAD_1");
        invalid("teams", "a,b,c,d,e,f,g,h,i,j,k,l,m,n,o,p");
        {
            auto startup = properties;
            startup["teams"] = "SEARCH,SQUAD_1";
            act_rs::GatewayModel robot(startup);
            robot.register_discovered_topic("Orders", "Event", false, 1);
            check(robot.active_teams() == std::vector<std::string>({ "SEARCH", "SQUAD_1" }));
            robot.update_teams({ "RESCUE" });
            check(robot.receive_filter("High_Event").parameters
                  == std::vector<std::string>({ "'DeviceGateway'", "'RESCUE'" }));
            robot.update_teams({});
            check(robot.active_teams().empty());
            check(robot.subscriptions().at("Orders").interest.destination_ids
                  == std::vector<std::string>{ "DeviceGateway" });
        }
        invalid("lan_domain", "30");
        invalid("wan_domain", "200");
        invalid("async_bandwidth_bps", "99999999999999999999");
        invalid("topics.High_Event", "$(UNRESOLVED)");
        invalid("admin_participant", "wan");
        // Verify generic per-source subscriptions, TX publication gating, and
        // low-rate bandwidth
        {
            auto dyn = model;
            GatewaySubscription sub;
            sub.topic_name = "DeviceCommands";
            sub.enabled = true;
            sub.all_sources = false;
            sub.source_nodes.push_back("Control_20");
            dyn.apply_subscriptions({ sub }, false);
            const auto expr = dyn.receive_filter("High_Event").expression;
            check(expr.find("source_id = %") != std::string::npos);
            sub.source_nodes.clear();
            auto invalid_sub = sub;
            invalid_sub.topic_name = "NotDiscovered";
            invalid_sub.source_nodes.push_back("bad'node");
            rejected([&] { dyn.apply_subscriptions({ sub, invalid_sub }, true); });
            check(dyn.receive_filter("High_Event").expression == expr);
            dyn.apply_subscriptions({ sub }, false);
            check(!dyn.subscriptions().at("DeviceCommands").enabled);
            check(dyn.subscriptions().at("DeviceUpdates").enabled);
            sub.all_sources = true;
            dyn.apply_subscriptions({ sub }, true);
            check(dyn.subscriptions().at("DeviceCommands").enabled);
            check(!dyn.subscriptions().at("DeviceUpdates").enabled);
            check(dyn.receive_filter("High_Event").expression.find("source_id = %")
                  == std::string::npos);

            dyn.apply_publications({ }, true);
            check(enabled_count(dyn.publications()) == 0);
            GatewayPublication updates;
            updates.topic_name = "DeviceUpdates";
            updates.enabled = true;
            updates.min_separation_ms = 500;
            updates.audience_scope = "control";
            updates.wan_channel = "High_Periodic";
            auto commands = updates;
            commands.topic_name = "DeviceCommands";
            commands.wan_channel = "Low_Event";
            rejected([&] { dyn.apply_publications({ updates, commands }, true); });
            check(enabled_count(dyn.publications()) == 0);
            check(dyn.tx_min_separation_ms("DeviceUpdates") == 0);
            check(dyn.channel("DeviceUpdates") == "Low_Periodic");
            check(dyn.publications().at("DeviceUpdates").audience == "global");
            rejected([&] { dyn.metadata("DeviceUpdates"); });
            commands.min_separation_ms = -1;
            const auto rates = dyn.apply_publications({ updates, commands }, true);
            check(rates.size() == 1 && rates.at("DeviceUpdates") == 500);
            check(dyn.channel("DeviceUpdates") == "High_Periodic");
            check(dyn.metadata("DeviceUpdates").control);
            check(enabled_count(dyn.publications()) == 2);
            // TX and RX share a channel. Neither direction may carry an
            // existing Periodic separation onto an Event channel.
            auto move = updates;
            move.wan_channel = "High_Event";
            move.min_separation_ms = -1;
            rejected([&] { dyn.apply_publications({ move }, false); });
            auto rx_move = sub;
            rx_move.topic_name = updates.topic_name;
            rx_move.wan_channel = move.wan_channel;
            rejected([&] { dyn.apply_subscriptions({ rx_move }, false); });
            check(dyn.channel(updates.topic_name) == "High_Periodic");
            auto cleared = dyn;
            move.min_separation_ms = 0;
            cleared.apply_publications({ move }, false);
            check(cleared.channel(move.topic_name) == "High_Event");
            check(cleared.tx_min_separation_ms(move.topic_name) == 0);
            dyn.set_bandwidth_bps(256000);
            check(dyn.async_bandwidth_bps == 256000);
            rejected([&] { dyn.set_bandwidth_bps(0); });
            rejected([&] { dyn.set_bandwidth_bps(1000); });
            check(dyn.tx_min_separation_ms("DeviceUpdates") == 500);
            updates.min_separation_ms = 0;
            check(dyn.apply_publications({ updates }, false).at("DeviceUpdates") == 0);
            check(dyn.tx_min_separation_ms("DeviceUpdates") == 0);
            check(enabled_count(dyn.publications()) == 2);
        }
        auto meta = model.metadata("DeviceCommands");
        meta.instance_id = "0123456789abcdef";
        rejected([&] { codec.pack("DeviceCommands", status, meta); });
        Data assignable(types->type("WrongCommand"));
        rejected([&] { codec.pack("DeviceCommands", assignable, meta); });
        auto frame = codec.pack("DeviceCommands", command, meta);
        frame.value<std::string>("original_topic", "DeviceUpdates");
        rejected([&] { codec.unpack(frame); });
        frame.value<std::string>("original_topic", "Unknown");
        rejected([&] { codec.unpack(frame); });

        // Auto-discover model + binary WanFrame dynamic type registration checks.
        {
            Properties auto_props { { "version", "1" },
                                    { "types_uri", argv[2] },
                                    { "role", "platform" },
                                    { "router", "Platform_30" },
                                    { "receive_policy", "dynamic" },
                                    { "wan_contract", "six_channel" },
                                    { "monitoring", "true" } };
            act_rs::GatewayModel auto_model(auto_props);
            router::WanCodec bin_codec(infrastructure, true);
            check(auto_model.config.routes.empty());
            bin_codec.register_dynamic_type(
                    "DeviceCommands",
                    "DeviceCommand",
                    types->type("DeviceCommand"));
            bin_codec.register_dynamic_type(
                    "DeviceUpdates",
                    "DeviceStatus",
                    types->type("DeviceStatus"));
            // Idempotent same-type registration succeeds (e.g. TX + RX attach).
            bin_codec.register_dynamic_type(
                    "DeviceCommands",
                    "DeviceCommand",
                    types->type("DeviceCommand"));
            // Conflicting type registration on the same topic is rejected.
            rejected([&] {
                bin_codec.register_dynamic_type(
                        "DeviceCommands",
                        "DeviceStatus",
                        types->type("DeviceStatus"));
            });

            check(auto_model.register_discovered_topic("DeviceCommands", "Event", true));
            check(auto_model.register_discovered_topic("DeviceUpdates", "Periodic", false));
            // Auto-discovered TX and RX topics populate `config.routes` for
            // health & dashboard status reporting (`n_routes` == 2).
            check(auto_model.config.routes.size() == 2);
            check(auto_model.config.routes[0].route_name == "DeviceCommands.tx");
            check(auto_model.config.routes[1].route_name == "DeviceUpdates.rx");

            // Round-trip pack/unpack of a dynamically registered type over binary WanFrame
            // using the LAN DDS InstanceHandle key hash directly as WanFrame.instance_id.
            auto bin_meta = auto_model.metadata("DeviceCommands");
            rejected([&] {
                (void)bin_codec.pack("DeviceCommands", command, bin_meta);
            });
            bin_meta.instance_id = "0102030405060708090a0b0c0d0e0f10";
            const auto bin_frame =
                    bin_codec.pack("DeviceCommands", command, bin_meta);
            check(bin_frame.value<std::string>("instance_id")
                  == bin_meta.instance_id);
            const auto bin_decoded = bin_codec.unpack(bin_frame);
            check(bin_decoded.topic == "DeviceCommands"
                  && bin_decoded.source_id == bin_meta.source_id
                  && bin_decoded.instance_id == bin_meta.instance_id
                  && bin_decoded.data == command);
            const auto bin_key = bin_codec.unpack_key(
                    bin_codec.key_frame("DeviceCommands", bin_meta));
            check(bin_key.topic == "DeviceCommands"
                  && bin_key.source_id == bin_meta.source_id
                  && bin_key.instance_id == bin_meta.instance_id);

            // A lifecycle frame identifies the WAN instance only. The local
            // writer handle cannot be looked up with this empty application key.
            check(bin_key.data.value<std::string>("request_id").empty());

            auto_model.update_teams({ "TEAM_A" });
            GatewaySubscription sub;
            sub.topic_name = "DeviceUpdates";
            sub.audience_scope = "teams";
            sub.enabled = true;
            sub.all_sources = false;
            sub.source_nodes.push_back("Platform_31");
            auto_model.apply_subscriptions({ sub }, false);
            const auto rx_filter = auto_model.receive_filter("Low_Periodic");
            check(rx_filter.expression.find(
                          "(original_topic = 'DeviceUpdates' AND (source_id = %2))")
                  != std::string::npos);
            check(rx_filter.parameters.size() == 3
                  && rx_filter.parameters[0] == "'Platform_30'"
                  && rx_filter.parameters[1] == "'TEAM_A'"
                  && rx_filter.parameters[2] == "'Platform_31'");

            // Endpoint rediscovery must preserve policy and the installed
            // source restriction. An explicit disable must also survive rediscovery.
            check(!auto_model.register_discovered_topic("DeviceUpdates", "Periodic", false));
            const auto reattached = auto_model.receive_filter("Low_Periodic");
            check(reattached.expression == rx_filter.expression
                  && reattached.parameters == rx_filter.parameters);
            auto disabled = auto_model;
            sub.enabled = false;
            disabled.apply_subscriptions({ sub }, false);
            check(!disabled.register_discovered_topic("DeviceUpdates", "Periodic", false));
            check(!disabled.subscriptions().at("DeviceUpdates").enabled);
            check(disabled.receive_filter("Low_Periodic").expression.find("DeviceUpdates")
                  == std::string::npos);

            // Startup topics.<Channel> (exact + wildcard) and global periodic_min_separation_ms (Periodic only)
            auto ch_props = auto_props;
            ch_props["topics.High_Event"] = ",DeviceCommands,,";
            ch_props["topics.High_State"] = "DeviceConfig,Sensor[12]Status";
            ch_props["topics.High_Periodic"] = "DeviceUpdates";
            ch_props["topics.Low_Periodic"] = "Sensor*Status,Sensor1Status";
            ch_props["periodic_min_separation_ms"] = "1000";
            act_rs::GatewayModel ch_model(ch_props);
            check(ch_model.register_discovered_topic(
                    "DeviceCommands", "Event", true));
            check(ch_model.register_discovered_topic(
                    "DeviceConfig", "State", true));
            check(ch_model.register_discovered_topic(
                    "DeviceUpdates", "Periodic", true));
            check(ch_model.register_discovered_topic(
                    "SensorPowerStatus", "Event", true));
            check(ch_model.register_discovered_topic("Sensor1Status", "Event", true));
            check(ch_model.register_discovered_topic("Sensor2Status", "Event", true));
            check(ch_model.channel("Sensor1Status") == "Low_Periodic"); // exact wins
            check(ch_model.channel("Sensor2Status") == "High_State");   // first glob wins
            check(std::string(ch_model.channel("DeviceCommands")) == "High_Event");
            check(ch_model.tx_min_separation_ms("DeviceCommands") == 0u);  // Event never throttled
            check(std::string(ch_model.channel("DeviceConfig")) == "High_State");
            check(ch_model.tx_min_separation_ms("DeviceConfig") == 0u);    // State never throttled
            check(std::string(ch_model.channel("DeviceUpdates")) == "High_Periodic");
            check(ch_model.tx_min_separation_ms("DeviceUpdates") == 1000u);
            check(std::string(ch_model.channel("SensorPowerStatus")) == "Low_Periodic");
            check(ch_model.tx_min_separation_ms("SensorPowerStatus") == 1000u);
            // Discovering the other direction cannot reinstate a cleared rate.
            GatewayPublication full_rate;
            full_rate.topic_name = "DeviceUpdates";
            full_rate.enabled = true;
            full_rate.min_separation_ms = 0;
            ch_model.apply_publications({ full_rate }, false);
            check(ch_model.register_discovered_topic("DeviceUpdates", "Periodic", false));
            check(ch_model.tx_min_separation_ms("DeviceUpdates") == 0);
            check(ch_model.register_discovered_topic("SensorLate", "Periodic", false));
            check(ch_model.tx_min_separation_ms("SensorLate") == 0);
            check(ch_model.register_discovered_topic("SensorLate", "Periodic", true));
            check(ch_model.tx_min_separation_ms("SensorLate") == 1000);

            // Whitespace around commas (RS does not trim) and duplicate channel assignments must be rejected.
            rejected([&] {
                auto bad = auto_props;
                bad["topics.High_Event"] = "DeviceCommands, OtherTopic";
                act_rs::GatewayModel m(bad);
            });
            rejected([&] {
                auto bad = auto_props;
                bad["topics.High_Event"] = "DeviceCommands";
                bad["topics.Low_Periodic"] = "DeviceCommands";
                act_rs::GatewayModel m(bad);
            });
        }
        std::puts(
                "auto-route registry/model/codec checks passed (no DDS "
                "entities)");
        return 0;
    } catch (const std::exception &error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 1;
    }
}
