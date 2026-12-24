"""The tests for the london_air platform."""

from dataclasses import replace
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from pylondonair import (
    NO_SPECIES_DATA,
    Authority,
    LondonAirConnectionError,
    LondonAirData,
    LondonAirUpdateError,
    Pollutant,
    Site,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.london_air.const import (
    CONF_LOCATIONS,
    DOMAIN,
    SCAN_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

API_ERRORS = [
    pytest.param(
        LondonAirConnectionError("Request to London Air API failed"),
        id="connection-error",
    ),
    pytest.param(
        LondonAirUpdateError("Invalid JSON from London Air API"),
        id="update-error",
    ),
]


@pytest.mark.usefixtures("setup_entry")
async def test_valid_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test for operational london_air sensor with proper attributes."""
    state = hass.states.get("sensor.merton_air_quality")
    assert state is not None
    assert state.state == "Low"
    assert state.attributes["updated"] == "2017-08-03 03:00:00"
    assert state.attributes["sites"] == 2
    assert state.attributes["friendly_name"] == "Merton Air Quality"

    entity_entry = entity_registry.async_get("sensor.merton_air_quality")
    assert entity_entry is not None
    assert entity_entry == snapshot(name="entity")
    assert device_registry.async_get(entity_entry.device_id) == snapshot(name="device")

    sites = state.attributes["data"]
    assert sites is not None
    assert len(sites) == 2
    assert sites[0]["site_code"] == "ME2"
    assert sites[0]["site_type"] == "Roadside"
    assert sites[0]["site_name"] == "Merton Road"
    assert sites[0]["pollutants_status"] == "Low"

    pollutants = sites[0]["pollutants"]
    assert pollutants is not None
    assert len(pollutants) == 1
    assert pollutants[0]["code"] == "PM10"
    assert pollutants[0]["quality"] == "Low"
    assert int(pollutants[0]["index"]) == 2
    assert pollutants[0]["summary"] == "PM10 is Low"


@pytest.mark.parametrize("error", API_ERRORS)
async def test_api_failure(
    hass: HomeAssistant,
    error: LondonAirConnectionError | LondonAirUpdateError,
    locations: list[str],
    mock_london_air_client: AsyncMock,
) -> None:
    """Test that a failed first refresh leaves the entry in setup retry."""
    mock_london_air_client.async_update.side_effect = error
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_LOCATIONS: locations},
        title="London Air",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.get("sensor.merton_air_quality") is None


@pytest.mark.parametrize("error", API_ERRORS)
async def test_update_failure_keeps_last_data(
    hass: HomeAssistant,
    error: LondonAirConnectionError | LondonAirUpdateError,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
) -> None:
    """Test that a failed update keeps the last good data."""
    state = hass.states.get("sensor.merton_air_quality")
    assert state is not None
    assert state.state == "Low"

    data_before = setup_entry.runtime_data.data

    mock_london_air_client.async_update.side_effect = error
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # A failed update marks the entity unavailable but keeps the last good data
    state = hass.states.get("sensor.merton_air_quality")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert setup_entry.runtime_data.data is data_before


@pytest.mark.parametrize(
    ("locations", "entity_id"),
    [
        pytest.param(
            ["City of London"],
            "sensor.city_of_london_air_quality",
            id="authority-without-sites",
        ),
        pytest.param(
            ["Barking and Dagenham"],
            "sensor.barking_and_dagenham_air_quality",
            id="authority-not-in-data",
        ),
    ],
)
@pytest.mark.usefixtures("setup_entry")
async def test_authority_without_site_data(hass: HomeAssistant, entity_id: str) -> None:
    """Test an authority with no usable site data."""
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"
    assert state.attributes["updated"] is None
    assert state.attributes["sites"] == 0


@pytest.mark.parametrize("locations", [pytest.param(["Barnet"], id="barnet")])
@pytest.mark.usefixtures("setup_entry")
async def test_site_without_pollutants(hass: HomeAssistant) -> None:
    """Test a site that reports no pollutant data."""
    state = hass.states.get("sensor.barnet_air_quality")
    assert state is not None
    assert state.state == "Low"
    site = state.attributes["data"][0]
    assert site["pollutants"] == [NO_SPECIES_DATA]
    assert site["pollutants_status"] == "no_species_data"
    assert site["number_of_pollutants"] == 0


@pytest.mark.usefixtures("setup_entry")
async def test_update_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
) -> None:
    """Test that the coordinator polls at the configured interval."""
    assert mock_london_air_client.async_update.await_count == 1
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_london_air_client.async_update.await_count == 2


async def test_multiple_yaml_blocks_merge_locations(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    london_air_data: LondonAirData,
    mock_london_air_client: AsyncMock,
) -> None:
    """Test that multiple YAML blocks merge locations and create sub-devices."""
    mock_london_air_client.async_update.return_value = london_air_data
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": [
                {"platform": "london_air", "locations": ["Merton"]},
                {"platform": "london_air", "locations": ["Barnet"]},
            ]
        },
    )
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert set(entries[0].data[CONF_LOCATIONS]) == {"Merton", "Barnet"}

    assert hass.states.get("sensor.merton_air_quality") is not None
    assert hass.states.get("sensor.barnet_air_quality") is not None

    merton_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Merton"), entries[0].entry_id
    )
    assert merton_device is not None
    site_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "ME2"), entries[0].entry_id
    )
    assert site_device is not None
    assert site_device.parent_device_id == merton_device.id

    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "ME2-PM10")
    assert entity_id is not None
    assert hass.states.get(entity_id) is not None


def _site_by_code(authority: Authority, site_code: str) -> Site:
    """Return the site with the given code from an authority."""
    for site in authority.sites:
        if site.site_code == site_code:
            return site
    msg = f"Site {site_code} not found"
    raise ValueError(msg)


def _replace_site(authority: Authority, site: Site) -> Authority:
    """Return the authority with the site of the same code replaced."""
    sites = tuple(
        site if existing.site_code == site.site_code else existing
        for existing in authority.sites
    )
    return replace(authority, sites=sites)


def _with_me2_no2(data: LondonAirData) -> LondonAirData:
    """Return data where the ME2 site additionally reports NO2."""
    merton = data.authorities["Merton"]
    me2 = _site_by_code(merton, "ME2")
    updated_me2 = replace(
        me2,
        pollutants=(
            *me2.pollutants,
            Pollutant(
                code="NO2",
                description="Nitrogen Dioxide",
                quality="Moderate",
                index="3",
                summary="NO2 is Moderate",
                index_source="Measurement",
            ),
        ),
    )
    updated_merton = _replace_site(merton, updated_me2)
    return replace(data, authorities={**data.authorities, "Merton": updated_merton})


def _without_me2_pm10(data: LondonAirData) -> LondonAirData:
    """Return data where the ME2 site reports no pollutants."""
    merton = data.authorities["Merton"]
    me2 = _site_by_code(merton, "ME2")
    updated_merton = _replace_site(merton, replace(me2, pollutants=()))
    return replace(data, authorities={**data.authorities, "Merton": updated_merton})


def _without_me2_site(data: LondonAirData) -> LondonAirData:
    """Return data where Merton no longer reports the ME2 site."""
    merton = data.authorities["Merton"]
    updated_merton = replace(
        merton,
        sites=tuple(site for site in merton.sites if site.site_code != "ME2"),
    )
    return replace(data, authorities={**data.authorities, "Merton": updated_merton})


def _without_merton(data: LondonAirData) -> LondonAirData:
    """Return data where the Merton authority is no longer reported."""
    authorities = {
        name: authority
        for name, authority in data.authorities.items()
        if name != "Merton"
    }
    return replace(data, authorities=authorities)


def _with_new_site(data: LondonAirData) -> LondonAirData:
    """Return data where Merton additionally reports the ME10 site."""
    merton = data.authorities["Merton"]
    me2 = _site_by_code(merton, "ME2")
    new_site = replace(
        me2,
        site_code="ME10",
        site_name="Merton New Site",
        status="Moderate",
        pollutants=(
            Pollutant(
                code="NO2",
                description="Nitrogen Dioxide",
                quality="Moderate",
                index="3",
                summary="NO2 is Moderate",
                index_source="Measurement",
            ),
        ),
    )
    updated_merton = replace(merton, sites=(*merton.sites, new_site))
    return replace(data, authorities={**data.authorities, "Merton": updated_merton})


@pytest.mark.parametrize(
    (
        "unique_id",
        "friendly_name",
        "index",
        "summary",
        "index_source",
        "site_code",
        "site_name",
    ),
    [
        pytest.param(
            "ME2-PM10",
            "Merton Road PM10",
            "2",
            "PM10 is Low",
            "Trigger",
            "ME2",
            "Merton Road",
            id="ME2-PM10",
        ),
        pytest.param(
            "ME9-NO2",
            "Morden Civic Centre 2 NO2",
            "1",
            "NO2 is Low",
            "Measurement",
            "ME9",
            "Morden Civic Centre 2",
            id="ME9-NO2",
        ),
    ],
)
async def test_site_pollutant_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    setup_entry: MockConfigEntry,
    unique_id: str,
    friendly_name: str,
    index: str,
    summary: str,
    index_source: str,
    site_code: str,
    site_name: str,
) -> None:
    """Test a pollutant sensor and its site sub-device."""
    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "Low"
    assert state.attributes["friendly_name"] == friendly_name
    assert state.attributes["icon"] == "mdi:cloud-outline"
    assert state.attributes["index"] == index
    assert state.attributes["summary"] == summary
    assert state.attributes["index_source"] == index_source
    assert state.attributes["updated"] == "2017-08-03 03:00:00"

    merton_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Merton"), setup_entry.entry_id
    )
    assert merton_device is not None
    site_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, site_code), setup_entry.entry_id
    )
    assert site_device is not None
    assert site_device.name == site_name
    assert site_device.parent_device_id == merton_device.id

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == site_device.id


async def test_new_pollutant_added_on_refresh(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test that a newly reported pollutant creates a new sensor on refresh."""
    assert entity_registry.async_get_entity_id("sensor", DOMAIN, "ME2-NO2") is None

    mock_london_air_client.async_update.return_value = _with_me2_no2(london_air_data)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "ME2-NO2")
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "Moderate"

    me2_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "ME2"), setup_entry.entry_id
    )
    assert me2_device is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == me2_device.id


