"""Sensor for checking the status of London air."""

from typing import Any, override

import probatio
from pylondonair import NO_SPECIES_DATA, LondonAirData, Pollutant, Site

from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorEntity,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import AUTHORITIES, CONF_LOCATIONS, DOMAIN, INTEGRATION_TITLE
from .coordinator import LondonAirConfigEntry, LondonAirCoordinator

PARALLEL_UPDATES = 0

BREAKS_IN_HA_VERSION = "2027.6.0"

MANUFACTURER = "Imperial College London"

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        probatio.Optional(CONF_LOCATIONS, default=AUTHORITIES): probatio.All(
            probatio.EnsureList(), [probatio.In(AUTHORITIES)]
        )
    }
)


def _borough_device_info(name: str) -> dr.DeviceInfo:
    """Return the device info for a borough (local authority)."""
    return dr.DeviceInfo(
        entry_type=dr.DeviceEntryType.SERVICE,
        identifiers={(DOMAIN, name)},
        manufacturer=MANUFACTURER,
        name=name,
    )


def _site_pollutants(
    data: LondonAirData, authority_name: str
) -> list[tuple[Site, Pollutant]]:
    """Return the (site, pollutant) pairs reported for an authority."""
    authority = data.authorities.get(authority_name)
    if authority is None:
        return []
    return [
        (site, pollutant) for site in authority.sites for pollutant in site.pollutants
    ]


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the London Air sensor platform from YAML."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=config
    )
    if result["type"] is FlowResultType.ABORT:
        if (reason := result["reason"]) == "single_instance_allowed":
            # Additional YAML blocks abort as single-instance; merge their locations.
            entry = hass.config_entries.async_entries(DOMAIN)[0]
            existing = entry.data[CONF_LOCATIONS]
            additional = [loc for loc in config[CONF_LOCATIONS] if loc not in existing]
            if additional:
                hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, CONF_LOCATIONS: existing + additional},
                )
                await hass.config_entries.async_reload(entry.entry_id)
        else:
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"deprecated_yaml_import_issue_{reason}",
                breaks_in_ha_version=BREAKS_IN_HA_VERSION,
                is_fixable=False,
                issue_domain=DOMAIN,
                severity=ir.IssueSeverity.WARNING,
                translation_key="deprecated_yaml_import_issue",
                translation_placeholders={
                    "domain": DOMAIN,
                    "integration_title": INTEGRATION_TITLE,
                },
            )
            return

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version=BREAKS_IN_HA_VERSION,
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": INTEGRATION_TITLE,
        },
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LondonAirConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up London Air sensors from a config entry."""
    coordinator = entry.runtime_data
    device_registry = dr.async_get(hass)

    borough_device_ids: dict[str, str] = {}
    entities: list[SensorEntity] = []
    known: set[tuple[str, str]] = set()

    for name in entry.data[CONF_LOCATIONS]:
        borough_device = device_registry.async_get_or_create_from_info(
            config_entry_id=entry.entry_id,
            device_info=_borough_device_info(name),
        )
        borough_device_ids[name] = borough_device.id
        entities.append(AirSensor(coordinator, name))
        for site, pollutant in _site_pollutants(coordinator.data, name):
            key = (site.site_code, pollutant.code)
            known.add(key)
            entities.append(
                SitePollutantSensor(
                    coordinator,
                    name,
                    site.site_code,
                    site.site_name,
                    pollutant.code,
                    borough_device_ids[name],
                )
            )

    async_add_entities(entities)

    @callback
    def _async_add_new_sensors() -> None:
        """Add sensors for site/pollutant combinations that have appeared since setup."""
        new_entities: list[SensorEntity] = []
        for name in entry.data[CONF_LOCATIONS]:
            for site, pollutant in _site_pollutants(coordinator.data, name):
                key = (site.site_code, pollutant.code)
                if key in known:
                    continue
                known.add(key)
                new_entities.append(
                    SitePollutantSensor(
                        coordinator,
                        name,
                        site.site_code,
                        site.site_name,
                        pollutant.code,
                        borough_device_ids[name],
                    )
                )
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_sensors))


class AirSensor(CoordinatorEntity[LondonAirCoordinator], SensorEntity):
    """Single authority air sensor."""

    _attr_has_entity_name = True
    _attr_translation_key = "air_quality"

    def __init__(self, coordinator: LondonAirCoordinator, name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._key = name
        self._attr_device_info = _borough_device_info(name)
        self._attr_unique_id = name

    @property
    @override
    def native_value(self) -> str | None:
        """Return the current air quality status."""
        authority = self.coordinator.data.authorities.get(self._key)
        return authority.status if authority is not None else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return other details about the sensor state."""
        authority = self.coordinator.data.authorities.get(self._key)
        sites = authority.sites if authority is not None else ()
        site_data = [_site_to_dict(site) for site in sites]
        return {
            "updated": (
                sites[0].updated.strftime("%Y-%m-%d %H:%M:%S") if sites else None
            ),
            "sites": len(site_data),
            "data": site_data,
        }


class SitePollutantSensor(CoordinatorEntity[LondonAirCoordinator], SensorEntity):
    """Sensor for a single pollutant at a monitoring site."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:cloud-outline"

    def __init__(
        self,
        coordinator: LondonAirCoordinator,
        authority_name: str,
        site_code: str,
        site_name: str,
        pollutant_code: str,
        parent_device_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._authority_name = authority_name
        self._site_code = site_code
        self._pollutant_code = pollutant_code
        self._attr_device_info = dr.ChildDeviceInfo(
            identifiers={(DOMAIN, site_code)},
            name=site_name,
            parent_device_id=parent_device_id,
        )
        self._attr_name = pollutant_code
        # Site codes are globally unique across authorities.
        self._attr_unique_id = f"{site_code}-{pollutant_code}"

    def _current(self) -> tuple[Site, Pollutant] | None:
        """Return the current (site, pollutant) pair, if still reported."""
        authority = self.coordinator.data.authorities.get(self._authority_name)
        if authority is None:
            return None
        for site in authority.sites:
            if site.site_code != self._site_code:
                continue
            for pollutant in site.pollutants:
                if pollutant.code == self._pollutant_code:
                    return (site, pollutant)
        return None

    @property
    @override
    def native_value(self) -> str | None:
        """Return the current quality band for the pollutant."""
        current = self._current()
        return current[1].quality if current is not None else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return other details about the sensor state."""
        current = self._current()
        if current is None:
            return {}
        site, pollutant = current
        return {
            "index": pollutant.index,
            "summary": pollutant.summary,
            "index_source": pollutant.index_source,
            "updated": site.updated.strftime("%Y-%m-%d %H:%M:%S"),
        }


def _site_to_dict(site: Site) -> dict[str, Any]:
    """Convert a library site into the attribute dict format."""
    pollutants: list[dict[str, str] | str] = [
        {
            "description": pollutant.description,
            "code": pollutant.code,
            "quality": pollutant.quality,
            "index": pollutant.index,
            "summary": pollutant.summary,
        }
        for pollutant in site.pollutants
    ]
    if not pollutants:
        pollutants = [NO_SPECIES_DATA]
    return {
        "updated": site.updated.strftime("%Y-%m-%d %H:%M:%S"),
        "latitude": site.latitude,
        "longitude": site.longitude,
        "site_code": site.site_code,
        "site_name": site.site_name,
        "site_type": site.site_type,
        "pollutants": pollutants,
        "pollutants_status": site.status,
        "number_of_pollutants": site.number_of_pollutants,
    }
