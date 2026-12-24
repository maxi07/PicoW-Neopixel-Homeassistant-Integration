"""Data update coordinator for PicoW NeoPixel."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import API_CONTROL, API_INFO, API_STATE, DEFAULT_ONE_SHOT_EFFECT, DEFAULT_PORT, DEFAULT_SCAN_INTERVAL, DEFAULT_SPEED, DEFAULT_TRANSITION_MODE, DOMAIN

_LOGGER = logging.getLogger(__name__)


def _validate_state(state: Any) -> dict[str, Any]:
    """Reject incomplete light states rather than retaining stale UI fields."""
    if not isinstance(state, dict):
        raise UpdateFailed("Device returned invalid light state")
    color = state.get("color")
    brightness = state.get("brightness")
    if (
        type(state.get("is_on")) is not bool
        or not isinstance(state.get("effect"), str)
        or not isinstance(brightness, (int, float))
        or isinstance(brightness, bool)
        or not 0 <= brightness <= 100
        or not isinstance(color, dict)
        or any(type(color.get(channel)) is not int or not 0 <= color[channel] <= 255 for channel in ("r", "g", "b"))
    ):
        raise UpdateFailed("Device returned invalid light state")
    return state


class PicoWNeoPixelCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the PicoW NeoPixel device."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize coordinator."""
        self.entry = entry
        self.host = entry.data[CONF_HOST]
        self.port = entry.data.get(CONF_PORT, DEFAULT_PORT)
        self.session = async_get_clientsession(hass)
        self._available = True
        self.one_shot_effect: str = DEFAULT_ONE_SHOT_EFFECT
        self.transition_mode: str = DEFAULT_TRANSITION_MODE
        self._device_info: dict[str, Any] | None = None
        self._request_lock = asyncio.Lock()

        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )

    @property
    def base_url(self) -> str:
        """Return the base URL for the device."""
        return f"http://{self.host}:{self.port}"

    async def _async_update_data(self) -> dict[str, Any]:
        """Update data via API."""
        try:
            async with self._request_lock, asyncio.timeout(10):
                state = await self._get_state()
                self.update_interval = timedelta(seconds=1 if state.get("one_shot_active") else DEFAULT_SCAN_INTERVAL)

                # Device info is static – only fetch once
                if self._device_info is None:
                    self._device_info = await self._get_info()

                self._available = True

                return {
                    "state": state,
                    "info": self._device_info,
                }
        except asyncio.TimeoutError as err:
            self._available = False
            raise UpdateFailed(f"Timeout communicating with device at {self.host}") from err
        except aiohttp.ClientError as err:
            self._available = False
            raise UpdateFailed(f"Error communicating with device at {self.host}: {err}") from err
        except UpdateFailed:
            self._available = False
            raise
        except Exception as err:
            self._available = False
            raise UpdateFailed(f"Unexpected error: {err}") from err

    async def _get_state(self) -> dict[str, Any]:
        """Get current state from device."""
        url = f"{self.base_url}{API_STATE}"
        async with self.session.get(url) as response:
            if response.status != 200:
                raise UpdateFailed(f"Device returned status {response.status}")
            return _validate_state(await response.json())

    async def _get_info(self) -> dict[str, Any]:
        """Get device info."""
        url = f"{self.base_url}{API_INFO}"
        async with self.session.get(url) as response:
            if response.status != 200:
                raise UpdateFailed(f"Device returned status {response.status}")
            return await response.json()

    async def async_send_command(self, command: dict[str, Any]) -> dict[str, Any]:
        """Send command to device."""
        url = f"{self.base_url}{API_CONTROL}"

        try:
            async with self._request_lock, asyncio.timeout(10):
                async with self.session.post(
                    url,
                    json=command,
                    headers={"Content-Type": "application/json"},
                ) as response:
                    if response.status != 200:
                        raise UpdateFailed(f"Command failed: {response.status}")

                    result = await response.json()
                    if not isinstance(result, dict) or result.get("success") is not True:
                        raise UpdateFailed("Device did not confirm command")
                    state = _validate_state(result.get("state"))
                    self.update_interval = timedelta(seconds=1 if state.get("one_shot_active") else DEFAULT_SCAN_INTERVAL)
                    self._available = True
                    self.async_set_updated_data({
                        "state": state,
                        "info": self._device_info or (self.data or {}).get("info", {}),
                    })

                    return result
        except (asyncio.TimeoutError, aiohttp.ClientError, ValueError, UpdateFailed) as err:
            self._available = False
            error = err if isinstance(err, UpdateFailed) else UpdateFailed(f"Error sending command: {err}")
            self.async_set_update_error(error)
            if error is err:
                raise
            raise error from err

    async def async_play_once(
        self,
        effect: str,
        speed: int | None = None,
        color: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Play an effect once, then restore previous state on the device."""
        command: dict[str, Any] = {"play_once": effect}

        if speed is not None:
            command["speed"] = speed
        elif self.data:
            try:
                command["speed"] = self.data["state"]["speed"]
            except (KeyError, TypeError):
                command["speed"] = DEFAULT_SPEED
        else:
            command["speed"] = DEFAULT_SPEED

        if color is not None:
            command["color"] = color

        return await self.async_send_command(command)

    @property
    def available(self) -> bool:
        """Return if device is available."""
        return self._available
