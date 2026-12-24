"""Light state must reflect device acknowledgements, not requested colors."""
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch


ROOT = pathlib.Path(__file__).parent / "custom_components" / "picow_neopixel"


def load_light():
    class CoordinatorEntityStub:
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

        @property
        def available(self):
            return self.coordinator.last_update_success

        def _handle_coordinator_update(self):
            pass

    integration = types.ModuleType("custom_components.picow_neopixel")
    integration.__path__ = [str(ROOT)]
    modules = {}
    for name in (
        "homeassistant", "homeassistant.components", "homeassistant.components.light",
        "homeassistant.config_entries", "homeassistant.core", "homeassistant.helpers",
        "homeassistant.helpers.entity_platform", "homeassistant.helpers.update_coordinator",
        "custom_components", "custom_components.picow_neopixel.coordinator",
        "custom_components.picow_neopixel.device_info",
    ):
        modules[name] = types.ModuleType(name)
    modules["custom_components.picow_neopixel"] = integration
    light = modules["homeassistant.components.light"]
    light.ATTR_BRIGHTNESS = "brightness"
    light.ATTR_EFFECT = "effect"
    light.ATTR_RGB_COLOR = "rgb_color"
    light.ColorMode = types.SimpleNamespace(RGB="rgb")
    light.LightEntity = type("LightEntity", (), {"async_write_ha_state": Mock()})
    light.LightEntityFeature = types.SimpleNamespace(EFFECT=1)
    modules["homeassistant.config_entries"].ConfigEntry = type("ConfigEntry", (), {})
    modules["homeassistant.core"].HomeAssistant = type("HomeAssistant", (), {})
    modules["homeassistant.core"].callback = lambda function: function
    modules["homeassistant.helpers.entity_platform"].AddEntitiesCallback = Mock
    modules["homeassistant.helpers.update_coordinator"].CoordinatorEntity = CoordinatorEntityStub
    modules["custom_components.picow_neopixel.coordinator"].PicoWNeoPixelCoordinator = Mock
    modules["custom_components.picow_neopixel.device_info"].build_device_info = Mock(return_value={})
    with patch.dict(sys.modules, modules):
        spec = importlib.util.spec_from_file_location(
            "custom_components.picow_neopixel.light", ROOT / "light.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class LightStateTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_light()

    def setUp(self):
        self.state = {
            "is_on": False, "brightness": 40, "effect": "static",
            "color": {"r": 40, "g": 5, "b": 0}, "speed": 20,
        }
        self.coordinator = types.SimpleNamespace(
            data={"state": self.state.copy(), "info": {}},
            available=True, last_update_success=True, transition_mode="none",
            async_send_command=AsyncMock(), async_play_once=AsyncMock(),
        )
        self.entry = types.SimpleNamespace(data={"device_id": "pico"})
        self.entity = self.module.PicoWNeoPixelLight(self.coordinator, self.entry)

    async def test_pending_and_failed_commands_never_change_confirmed_state(self):
        async def reject(command):
            self.assertFalse(self.entity.is_on)
            self.assertEqual(self.entity.rgb_color, (40, 5, 0))
            self.assertEqual(self.entity.brightness, 102)
            raise RuntimeError("Device unavailable")

        self.coordinator.async_send_command.side_effect = reject
        with self.assertRaisesRegex(RuntimeError, "Device unavailable"):
            await self.entity.async_turn_on(rgb_color=(0, 12, 60), brightness=255)
        self.assertFalse(self.entity.is_on)
        self.assertEqual(self.entity.rgb_color, (40, 5, 0))
        self.coordinator.data["state"]["is_on"] = True
        self.entity._handle_coordinator_update()
        self.coordinator.async_send_command.side_effect = RuntimeError("Device unavailable")
        with self.assertRaisesRegex(RuntimeError, "Device unavailable"):
            await self.entity.async_turn_off()
        self.assertTrue(self.entity.is_on)

    async def test_color_only_command_and_quantized_acknowledgement_replace_old_effect(self):
        self.coordinator.data["state"]["effect"] = "breathing"
        self.entity._handle_coordinator_update()

        async def acknowledge(command):
            self.coordinator.data["state"] = dict(
                self.state, is_on=True, brightness=50, color=command["color"],
            )
            self.entity._handle_coordinator_update()

        self.coordinator.async_send_command.side_effect = acknowledge
        await self.entity.async_turn_on(rgb_color=(0, 12, 60), brightness=128)
        self.assertTrue(self.entity.is_on)
        self.assertEqual(self.entity.rgb_color, (0, 12, 60))
        self.assertEqual(self.entity.brightness, 127)
        self.assertIsNone(self.entity.effect)

    async def test_transition_does_not_rewrite_device_response_to_target_state(self):
        self.coordinator.transition_mode = "transition_fade"
        original = self.coordinator.data["state"].copy()
        await self.entity.async_turn_on(rgb_color=(0, 12, 60))
        self.coordinator.async_play_once.assert_awaited_once_with(
            effect="transition_fade", color={"r": 0, "g": 12, "b": 60},
        )
        self.assertEqual(self.coordinator.data["state"], original)
        self.assertEqual(self.entity.rgb_color, (40, 5, 0))
        self.assertFalse(self.entity.is_on)

    def test_reload_and_polling_use_restored_device_state(self):
        restored = dict(
            self.state, is_on=True, effect="breathing", color={"r": 0, "g": 12, "b": 60},
        )
        self.coordinator.data["state"] = restored
        self.entity._handle_coordinator_update()
        reloaded = self.module.PicoWNeoPixelLight(self.coordinator, self.entry)
        for entity in (self.entity, reloaded):
            self.assertTrue(entity.is_on)
            self.assertEqual(entity.rgb_color, (0, 12, 60))
            self.assertEqual(entity.effect, "breathing")


if __name__ == "__main__":
    unittest.main()
