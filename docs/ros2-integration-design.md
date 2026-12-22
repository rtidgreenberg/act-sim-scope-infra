# ROS 2 integration: preserving robot identity at C2

**Status:** proposed [Phase 10 integration spike](roadmap.md#ros-2-integration).
No gateway or ROS 2 interoperability results are claimed yet.

## The problem

Robot 30 and robot 31 each publish standard, unkeyed `nav_msgs/msg/Odometry`
on `/odom` in separate ROS 2 domains. The operator at command and control
(C2) needs both robots' latest positions, even if one publishes more often
or goes offline. Republishing both streams on one unkeyed C2 topic gives
subscribers no per-robot DDS instance to retain or dispose independently.
Changing the topic and type names alone does not fix this.

Keep robot applications and message definitions unchanged. The existing
[WAN envelope](../example/datamodel/ActTypes.idl) keys samples by `source_id`,
`original_topic` and `instance_id`. Require a unique, stable source ID per
robot. If several robots share a gateway identity, resolve their identities
before aggregation; the envelope alone cannot distinguish them.

## Select the output per C2 route

| Mode | Example C2 output | Consumer and tradeoff |
|---|---|---|
| Keyed fleet topic | `FleetOdometry`, keyed by `platform_id` | DDS-native C2 readers get one topic with independent robot instances. Readers must understand the wrapper. |
| ROS 2 namespace | `/robot_30/odom`, `/robot_31/odom` | Standard ROS 2 subscribers retain the original message type and select a namespace or remap. Topic and endpoint counts grow with the fleet. |
| Both | Both outputs above | Support mixed consumers when explicitly requested. Measure the extra LAN cost and prevent re-export loops. |

Keep existing pass-through behavior for routes that do not opt in. Generate
outputs at C2 only, without adding a WAN channel or changing the wire schema.
For robot-to-robot forwarding, first test preserving existing ROS 2 DDS names
and payloads without a wrapper.

### Keyed output

Illustrative IDL, using the original message as a nested member:

```idl
struct FleetOdometry {
    @key string platform_id;
    nav_msgs::msg::Odometry data;
};
```

Populate `platform_id` from the envelope's `source_id`, not the receiving
gateway, writer GUID or a payload field. Copy the complete original sample.
Use one wrapper per configured source topic and compatible message schema.
For already-keyed input, preserve the original instance identity alongside
the robot ID or reject aggregation; never silently merge distinct instances.

Prototype generating the wrapper from the original DDS `DynamicType` and
creating a Routing Service output with a stable type name. The binary WAN
payload does not distribute application schemas. Test a cold C2 start with
no local ROS publisher: determine whether local discovery supplies a complete
type or a preloaded schema is required. Report missing or conflicting types
explicitly. Compare generated wrappers with predeclared IDL as a fallback.

The [gateway receive path](../router/src/GatewayProcessor.cxx) currently
writes the decoded sample to the original topic. A separate lookup entry
per WAN source does not create independent instances on an unkeyed output.
Verify that dispose and unregister target only the originating robot's
wrapper instance or namespaced output, including after restart and revival.

### Automatic ROS 2 topic and type name mangling

For ordinary publish/subscribe traffic, verify both names independently:

| Native DDS input | Expected ROS 2 DDS wire name |
|---|---|
| Topic `odom` | `rt/odom` |
| Namespaced topic `robot_30/odom` | `rt/robot_30/odom` |
| Type `nav_msgs::msg::Odometry` | `nav_msgs::msg::dds_::Odometry_` |

Start with the names actually advertised by ROS 2, such as `rt/odom` and
`nav_msgs::msg::dds_::Odometry_`. For namespaced output, generate
`rt/robot_30/odom` exactly once. Reject namespace collisions.

For native DDS names that need ROS 2 translation, evaluate an opt-in
[LAN participant profile](../router/config/gateway.xml) selected through
`LAN_QOS_PROFILE`. In [external QoS XML](../example/qos/act_qos_profiles.xml),
set `dds.ros.enable_interoperability=true` and explicitly set
`dds.ros.use_mangled_names_as_default=true` for ROS 2 primary wire names.
The participant setting covers its endpoints; DataReader and DataWriter
overrides allow exceptions on a mixed LAN. This is not per-topic `TopicQos`.
Keep WAN and unrelated administrative endpoints unchanged. Test auto-route
filter matching and check for double prefixes or type mangling before adoption.
Aliasing does not convert incompatible message layouts.

References: [RTI 7.7 property reference](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/manuals/connext_dds_professional/properties_reference/property_full.html#dds-ros)
and [ROS 2 alias configuration](https://community.rti.com/static/documentation/ros/lyrical/configuring_aliasing.html).

## Acceptance checks

1. Run two isolated robot domains and one C2 domain. Publish distinct `/odom`
   samples at different rates. Verify exact payloads, two independent keyed
   instances and two correctly separated ROS 2 namespaces with no duplicates.
2. With latest-per-instance history, update robot 30 repeatedly. Verify robot
   31's last sample remains available. Dispose, unregister, restart and revive
   one robot without changing the other's instance. Test late readers under
   the selected durability policy separately.
3. Compare preserved wire names and automatic aliasing with Connext, Fast DDS
   and Cyclone DDS ROS 2 middleware. Check actual subscriber delivery for
   reliable and best-effort streams, not just discovered endpoint names.
4. Test missing schemas, conflicting types and oversized messages against the
   65,536-byte WAN payload bound. Measure C2 endpoint count and traffic by mode.
   Qualify ROS graph visibility, services, actions and large images separately.
