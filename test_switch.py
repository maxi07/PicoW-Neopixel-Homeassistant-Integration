"""Host-side tests for the device-backed recovery switch without HA installed."""
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch


ROOT = pathlib.Path(__file__).parent / "custom_components" / "picow_neopixel"


def load_switch():
    class CoordinatorEntityStub:
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

        @property
        def available(self):
            return self.coordinator.last_update_success

    integration = types.ModuleType("custom_components.picow_neopixel")
    integration.__path__ = [str(ROOT)]
    modules = {}
    for name in (
        "homeassistant", "homeassistant.components", "homeassistant.components.switch",
        "homeassistant.config_entries", "homeassistant.core", "homeassistant.helpers",
        "homeassistant.helpers.entity", "homeassistant.helpers.entity_platform",
        "homeassistant.helpers.update_coordinator",
        "custom_components", "custom_components.picow_neopixel.coordinator",
        "custom_components.picow_neopixel.device_info",
    ):
        modules[name] = types.ModuleType(name)
    modules["custom_components.picow_neopixel"] = integration
    modules["homeassistant.components.switch"].SwitchEntity = type("SwitchEntity", (), {})
    modules["homeassistant.config_entries"].ConfigEntry = type("ConfigEntry", (), {})
    modules["homeassistant.core"].HomeAssistant = type("HomeAssistant", (), {})
    modules["homeassistant.helpers.entity"].EntityCategory = types.SimpleNamespace(CONFIG="config")
    modules["homeassistant.helpers.entity_platform"].AddEntitiesCallback = Mock
    modules["homeassistant.helpers.update_coordinator"].CoordinatorEntity = CoordinatorEntityStub
    modules["custom_components.picow_neopixel.coordinator"].PicoWNeoPixelCoordinator = Mock
    modules["custom_components.picow_neopixel.device_info"].build_device_info = Mock(return_value={})
    with patch.dict(sys.modules, modules):
        spec = importlib.util.spec_from_file_location(
            "custom_components.picow_neopixel.switch", ROOT / "switch.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class RestoreSwitchTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_switch()

    def setUp(self):
        self.coordinator = types.SimpleNamespace(
            data={"state": {"restore_last_state": True}, "info": {}},
            available=True,
            last_update_success=True,
            async_send_command=AsyncMock(),
        )
        self.entry = types.SimpleNamespace(entry_id="entry", data={"device_id": "pico"})
        self.entity = self.module.PicoWNeoPixelRestoreSwitch(self.coordinator, self.entry)

    async def test_switch_uses_confirmed_device_setting_and_sends_boolean_commands(self):
        self.assertTrue(self.entity.is_on)
        await self.entity.async_turn_off()
        self.coordinator.async_send_command.assert_awaited_once_with({"restore_last_state": False})
        self.assertTrue(self.entity.is_on)
        self.coordinator.data["state"]["restore_last_state"] = False
        self.assertFalse(self.entity.is_on)
        await self.entity.async_turn_on()
        self.assertEqual(
            self.coordinator.async_send_command.await_args.args,
            ({"restore_last_state": True},),
        )

    async def test_failed_command_propagates_without_optimistic_change(self):
        self.coordinator.async_send_command.side_effect = RuntimeError("Device unavailable")
        with self.assertRaisesRegex(RuntimeError, "Device unavailable"):
            await self.entity.async_turn_off()
        self.assertTrue(self.entity.is_on)

    async def test_setup_skips_old_firmware_and_adds_switch_for_new_firmware(self):
        hass = types.SimpleNamespace(data={"picow_neopixel": {"entry": self.coordinator}})
        for state, expected_count in (({}, 0), ({"restore_last_state": False}, 1)):
            with self.subTest(state=state):
                self.coordinator.data["state"] = state
                add_entities = Mock()
                await self.module.async_setup_entry(hass, self.entry, add_entities)
                self.assertEqual(add_entities.call_count, expected_count)

    def test_availability_follows_device_polling_and_firmware_support(self):
        self.assertTrue(self.entity.available)
        self.coordinator.available = False
        self.assertFalse(self.entity.available)
        self.coordinator.available = True
        self.coordinator.last_update_success = False
        self.assertFalse(self.entity.available)
        self.coordinator.last_update_success = True
        self.coordinator.data["state"] = {}
        self.assertFalse(self.entity.available)
        self.assertIsNone(self.entity.is_on)


if __name__ == "__main__":
    unittest.main()
