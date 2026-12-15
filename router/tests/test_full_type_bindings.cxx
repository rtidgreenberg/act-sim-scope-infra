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

#include "GatewayModel.hpp"

#include <cstdio>
#include <functional>

using Data = dds::core::xtypes::DynamicData;
using Properties = std::map<std::string, std::string>;

static void check(bool result)
{
    if (!result)
        throw std::runtime_error("full-type binding check failed");
}

static void rejected(const std::function<void()> &operation)
{
    try {
        operation();
    } catch (const std::exception &) {
        return;
    }
    throw std::runtime_error("invalid full-type binding accepted");
}

int main(int argc, char **argv)
{
    if (argc != 2 && argc != 3)
        return 2;
    try {
        Properties properties { { "version", "1" },
                                { "types_uri", argv[1] },
                                { "node", "DeviceGateway" },
                                { "role", "platform" },
                                { "router", "rs" },
                                { "receive_policy", "static" },
                                { "wan_contract", "six_channel" },
                                { "monitoring", "false" },
                                { "admin_participant", "lan" },
                                { "lan_participant", "lan" },
                                { "lan_domain", "103" },
                                { "wan_participant", "wan" },
                                { "wan_domain", "102" } };
        const auto add = [&](const std::string &id,
                             const std::string &topic,
                             const std::string &type,
                             const std::string &branch,
                             const std::string &key,
                             const std::string &channel) {
            const auto prefix = "binding." + id + ".";
            for (const auto &entry :
                 Properties { { "topic_name", topic },
                              { "type", type },
                              { "branch", branch },
                              { "instance_id", key },
                              { "channel", channel },
                              { "tx.port", "input_" + id },
                              { "tx.recipients", "global" },
                              { "rx.port", "output_" + id },
                              { "rx.recipients", "global" } }) {
                properties[prefix + entry.first] = entry.second;
            }
        };
        add("command",
            "DeviceCommands",
            "DeviceCommand",
            "device_command",
            "request_id",
            "event_high");
        add("status",
            "DeviceUpdates",
            "DeviceStatus",
            "device_status",
            "device_id",
            "periodic_normal");
        act_rs::GatewayModel model(properties);
        dds::core::QosProvider types(argv[1]);
        router::WanCodec codec(types, model.codec_mappings(), true);
        check(codec.mapping("DeviceCommands").discriminator == 41);
        check(codec.mapping("DeviceUpdates").discriminator == 73);
        check(model.transport_mapping("DeviceUpdates").family
              == "Low_Periodic");
        check(model.publication_priority("DeviceCommands") == 600);
        check(model.receive_filter("High_Event")
                      .expression.find("DeviceCommands")
              != std::string::npos);
        check(model.receive_filter("Low_Periodic")
                      .expression.find("DeviceUpdates")
              != std::string::npos);
        check(model.receive_filter("Low_State")
                      .expression.find("original_topic = ''")
              != std::string::npos);
        check(act_rs::GatewayModel(model.properties()).properties()
              == model.properties());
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
            const auto metadata = model.metadata(entry.first, entry.second);
            check(metadata.source_id == "DeviceGateway" && metadata.global);
            const auto frame = codec.pack(entry.first, entry.second, metadata);
            const auto decoded = codec.unpack(frame);
            check(decoded.topic == entry.first && decoded.data == entry.second);
            auto key = codec.unpack_key(
                    codec.key_frame(entry.first, entry.second, metadata));
            const auto field = codec.mapping(entry.first).instance_field;
            check(key.data.value<std::string>(field)
                  == entry.second.value<std::string>(field));
            auto wrong = frame;
            wrong.value<std::string>("instance_id", "wrong");
            rejected([&] { codec.unpack(wrong); });
            wrong = frame;
            wrong.value<uint32_t>("schema_version", 99);
            rejected([&] { codec.unpack(wrong); });
            wrong = frame;
            wrong.value<std::string>("source_id", "");
            rejected([&] { codec.unpack(wrong); });
            wrong = frame;
            {
                auto payload = wrong.loan_value("payload");
                auto value = payload.get().loan_value(
                        codec.mapping(entry.first).branch);
                value.get().value<std::string>(field, "wrong-payload-key");
            }
            rejected([&] { codec.unpack(wrong); });
        }
        {
            auto next = properties;
            next["binding.command.topic_name"] = "devices.commands";
            // Deliberately reuse an ACT topic as an unrelated local binding ID.
            for (const auto &entry : properties) {
                const std::string prefix = "binding.status.";
                if (entry.first.compare(0, prefix.size(), prefix) != 0)
                    continue;
                next.erase(entry.first);
                next["binding.Mission."
                     + entry.first.substr(prefix.size())] = entry.second;
            }
            act_rs::GatewayModel dotted(next);
            const auto saved = dotted.properties();
            check(saved.at("binding.command.topic_name")
                  == "devices.commands");
            check(saved.at("binding.Mission.topic_name")
                  == "DeviceUpdates");
            check(act_rs::GatewayModel(saved).properties() == saved);
        }
        {
            auto next = properties;
            const std::string topic(255, 't');
            next["node"] = std::string(255, 'n');
            next["binding.command.topic_name"] = topic;
            act_rs::GatewayModel boundary(next);
            router::WanCodec boundary_codec(types, boundary.codec_mappings());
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
            auto metadata = boundary.metadata(topic, sample);
            metadata.source_role = std::string(255, 'r');
            metadata.run_id = std::string(255, 'a');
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
            check(frame.value<std::string>("run_id") == metadata.run_id);
            const auto audience = frame.value<Data>("audience");
            const auto destinations = audience.value<Data>("destination_ids");
            for (size_t index = 0; index < metadata.destination_ids.size();
                 ++index) {
                check(destinations.value<std::string>(
                              static_cast<uint32_t>(index + 1))
                      == metadata.destination_ids[index]);
            }
            const auto key = boundary_codec.unpack_key(
                    boundary_codec.key_frame(topic, sample, metadata));
            check(key.data.value<std::string>("request_id")
                  == sample.value<std::string>("request_id"));
        }
        const auto invalid = [&](const std::string &key,
                                 const std::string &value) {
            auto next = properties;
            next[key] = value;
            rejected([&] { act_rs::GatewayModel bad(next); });
        };
        invalid("binding.command.type", "MissingType");
        invalid("binding.command.instance_id", "missing_key");
        invalid("binding.command.instance_id", "opcode");
        invalid("binding.command.topic_name", "DeviceUpdates");
        invalid("binding.command.tx.port", "input_status");
        invalid("binding.command.tx.recipients", "invalid_scope");
        invalid("binding.command.channel", "invalid_channel");
        invalid("receive_policy", "bogus");
        invalid("wan_contract", "three_topic_union");
        invalid("wan_contract", "two_topic_union");
        invalid("node", "");
        // Verify generic per-source subscriptions, TX publication gating, and
        // low-rate bandwidth
        {
            auto dyn = model;
            rejected([&] {
                dyn.set_source_subscription(
                        "DeviceCommands",
                        "Control_20",
                        false);
            });
            dyn.set_source_subscription("DeviceCommands", "Control_20", true);
            const auto expr = dyn.receive_filter("High_Event").expression;
            check(expr.find("source_id = %") != std::string::npos);
            dyn.set_source_subscription("DeviceCommands", "Control_20", false);
            check(!dyn.active_subscriptions().count("DeviceCommands"));
            dyn.set_publications({ });
            check(dyn.active_publications().empty());
            dyn.set_publications({ "DeviceCommands", "DeviceUpdates" });
            check(dyn.active_publications().size() == 2);
            dyn.set_bandwidth_bps(256000);
            check(dyn.async_bandwidth_bps == 256000);
            rejected([&] { dyn.set_bandwidth_bps(0); });
            rejected([&] { dyn.set_bandwidth_bps(1000); });
            dyn.set_topic_min_separation_ms("DeviceUpdates", 500);
            check(dyn.tx_min_separation_ms("DeviceUpdates") == 500);
            dyn.set_topic_min_separation_ms("DeviceUpdates", 0);
            check(dyn.tx_min_separation_ms("DeviceUpdates") == 0);
            rejected([&] {
                dyn.set_topic_min_separation_ms("DeviceCommands", 500);
            });
        }
        auto mappings = model.codec_mappings();
        mappings.front().discriminator += 1;
        rejected([&] { router::WanCodec bad(types, mappings); });
        mappings = model.codec_mappings();
        mappings.push_back(mappings.front());
        rejected([&] { router::WanCodec bad(types, mappings); });
        rejected([&] { router::WanCodec bad(types, { }); });
        rejected([&] {
            codec.pack(
                    "DeviceCommands",
                    status,
                    model.metadata("DeviceUpdates", status));
        });
        Data assignable(types->type("WrongCommand"));
        assignable.value<std::string>("request_id", "request-9");
        rejected([&] {
            codec.pack(
                    "DeviceCommands",
                    assignable,
                    model.metadata("DeviceCommands", command));
        });
        auto frame = codec.pack(
                "DeviceCommands",
                command,
                model.metadata("DeviceCommands", command));
        frame.value<std::string>("original_topic", "DeviceUpdates");
        rejected([&] { codec.unpack(frame); });
        frame.value<std::string>("original_topic", "Unknown");
        rejected([&] { codec.unpack(frame); });

        // Auto-discover model + binary WanFrame dynamic type registration checks.
        if (argc == 3) {
            Properties auto_props { { "version", "1" },
                                    { "types_uri", argv[2] },
                                    { "node", "Platform_30" },
                                    { "role", "platform" },
                                    { "router", "platform-30-gateway" },
                                    { "receive_policy", "dynamic" },
                                    { "wan_contract", "six_channel" },
                                    { "monitoring", "true" },
                                    { "auto_discover", "true" },
                                    { "admin_participant", "lan" },
                                    { "lan_participant", "lan" },
                                    { "lan_domain", "30" },
                                    { "wan_participant", "wan" },
                                    { "wan_domain", "200" } };
            act_rs::GatewayModel auto_model(auto_props);
            dds::core::QosProvider bin_types(argv[2]);
            router::WanCodec bin_codec(
                    bin_types,
                    auto_model.codec_mappings(),
                    true);
            check(bin_codec.is_binary());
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

            check(auto_model.register_discovered_topic(
                    "DeviceCommands",
                    "DeviceCommand",
                    "Event",
                    "normal",
                    true,
                    "global",
                    true));
            check(auto_model.register_discovered_topic(
                    "DeviceUpdates",
                    "DeviceStatus",
                    "Periodic",
                    "normal",
                    false,
                    "teams",
                    true));
            // Auto-discovered TX and RX topics populate `config.routes` for
            // health & dashboard status reporting (`n_routes` == 2).
            check(auto_model.config.routes.size() == 2);
            check(auto_model.config.routes[0].route_name == "DeviceCommands.tx");
            check(auto_model.config.routes[1].route_name == "DeviceUpdates.rx");

            // Round-trip pack/unpack of a dynamically registered type over binary WanFrame
            // using the LAN DDS InstanceHandle key hash directly as WanFrame.instance_id.
            auto bin_meta = auto_model.metadata("DeviceCommands", command);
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

            auto_model.update_teams({ "TEAM_A" });
            auto_model.set_source_subscription(
                    "DeviceUpdates",
                    "Platform_31",
                    true);
            const auto rx_filter = auto_model.receive_filter("Low_Periodic");
            check(rx_filter.expression.find(
                          "(original_topic = 'DeviceUpdates' AND (source_id = %2))")
                  != std::string::npos);
            check(rx_filter.parameters.size() == 3
                  && rx_filter.parameters[0] == "'Platform_30'"
                  && rx_filter.parameters[1] == "'TEAM_A'"
                  && rx_filter.parameters[2] == "'Platform_31'");

            // Startup topics.<Channel> (exact + wildcard), global periodic_min_separation_ms
            // (Periodic only), and log.*
            auto ch_props = auto_props;
            ch_props["topics.High_Event"] = "DeviceCommands";
            ch_props["topics.High_State"] = "DeviceConfig";
            ch_props["topics.High_Periodic"] = "DeviceUpdates";
            ch_props["topics.Low_Periodic"] = "Sensor*Status";
            ch_props["periodic_min_separation_ms"] = "1000";
            ch_props["log.dds_verbosity"] = "WARNING";
            ch_props["log.categories"] = "user=STATUS_LOCAL,discovery=WARNING";
            ch_props["log.print_format"] = "TIMESTAMPED";
            ch_props["log.file"] = "/tmp/gw_test";
            ch_props["log.max_bytes"] = "1048576";
            ch_props["log.max_files"] = "3";
            act_rs::GatewayModel ch_model(ch_props);
            check(ch_model.register_discovered_topic(
                    "DeviceCommands", "DeviceCommand", "Event", "normal", true, "global", true));
            check(ch_model.register_discovered_topic(
                    "DeviceConfig", "DeviceCfg", "State", "normal", true, "global", true));
            check(ch_model.register_discovered_topic(
                    "DeviceUpdates", "DeviceStatus", "Periodic", "normal", true, "global", true));
            check(ch_model.register_discovered_topic(
                    "SensorPowerStatus", "SensorStatus", "Periodic", "normal", true, "global", true));
            check(std::string(ch_model.transport_mapping("DeviceCommands").family) == "High_Event");
            check(ch_model.tx_min_separation_ms("DeviceCommands") == 0u);  // Event never throttled
            check(std::string(ch_model.transport_mapping("DeviceConfig").family) == "High_State");
            check(ch_model.tx_min_separation_ms("DeviceConfig") == 0u);    // State never throttled
            check(std::string(ch_model.transport_mapping("DeviceUpdates").family) == "High_Periodic");
            check(ch_model.tx_min_separation_ms("DeviceUpdates") == 1000u);
            check(std::string(ch_model.transport_mapping("SensorPowerStatus").family) == "Low_Periodic");
            check(ch_model.tx_min_separation_ms("SensorPowerStatus") == 1000u);
            check(ch_model.logging.dds_verbosity == "WARNING"
                  && ch_model.logging.print_format == "TIMESTAMPED"
                  && ch_model.logging.file == "/tmp/gw_test"
                  && ch_model.logging.max_bytes == 1048576u
                  && ch_model.logging.max_files == 3u
                  && ch_model.logging.categories.size() == 2);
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
                "full-type registry/model/codec checks passed (no DDS "
                "entities)");
        return 0;
    } catch (const std::exception &error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 1;
    }
}
