#pragma once

#include "config/RouteConfigParser.hpp"
#include "core/WanInterests.hpp"
#include <functional>
#include <set>

namespace act_rs {

std::string diagnostic_message(const std::string& message);
std::string lan_participant_identity(const std::string& node, const std::string& router_name,
                                     const std::string& participant);

struct Binding {
    std::string topic;
    std::string participant;
    std::string qos;
    bool enabled;
    router::WanInterest interest;
};

struct SourceSubscription {
    bool all_sources = true;
    std::set<std::string> source_nodes;
    bool operator==(const SourceSubscription& other) const {
        return all_sources == other.all_sources && source_nodes == other.source_nodes;
    }
    bool operator!=(const SourceSubscription& other) const { return !(*this == other); }
};

class GatewayModel {
public:
    explicit GatewayModel(const std::map<std::string, std::string>& properties);
    GatewayModel(const std::string& path, const std::string& role,
                 const std::string& node, const std::string& name,
                 const std::vector<std::string>& teams = {});
    router::WanMetadata metadata(const std::string& topic,
                                const dds::core::xtypes::DynamicData& data) const;
    router::WanReceiveFilter receive_filter(const std::string& family) const;
    std::string profile(const std::string& alias, bool reader) const;
    int publication_priority(const std::string& topic) const;
    bool three_topic() const;
    bool six_topic() const;
    std::string health_family() const;
    std::string config_family() const;
    bool is_state_family(const std::string& family) const;
    bool is_periodic_family(const std::string& family) const;
    bool is_event_family(const std::string& family) const;
    std::vector<std::string> families() const;
    router::WanMapping transport_mapping(const std::string& topic) const;
    std::string transport_type(const std::string& family) const;
    std::vector<router::WanMapping> codec_mappings() const;
    std::string input_port(const std::string& topic) const;
    std::string output_port(const std::string& topic) const;
    std::string audience_scope(const std::string& topic, bool source) const;
    void update_teams(const std::vector<std::string>& teams);
    void set_subscriptions(const std::vector<std::string>& topics);
    void set_source_subscriptions(const std::map<std::string, SourceSubscription>& subs,
                                  bool replace_all = false);
    void set_source_subscription(const std::string& topic, const std::string& source, bool enabled);
    void set_publications(const std::vector<std::string>& topics);
    void set_topic_priority(const std::string& topic, const std::string& priority);
    void set_bandwidth_bps(uint32_t bps);
    void set_topic_min_separation_ms(const std::string& topic, uint32_t min_separation_ms);
    uint32_t tx_min_separation_ms(const std::string& topic) const;
    std::vector<std::string> active_teams() const;
    std::map<std::string, SourceSubscription> active_subscriptions() const;
    std::vector<std::string> active_publications() const;
    SourceSubscription subscription_state(const std::string& topic) const;
    void apply_filters(GatewayModel next,
        const std::function<void(const std::string&, const router::WanReceiveFilter&)>& apply);
    std::string receive_profile() const { return "dynamic"; }
    std::string receive_filter_error;
    std::map<std::string, std::string> properties() const;

    router::RouteConfig config;
    router::ParticipantState wan;
    std::map<std::string, std::vector<Binding>> sources;
    std::map<std::string, std::vector<Binding>> destinations;
    std::map<std::string, std::string> topic_priorities;
    std::map<std::string, std::string> periodic_input_profiles;
    uint32_t async_bandwidth_bps = 4000000;

private:
    bool explicit_ = false;
    std::map<std::string, SourceSubscription> source_filters_;
    std::map<std::string, uint32_t> tx_min_separation_ms_;
    std::map<std::string, std::string> input_ports_, output_ports_;
    std::map<std::string, std::string> binding_ids_;
    std::map<std::string, std::string> source_recipients_, destination_recipients_;
    std::map<std::string, router::WanMapping> custom_mappings_;
    std::map<std::string, std::string> custom_families_;
    void validate_interests() const;
};

} // namespace act_rs
