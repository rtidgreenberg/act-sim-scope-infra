# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""HTTP and WebSocket API routes for the Connext ACT mesh dashboard."""

import asyncio
import json
import logging
import time
from pathlib import Path

from aiohttp import web

from gui.mesh_dashboard.server.emane_config import EmaneConfiguration
from gui.mesh_dashboard.server.gateway_config import (
    discover_lan_topics,
    draft_from_router_xml,
    export_bundle_tar_gz,
    validate_draft,
)
from gui.mesh_dashboard.server.platform_restart import RestartBusy, RestartExperiments
from gui.mesh_dashboard.server.traffic_metrics import validate_sample

logger = logging.getLogger(__name__)
_THIS_FILE = Path(__file__).resolve()


def build_app(bridge, static_dir: Path, *, dds_module=None,
              mission_conflict_cls=ValueError,
              emane_configuration_cls=EmaneConfiguration) -> web.Application:
    dds = dds_module
    MissionConflict = mission_conflict_cls
    app = web.Application()
    emane_configuration = emane_configuration_cls()
    restarts = RestartExperiments(bridge, _THIS_FILE.parents[3] / "debug")
    restart_revision = time.time_ns() // 1000

    def restart_version():
        return {"run_id": bridge.traffic_run_id, "revision": restart_revision}

    def restart_snapshot():
        return dict(restart_version(), experiments=restarts.snapshot())

    def restart_changed(_record):
        nonlocal restart_revision
        restart_revision = max(restart_revision + 1, time.time_ns() // 1000)
        bridge._broadcast({"type": "platform_restarts", "data": restart_snapshot()})

    restarts.on_change = restart_changed

    async def close_restarts(_app):
        await restarts.close()

    app.on_cleanup.append(close_restarts)

    async def on_startup(_app):
        bridge.loop = asyncio.get_running_loop()
        bridge.start_poll_thread()

    app.on_startup.append(on_startup)

    async def get_mesh_status(_request):
        return web.json_response(bridge.snapshot())

    async def get_mission_inventory(_request):
        return web.json_response(bridge.mission_inventory_snapshot())

    async def get_mission_commands(_request):
        return web.json_response(bridge.mission_command_snapshot())

    async def post_mission_scenario(request):
        try:
            body = await request.json()
            result = await asyncio.get_running_loop().run_in_executor(None, bridge.reveal_scenario_target, body)
        except MissionConflict as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except (dds.Exception, OSError, RuntimeError) as exc:
            logger.exception("Scenario target publication failed")
            return web.json_response({"error": str(exc)}, status=503)
        return web.json_response(result)

    async def post_mission_commands(request):
        try:
            mission_request = await request.json()
            result = await asyncio.get_running_loop().run_in_executor(
                None, bridge.write_mission_command, mission_request)
        except MissionConflict as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        status = (200 if not result["errors"] else
                  207 if any(command["published"] for command in result["commands"]) else 503)
        return web.json_response(result, status=status)

    async def post_mission_validate(request):
        try:
            body = await request.json()
            result = await asyncio.get_running_loop().run_in_executor(
                None, bridge.validate_mission_plan, body)
        except MissionConflict as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response(result)

    async def team_assignment(request):
        try:
            body = await request.json()
            platform_node = body["platform_node"]
            team_name = body.get("team_name", "")
        except (json.JSONDecodeError, KeyError):
            return web.Response(status=400, text="expected JSON {platform_node, team_name}")
        await asyncio.get_running_loop().run_in_executor(
            None, bridge.write_team_assignment, platform_node, team_name)
        return web.Response(status=204)

    async def platform_topics(request):
        try:
            if request.method == "POST":
                function, arg = bridge.set_platform_topic, await request.json()
            else:
                function, arg = bridge.platform_topics, request.query.get("platform_node")
            result = await asyncio.get_running_loop().run_in_executor(None, function, arg)
            return web.json_response(result)
        except MissionConflict as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except (dds.Exception, OSError, RuntimeError) as exc:
            return web.json_response({"error": str(exc)}, status=503)
        except (TypeError, ValueError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def get_platform_restarts(_request):
        return web.json_response(restart_snapshot(), headers={"Cache-Control": "no-store"})

    async def platform_restart(request):
        try:
            if request.method == "POST":
                if request.headers.get("Sec-Fetch-Site") == "cross-site":
                    raise web.HTTPForbidden(text="Cross-site restart requests are not allowed")
                if request.content_type != "application/json":
                    raise web.HTTPUnsupportedMediaType(text="Expected application/json")
                body = await request.json()
                if isinstance(body, dict) and body == {"all": True}:
                    result = restarts.start_all()
                    return web.json_response(dict(result, **restart_version()), status=202)
                if not isinstance(body, dict) or set(body) != {"platform_node"}:
                    raise ValueError("Expected platform_node or {\"all\": true}")
                result = restarts.start(body["platform_node"])
                return web.json_response(dict(result, **restart_version()), status=202)
            result = restarts.status(request.query.get("platform_node"))
            return web.json_response(dict(result, **restart_version()), headers={"Cache-Control": "no-store"})
        except RestartBusy as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except (TypeError, ValueError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except (RuntimeError, OSError) as exc:
            return web.json_response({"error": str(exc)}, status=503)

    async def websocket_handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        bridge.ws_clients.add(ws)
        try:
            await ws.send_json({"type": "platform_restarts", "data": restart_snapshot()})
            async for _msg in ws:
                pass  # the client never sends anything meaningful; just wait for close
        finally:
            bridge.ws_clients.discard(ws)
        return ws

    async def index(_request):
        return web.FileResponse(static_dir / "index.html")

    async def get_traffic_stats(request):
        if request.query.get("history") == "1":
            result = {"windows": bridge.traffic_snapshot(history=True)}
            if request.query.get("nodes") == "1":
                result["node_windows"] = bridge.node_rate_windows()
            return web.json_response(result)
        return web.json_response(bridge.traffic_snapshot())

    async def get_emane_stats(_request):
        return web.json_response(bridge.emane_snapshot())

    async def get_router_diagnostics(_request):
        return web.json_response(bridge.router_diagnostics_snapshot())

    async def get_link_stats(_request):
        return web.json_response(bridge.link_stats_snapshot())

    async def get_link_thresholds(_request):
        return web.json_response(bridge.link_thresholds_snapshot(), headers={"Cache-Control": "no-store"})

    async def post_link_thresholds(request):
        try:
            body = await request.json()
            result = await asyncio.get_running_loop().run_in_executor(
                None, bridge.publish_link_thresholds, body)
            return web.json_response(result)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except (dds.Exception, OSError, RuntimeError) as exc:
            return web.json_response({"error": str(exc)}, status=503)

    async def get_emane_controller(_request):
        return web.json_response(bridge.emane_controller_status())

    async def get_emane_configuration(_request):
        result = await asyncio.get_running_loop().run_in_executor(
            None, emane_configuration.snapshot)
        return web.json_response(result)

    async def post_emane_controller(request):
        try:
            body = await request.json()
            if body.get("reset_all"):
                result = bridge.reset_all_emane_impairments()
            else:
                result = bridge.set_emane_impairment(
                    body["source"], body["destination"], body.get("direction", "bidirectional"),
                    body.get("kind", "pathloss"), body)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            return web.json_response({"error": str(exc)}, status=503)
        return web.json_response(result)

    async def get_delivery_stats(request):
        try:
            window_ms = int(request.rel_url.query.get("window_ms", "30000"))
        except ValueError:
            return web.Response(status=400, text="window_ms must be an integer")
        if window_ms < 1_000 or window_ms > 60_000:
            return web.Response(status=400, text="window_ms must be between 1000 and 60000")
        if request.rel_url.query.get("scope") == "application":
            return web.json_response(bridge.application_delivery_snapshot(window_ms))
        return web.json_response(bridge.delivery_snapshot(window_ms))

    async def get_delivery_config(_request):
        return web.json_response(bridge.delivery_config)

    async def get_system_config(_request):
        return web.json_response(bridge.system_config)

    async def get_gateway_config_draft(request):
        role = request.query.get("role")
        try:
            draft = await asyncio.get_running_loop().run_in_executor(
                None, lambda: draft_from_router_xml(getattr(bridge, "router_config_path", None), role=role))
            return web.json_response(draft, headers={"Cache-Control": "no-store"})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=500)

    async def get_gateway_config_discover(_request):
        topics = await asyncio.get_running_loop().run_in_executor(
            None, discover_lan_topics, getattr(bridge, "participant", None))
        return web.json_response({"topics": topics}, headers={"Cache-Control": "no-store"})

    async def post_gateway_config_validate(request):
        try:
            draft = await request.json()
        except json.JSONDecodeError:
            return web.json_response({"valid": False, "errors": ["Expected JSON draft"]}, status=400)
        qp_cls = getattr(dds, "QosProvider", None)
        result = await asyncio.get_running_loop().run_in_executor(
            None, lambda: validate_draft(draft, qos_provider_cls=qp_cls))
        return web.json_response(result, status=200 if result["valid"] else 400)

    async def post_gateway_config_export(request):
        try:
            draft = await request.json()
        except json.JSONDecodeError:
            return web.json_response({"error": "Expected JSON draft"}, status=400)
        qp_cls = getattr(dds, "QosProvider", None)
        try:
            filename, payload = await asyncio.get_running_loop().run_in_executor(
                None, lambda: export_bundle_tar_gz(draft, qos_provider_cls=qp_cls))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.Response(
            body=payload,
            content_type="application/gzip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    async def post_gateway_config_live_control(request):
        try:
            body = await request.json()
            result = await asyncio.get_running_loop().run_in_executor(
                None, bridge.send_gateway_control, body)
            return web.json_response(result, status=200 if result["accepted"] else 409)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except (dds.Exception, OSError, RuntimeError) as exc:
            return web.json_response({"error": str(exc)}, status=503)

    async def post_traffic_stats(request):
        """Ingest per-node capture summaries and broadcast network-wide aggregates."""
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return web.Response(status=400, text="expected JSON array")
        samples = body if isinstance(body, list) else [body]
        try:
            nodes, totals = bridge.ingest_traffic(samples)
        except ValueError as exc:
            return web.Response(status=400, text=str(exc))
        for sample in nodes:
            bridge._broadcast({"type": "traffic_node_stats", "data": sample})
        for total in totals:
            bridge._broadcast({"type": "traffic_stats", "data": total})
        return web.Response(status=204)

    async def post_emane_stats(request):
        try:
            sample = await request.json()
        except json.JSONDecodeError:
            return web.Response(status=400, text="expected JSON object")
        try:
            validate_sample(sample, mac=True)
        except ValueError as exc:
            return web.Response(status=400, text=str(exc))
        node_sample = dict(sample)
        node_sample["mac_tx_bytes"] = (
            node_sample.get("mac_tx_unicast_bytes", 0) +
            node_sample.get("mac_tx_broadcast_bytes", 0))
        node_sample["mac_rx_bytes"] = (
            node_sample.get("mac_rx_unicast_bytes", 0) +
            node_sample.get("mac_rx_broadcast_bytes", 0))
        bridge._broadcast({"type": "emane_node_stats", "data": node_sample})
        aggregate = bridge.update_emane(sample)
        if aggregate:
            bridge._broadcast({"type": "emane_stats", "data": aggregate})
        return web.Response(status=204)

    app.router.add_get("/api/mesh_status", get_mesh_status)
    app.router.add_get("/api/platform_topics", platform_topics)
    app.router.add_post("/api/platform_topics", platform_topics)
    app.router.add_get("/api/platform_restart", platform_restart)
    app.router.add_get("/api/platform_restarts", get_platform_restarts)
    app.router.add_post("/api/platform_restart", platform_restart)
    app.router.add_get("/api/mission_inventory", get_mission_inventory)
    app.router.add_get("/api/mission_commands", get_mission_commands)
    app.router.add_post("/api/mission_commands", post_mission_commands)
    app.router.add_post("/api/mission_validate", post_mission_validate)
    app.router.add_post("/api/mission_scenario", post_mission_scenario)
    app.router.add_get("/api/traffic_stats", get_traffic_stats)
    app.router.add_get("/api/emane_stats", get_emane_stats)
    app.router.add_get("/api/router_diagnostics", get_router_diagnostics)
    app.router.add_get("/api/link_stats", get_link_stats)
    app.router.add_get("/api/link_thresholds", get_link_thresholds)
    app.router.add_post("/api/link_thresholds", post_link_thresholds)
    app.router.add_get("/api/emane_controller", get_emane_controller)
    app.router.add_get("/api/emane_configuration", get_emane_configuration)
    app.router.add_post("/api/emane_controller", post_emane_controller)
    app.router.add_get("/api/delivery_stats", get_delivery_stats)
    app.router.add_get("/api/delivery_config", get_delivery_config)
    app.router.add_get("/api/system_config", get_system_config)
    app.router.add_get("/api/gateway_config/draft", get_gateway_config_draft)
    app.router.add_get("/api/gateway_config/discover", get_gateway_config_discover)
    app.router.add_post("/api/gateway_config/validate", post_gateway_config_validate)
    app.router.add_post("/api/gateway_config/export", post_gateway_config_export)
    app.router.add_post("/api/gateway_config/live_control", post_gateway_config_live_control)
    app.router.add_post("/api/traffic_stats", post_traffic_stats)
    app.router.add_post("/api/emane_stats", post_emane_stats)
    app.router.add_post("/api/team_assignment", team_assignment)
    app.router.add_get("/ws", websocket_handler)
    app.router.add_get("/", index)
    app.router.add_static("/", str(static_dir))  # must be added last (catch-all for assets)

    return app