async def test_new_site_added_on_refresh(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test that a newly reported site creates a sub-device and sensor on refresh."""
    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, "ME10"), setup_entry.entry_id
        )
        is None
    )
    assert entity_registry.async_get_entity_id("sensor", DOMAIN, "ME10-NO2") is None

    mock_london_air_client.async_update.return_value = _with_new_site(london_air_data)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    merton_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Merton"), setup_entry.entry_id
    )
    assert merton_device is not None
    new_site_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "ME10"), setup_entry.entry_id
    )
    assert new_site_device is not None
    assert new_site_device.name == "Merton New Site"
    assert new_site_device.parent_device_id == merton_device.id

    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "ME10-NO2")
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "Moderate"

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id == new_site_device.id


async def test_site_removed_on_refresh(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test that a removed site keeps its device and reports unknown."""
    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "ME2-PM10")
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "Low"

    mock_london_air_client.async_update.return_value = _without_me2_site(
        london_air_data
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Child devices are not removed when their site disappears from the data.
    site_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "ME2"), setup_entry.entry_id
    )
    assert site_device is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"


async def test_authority_removed_on_refresh(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test that a sensor reports unknown when its authority disappears."""
    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "ME2-PM10")
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "Low"

    mock_london_air_client.async_update.return_value = _without_merton(london_air_data)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"


async def test_no_change_refresh_adds_nothing(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a refresh without data changes adds no entities or devices."""
    sensors_before = [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, setup_entry.entry_id
        )
        if entry.domain == "sensor"
    ]
    devices_before = dr.async_entries_for_config_entry(
        device_registry, setup_entry.entry_id
    )
    child_devices_before = dr.async_child_entries_for_config_entry(
        device_registry, setup_entry.entry_id
    )

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, setup_entry.entry_id
        )
        if entry.domain == "sensor"
    ] == sensors_before
    assert (
        dr.async_entries_for_config_entry(device_registry, setup_entry.entry_id)
        == devices_before
    )
    assert (
        dr.async_child_entries_for_config_entry(device_registry, setup_entry.entry_id)
        == child_devices_before
    )


async def test_stale_pollutant_reports_unknown(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
) -> None:
    """Test that a pollutant no longer reported keeps its sensor at unknown."""
    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "ME2-PM10")
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "Low"

    mock_london_air_client.async_update.return_value = _without_me2_pm10(
        london_air_data
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"


@pytest.mark.parametrize(
    "locations",
    [pytest.param(["Merton", "Haringey"], id="merton-and-haringey")],
)
async def test_multiple_boroughs_get_own_sub_devices(
    device_registry: dr.DeviceRegistry,
    setup_entry: MockConfigEntry,
) -> None:
    """Test that each configured borough gets its own site sub-devices."""
    merton_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Merton"), setup_entry.entry_id
    )
    haringey_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Haringey"), setup_entry.entry_id
    )
    assert merton_device is not None
    assert haringey_device is not None

    me2_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "ME2"), setup_entry.entry_id
    )
    assert me2_device is not None
    assert me2_device.parent_device_id == merton_device.id

    ha1_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "HA1"), setup_entry.entry_id
    )
    assert ha1_device is not None
    assert ha1_device.parent_device_id == haringey_device.id
