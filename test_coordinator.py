"""Host-side polling tests without Home Assistant installed."""
import asyncio
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

import aiohttp


ROOT = pathlib.Path(__file__).parent / "custom_components" / "picow_neopixel"

STATE = {
    "is_on": True, "brightness": 40, "effect": "breathing",
    "color": {"r": 0, "g": 12, "b": 60}, "speed": 20,
}


def load_coordinator():
    """Load the coordinator with minimal HA import stubs."""
    class CoordinatorStub:
        def __init__(self, *args, **kwargs):
            self.data = {}
            self.last_update_success = True

        def async_set_updated_data(self, data):
            self.data = data
            self.last_update_success = True

        def async_set_update_error(self, error):
            self.last_update_success = False

    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = type("ConfigEntry", (), {})
    const = types.ModuleType("homeassistant.const")
    const.CONF_HOST = "host"
    const.CONF_PORT = "port"
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = type("HomeAssistant", (), {})
    client = types.ModuleType("homeassistant.helpers.aiohttp_client")
    client.async_get_clientsession = Mock()
    update_coordinator = types.ModuleType("homeassistant.helpers.update_coordinator")
    update_coordinator.DataUpdateCoordinator = CoordinatorStub
    update_coordinator.UpdateFailed = type("UpdateFailed", (Exception,), {})
    integration = types.ModuleType("custom_components.picow_neopixel")
    integration.__path__ = [str(ROOT)]
    stub_modules = {
        "homeassistant": types.ModuleType("homeassistant"),
        "homeassistant.config_entries": config_entries,
        "homeassistant.const": const,
        "homeassistant.core": core,
        "homeassistant.helpers": types.ModuleType("homeassistant.helpers"),
        "homeassistant.helpers.aiohttp_client": client,
        "homeassistant.helpers.update_coordinator": update_coordinator,
        "custom_components": types.ModuleType("custom_components"),
        "custom_components.picow_neopixel": integration,
    }
    with patch.dict(sys.modules, stub_modules):
        name = "custom_components.picow_neopixel.coordinator"
        spec = importlib.util.spec_from_file_location(name, ROOT / "coordinator.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_coordinator()

    def setUp(self):
        entry = types.SimpleNamespace(data={"host": "192.0.2.1"})
        self.coordinator = self.module.PicoWNeoPixelCoordinator(Mock(), entry)
        self.coordinator.session = Mock()

    def response(self, status=200, data=None):
        response = Mock(status=status)
        response.json = AsyncMock(return_value=data)
        context = AsyncMock()
        context.__aenter__.return_value = response
        return context

    async def test_polling_failures_are_delegated_without_duplicate_logs(self):
        for error in (
            TimeoutError(),
            aiohttp.ClientConnectionError("Connection refused"),
            ValueError("Invalid response"),
        ):
            with self.subTest(error=type(error).__name__):
                self.coordinator.session.get.side_effect = error
                with patch.object(self.module, "_LOGGER") as logger:
                    for _ in range(3):
                        with self.assertRaises(self.module.UpdateFailed):
                            await self.coordinator._async_update_data()
                        self.assertFalse(self.coordinator.available)
                    logger.error.assert_not_called()
                    logger.exception.assert_not_called()

    async def test_info_failures_are_delegated_without_duplicate_logs(self):
        for _ in range(3):
            self.coordinator.session.get.side_effect = [
                self.response(data=STATE),
                aiohttp.ClientConnectionError("Connection refused"),
            ]
            with patch.object(self.module, "_LOGGER") as logger:
                with self.assertRaises(self.module.UpdateFailed):
                    await self.coordinator._async_update_data()
                self.assertFalse(self.coordinator.available)
                self.assertIsNone(self.coordinator._device_info)
                logger.error.assert_not_called()
                logger.exception.assert_not_called()

    async def test_http_errors_keep_their_message_without_duplicate_logs(self):
        for endpoint in ("state", "info"):
            with self.subTest(endpoint=endpoint):
                self.coordinator.session.get.side_effect = (
                    [self.response(status=503)]
                    if endpoint == "state"
                    else [
                        self.response(data=STATE),
                        self.response(status=503),
                    ]
                )
                with patch.object(self.module, "_LOGGER") as logger:
                    with self.assertRaisesRegex(
                        self.module.UpdateFailed, "^Device returned status 503$"
                    ):
                        await self.coordinator._async_update_data()
                    self.assertFalse(self.coordinator.available)
                    logger.error.assert_not_called()
                    logger.exception.assert_not_called()

    async def test_recovery_restores_availability_and_preserves_info_cache(self):
        self.coordinator.session.get.side_effect = [
            aiohttp.ClientConnectionError("Connection refused"),
            self.response(data=STATE),
            self.response(data={"version": "1.3"}),
            aiohttp.ClientConnectionError("Connection refused"),
            self.response(data=dict(STATE, is_on=False)),
        ]
        with self.assertRaises(self.module.UpdateFailed):
            await self.coordinator._async_update_data()
        self.assertFalse(self.coordinator.available)
        self.assertEqual(
            await self.coordinator._async_update_data(),
            {"state": STATE, "info": {"version": "1.3"}},
        )
        self.assertTrue(self.coordinator.available)
        with self.assertRaises(self.module.UpdateFailed):
            await self.coordinator._async_update_data()
        self.assertFalse(self.coordinator.available)
        self.assertEqual(
            await self.coordinator._async_update_data(),
            {"state": dict(STATE, is_on=False), "info": {"version": "1.3"}},
        )
        self.assertTrue(self.coordinator.available)
        urls = [
            call.args[0] for call in self.coordinator.session.get.call_args_list
        ]
        self.assertEqual(urls.count("http://192.0.2.1:80/info"), 1)

    async def test_poll_cannot_overwrite_a_newer_command_response(self):
        started = asyncio.Event()
        release = asyncio.Event()
        old_response = self.response(data=dict(STATE, color={"r": 40, "g": 5, "b": 0}))

        async def delayed_state():
            started.set()
            await release.wait()
            return dict(STATE, color={"r": 40, "g": 5, "b": 0})

        old_response.__aenter__.return_value.json.side_effect = delayed_state
        self.coordinator._device_info = {"version": "1.4"}
        self.coordinator.session.get.return_value = old_response
        self.coordinator.session.post.return_value = self.response(
            data={"success": True, "state": STATE}
        )

        async def publish_poll():
            data = await self.coordinator._async_update_data()
            self.coordinator.async_set_updated_data(data)

        poll = asyncio.create_task(publish_poll())
        await asyncio.wait_for(started.wait(), 1)
        command = asyncio.create_task(self.coordinator.async_send_command({"power": "on"}))
        try:
            await asyncio.sleep(0)
            self.coordinator.session.post.assert_not_called()
        finally:
            release.set()
            await asyncio.gather(poll, command)
        self.assertEqual(self.coordinator.data["state"], STATE)

    async def test_poll_waits_for_inflight_command_and_recovers_availability(self):
        started = asyncio.Event()
        release = asyncio.Event()
        command_response = self.response()

        async def delayed_command():
            started.set()
            await release.wait()
            return {"success": True, "state": STATE}

        command_response.__aenter__.return_value.json.side_effect = delayed_command
        self.coordinator.session.post.return_value = command_response
        self.coordinator.session.get.return_value = self.response(data=STATE)
        self.coordinator._device_info = {}
        self.coordinator._available = False
        command = asyncio.create_task(self.coordinator.async_send_command({"power": "on"}))
        await asyncio.wait_for(started.wait(), 1)
        poll = asyncio.create_task(self.coordinator._async_update_data())
        try:
            await asyncio.sleep(0)
            self.coordinator.session.get.assert_not_called()
        finally:
            release.set()
            await asyncio.gather(command, poll)
        self.assertTrue(self.coordinator.available)
        self.assertTrue(self.coordinator.last_update_success)

    async def test_failed_or_unconfirmed_commands_mark_device_unavailable(self):
        for response in (
            self.response(status=500),
            self.response(data={"success": True}),
            self.response(data={"success": True, "state": {"is_on": True}}),
        ):
            with self.subTest(response=response):
                self.coordinator.data = {"state": STATE, "info": {}}
                self.coordinator.session.post.return_value = response
                with self.assertRaises(self.module.UpdateFailed):
                    await self.coordinator.async_send_command({"power": "off"})
                self.assertFalse(self.coordinator.available)
                self.assertFalse(self.coordinator.last_update_success)
                self.assertEqual(self.coordinator.data["state"], STATE)

    async def test_invalid_poll_does_not_publish_success_with_stale_color(self):
        for state in (
            {"is_on": True},
            dict(STATE, color={"r": 256, "g": 0, "b": 0}),
            dict(STATE, brightness=None),
        ):
            with self.subTest(state=state):
                self.coordinator.session.get.return_value = self.response(data=state)
                self.coordinator._device_info = {}
                with self.assertRaises(self.module.UpdateFailed):
                    await self.coordinator._async_update_data()
                self.assertFalse(self.coordinator.available)

    async def test_one_shot_completion_is_polled_quickly_then_returns_to_normal_interval(self):
        self.coordinator._device_info = {}
        self.coordinator.session.post.return_value = self.response(
            data={"success": True, "state": dict(STATE, one_shot_active=True)}
        )
        await self.coordinator.async_send_command({"play_once": "breathing"})
        self.assertEqual(self.coordinator.update_interval.total_seconds(), 1)
        self.coordinator.session.get.return_value = self.response(
            data=dict(STATE, one_shot_active=False)
        )
        await self.coordinator._async_update_data()
        self.assertEqual(
            self.coordinator.update_interval.total_seconds(),
            self.module.DEFAULT_SCAN_INTERVAL,
        )


if __name__ == "__main__":
    unittest.main()
