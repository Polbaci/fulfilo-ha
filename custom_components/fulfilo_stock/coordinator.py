from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, SCAN_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)


class FulfiloCoordinator(DataUpdateCoordinator[dict]):
    """Citeste /api/stock de la add-on la fiecare minut (cerere locala, ieftina).

    Add-on-ul decide singur cand intreaba Fulfilo (comanda noua sau zilnic).
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
        )
        self.base_url = f"http://{entry.data[CONF_HOST]}:{entry.data[CONF_PORT]}"
        self._session = async_get_clientsession(hass)

    async def _async_update_data(self) -> dict:
        try:
            async with asyncio.timeout(15):
                resp = await self._session.get(f"{self.base_url}/api/stock")
                resp.raise_for_status()
                return await resp.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise UpdateFailed(f"Add-on Fulfilo Stock indisponibil: {err}") from err

    async def async_refresh_now(self) -> None:
        try:
            async with asyncio.timeout(15):
                await self._session.post(f"{self.base_url}/api/refresh")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UpdateFailed(f"Nu pot cere reimprospatarea: {err}") from err
        await self.async_request_refresh()
