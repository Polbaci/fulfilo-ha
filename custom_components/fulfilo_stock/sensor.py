from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import FulfiloCoordinator


def _device(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="Fulfilo", manufacturer="Fulfilo")


def _compact(p: dict) -> dict:
    return {
        "sku": p["sku"],
        "name": p["name"],
        "available": p["available"],
        "stock": p["stock"],
        "reserved": p["reserved"],
        "low": p["low_stock"],
        "out": p["out_of_stock"],
        "emag": p.get("emag"),
    }


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: FulfiloCoordinator = hass.data[DOMAIN][entry.entry_id]

    async_add_entities(
        [
            TotalAvailableSensor(coordinator, entry),
            ProductCountSensor(coordinator, entry),
            LowStockSensor(coordinator, entry),
            OutOfStockSensor(coordinator, entry),
            LastSyncSensor(coordinator, entry),
        ]
    )

    known: set[str] = set()

    @callback
    def _add_new_products() -> None:
        new = []
        for p in coordinator.data.get("products", []):
            sku = p["sku"]
            if sku and sku not in known:
                known.add(sku)
                new.append(ProductSensor(coordinator, entry, sku))
        if new:
            async_add_entities(new)

    _add_new_products()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_products))


class _Base(CoordinatorEntity[FulfiloCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: FulfiloCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = _device(entry)

    @property
    def _products(self) -> list[dict]:
        return (self.coordinator.data or {}).get("products", [])

    @property
    def _totals(self) -> dict:
        return (self.coordinator.data or {}).get("totals", {})


class TotalAvailableSensor(_Base):
    """Total unitati disponibile. Atributul `products` alimenteaza tabelul din dashboard."""

    _attr_name = "Total available"
    _attr_icon = "mdi:warehouse"
    _attr_native_unit_of_measurement = "pcs"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"products"})

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_total_available"

    @property
    def native_value(self):
        return self._totals.get("total_available")

    @property
    def extra_state_attributes(self):
        return {"total_stock": self._totals.get("total_stock"), "products": [_compact(p) for p in self._products]}


class ProductCountSensor(_Base):
    _attr_name = "Products"
    _attr_icon = "mdi:package-variant"

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_products"

    @property
    def native_value(self):
        return self._totals.get("products")


class LowStockSensor(_Base):
    """Numar produse cu stoc mic. Atributul `products` listeaza SKU-urile - bun pentru notificari."""

    _attr_name = "Low stock products"
    _attr_icon = "mdi:alert-outline"
    _unrecorded_attributes = frozenset({"products"})

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_low_stock"

    @property
    def native_value(self):
        return self._totals.get("low_stock")

    @property
    def extra_state_attributes(self):
        return {"products": [_compact(p) for p in self._products if p["low_stock"]]}


class OutOfStockSensor(_Base):
    _attr_name = "Out of stock products"
    _attr_icon = "mdi:package-variant-remove"
    _unrecorded_attributes = frozenset({"products"})

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_out_of_stock"

    @property
    def native_value(self):
        return self._totals.get("out_of_stock")

    @property
    def extra_state_attributes(self):
        return {"products": [_compact(p) for p in self._products if p["out_of_stock"]]}


class LastSyncSensor(_Base):
    _attr_name = "Last sync"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_last_sync"

    @property
    def native_value(self):
        raw = (self.coordinator.data or {}).get("updated_at")
        return dt_util.parse_datetime(raw) if raw else None

    @property
    def extra_state_attributes(self):
        status = (self.coordinator.data or {}).get("status", {})
        return {"reason": status.get("last_reason"), "error": status.get("last_error")}


class ProductSensor(_Base):
    """Un senzor per SKU; starea este stocul disponibil."""

    _attr_icon = "mdi:package-variant-closed"
    _attr_native_unit_of_measurement = "pcs"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry, sku: str) -> None:
        super().__init__(coordinator, entry)
        self._sku = sku
        self._attr_unique_id = f"{entry.entry_id}_sku_{sku}"
        product = self._product or {}
        self._attr_name = f"{product.get('name') or sku} ({sku})"

    @property
    def _product(self) -> dict | None:
        return next((p for p in self._products if p["sku"] == self._sku), None)

    @property
    def available(self) -> bool:
        return super().available and self._product is not None

    @property
    def native_value(self):
        p = self._product
        return p["available"] if p else None

    @property
    def extra_state_attributes(self):
        p = self._product
        if not p:
            return None
        return {
            "sku": p["sku"],
            "barcode": p["barcode"],
            "stock": p["stock"],
            "reserved": p["reserved"],
            "quarantine": p["quarantine"],
            "stock_alert": p["stock_alert"],
            "low_stock": p["low_stock"],
            "out_of_stock": p["out_of_stock"],
            "position": p["position"],
        }
