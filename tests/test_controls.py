"""Home Assistant control-entity tests for debounced Proflame2 UI controls."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest

homeassistant = pytest.importorskip("homeassistant")
pytest.importorskip("pytest_homeassistant_custom_component")

pytestmark = pytest.mark.ha

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import slugify
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.proflame2.const import (
    BACKEND_FAKE,
    BACKEND_YARDSTICK,
    CONF_AUX,
    CONF_BACKEND_TYPE,
    CONF_C1,
    CONF_C2,
    CONF_CPI,
    CONF_D1,
    CONF_D2,
    CONF_DEBUG_LOGGING,
    CONF_EXTENDED_W4_BASE,
    CONF_EXTENDED_W6,
    CONF_EXTENDED_W7,
    CONF_EXTENDED_W8,
    CONF_FAN,
    CONF_FLAME,
    CONF_FRONT,
    CONF_INITIAL_FRAME,
    CONF_INITIAL_PACKET_SOURCE,
    CONF_LIGHT,
    CONF_POWER,
    CONF_PROTOCOL_VARIANT,
    CONF_REMOTE_ID,
    DATA_ACTIVE_LISTENING,
    DATA_CONFIRMATION_RECEIVE_TIMEOUT_SECONDS,
    DATA_CONFIRMATION_WINDOW_SECONDS,
    DATA_CONTROL_DEBOUNCE_SECONDS,
    DOMAIN,
    PROTOCOL_VARIANT_EXTENDED_10_WORD,
    STATE_CONFIDENCE_OBSERVED,
    STATE_CONFIDENCE_REQUESTED,
    STATE_CONFIDENCE_RESTORED,
)
from custom_components.proflame2.packet_debug import PacketDebugLogPaths
from custom_components.proflame2.protocol.ecc import build_extended_integrity_words
from custom_components.proflame2.protocol.models import FireplaceState
from custom_components.proflame2.protocol.packet import ProflameFrame, ProflamePacket
from custom_components.proflame2.rf.base import BackendCapabilities, SendResult
from custom_components.proflame2.rf.esphome.contract import ESPHomeTXConfirmationError
from custom_components.proflame2.rf.esphome.public_endpoint import (
    ESPHomeControllerOfflineError,
    ESPHomeControllerUnavailableError,
)
from custom_components.proflame2.rf.fake import FakeRFBackend
from custom_components.proflame2.runtime import (
    _runtime_store,
    async_get_runtime_entries,
    async_set_runtime_current_state,
    runtime_current_state,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def _add_entry(
    hass,
    *,
    title: str = "Living Room Fireplace",
    remote_id: int = 0x3B3F02,
    options: dict | None = None,
    profile_data: dict | None = None,
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        data={
            "name": title,
            CONF_BACKEND_TYPE: BACKEND_FAKE,
            CONF_REMOTE_ID: remote_id,
            CONF_C1: 5,
            CONF_D1: 7,
            CONF_C2: 1,
            CONF_D2: 8,
            **(profile_data or {}),
        },
        options=options
        or {
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_FRONT: False,
            CONF_AUX: False,
            CONF_CPI: False,
        },
    )
    entry.add_to_hass(hass)
    return entry


async def test_extended_profile_control_emits_ten_word_frame(hass) -> None:
    """A learned extended profile must traverse the normal HA control path."""

    w9, w10 = build_extended_integrity_words(0x08E905, 0x81, 0x04, 0x15, 0xC8, 0x00)
    entry = _add_entry(
        hass,
        remote_id=0x08E905,
        profile_data={
            CONF_PROTOCOL_VARIANT: PROTOCOL_VARIANT_EXTENDED_10_WORD,
            CONF_EXTENDED_W4_BASE: 0x80,
            CONF_EXTENDED_W6: 0x15,
            CONF_EXTENDED_W7: 0xC8,
            CONF_EXTENDED_W8: 0x00,
            CONF_INITIAL_FRAME: {
                "serial_id": 0x08E905,
                "cmd1": 0x81,
                "err1": 0x15,
                "cmd2": 0x04,
                "err2": 0xC8,
                "extension_words": [0x00, w9, w10],
            },
        },
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    assert runtime_entry.last_packet is not None
    assert runtime_entry.last_packet.frame.is_extended
    assert entry.data[CONF_INITIAL_FRAME]["err1"] == 0x15  # Stored original observation is unchanged.

    await hass.services.async_call(
        DOMAIN,
        "set_state",
        {CONF_POWER: True, CONF_FLAME: 5},
        blocking=True,
    )

    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)
    assert runtime_entry.last_packet is not None
    assert runtime_entry.last_packet.frame.is_extended
    frame = backend.sent_packets[-1].frame
    assert frame.wire_words[:8] == (0x08, 0xE9, 0x05, 0x81, 0x05, 0x14, 0xC8, 0x00)
    assert frame.is_extended
    assert backend.sent_packets[-1].transmission_plan.air_payload_bit_length == 260


def _sensor_entity_id(title: str) -> str:
    return f"sensor.{slugify(title)}"


def _switch_entity_id(title: str, name: str) -> str:
    return f"switch.{slugify(title)}_{slugify(name)}"


def _number_entity_id(title: str, name: str) -> str:
    return f"number.{slugify(title)}_{slugify(name)}"


async def test_control_entities_are_created_only_for_enabled_features(hass) -> None:
    """Power/flame should always exist, with optional controls gated by features."""

    entry = _add_entry(
        hass,
        options={
            CONF_FAN: True,
            CONF_LIGHT: False,
            CONF_FRONT: True,
            CONF_AUX: False,
            CONF_CPI: True,
        },
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(_switch_entity_id(entry.title, "Power")) is not None
    assert hass.states.get(_number_entity_id(entry.title, "Flame")) is not None
    assert hass.states.get(_number_entity_id(entry.title, "Fan")) is not None
    assert hass.states.get(_switch_entity_id(entry.title, "Front Burner")) is not None
    assert hass.states.get(_switch_entity_id(entry.title, "CPI")) is not None
    assert hass.states.get(_number_entity_id(entry.title, "Light")) is None
    assert hass.states.get(_switch_entity_id(entry.title, "Aux")) is None


async def test_number_controls_use_integer_configuration_and_values(hass) -> None:
    """Discrete Proflame levels should stay integer-oriented at the entity boundary."""

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    flame = next(
        entity for entity in hass.data["number"].entities if entity.entity_id == _number_entity_id(entry.title, "Flame")
    )
    fan = next(
        entity for entity in hass.data["number"].entities if entity.entity_id == _number_entity_id(entry.title, "Fan")
    )
    light = next(
        entity for entity in hass.data["number"].entities if entity.entity_id == _number_entity_id(entry.title, "Light")
    )

    assert flame.native_step == 1
    assert fan.native_step == 1
    assert light.native_step == 1
    assert flame.native_min_value == 1
    assert flame.native_max_value == 6
    assert fan.native_min_value == 0
    assert fan.native_max_value == 6
    assert light.native_min_value == 0
    assert light.native_max_value == 6
    assert flame.native_value == 1
    assert fan.native_value == 0
    assert light.native_value == 0


async def test_debounced_controls_send_one_latest_full_state_packet(hass) -> None:
    """Multiple edits inside the debounce window should produce one latest-state TX."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)

    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": _number_entity_id(entry.title, "Flame"),
            "value": 2,
        },
        blocking=True,
    )
    await hass.services.async_call(
        "number",
        "set_value",
        {
            "entity_id": _number_entity_id(entry.title, "Fan"),
            "value": 3,
        },
        blocking=True,
    )

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.attributes["operational_status"] == "pending"
    assert primary.attributes["pending_state"] == "On · Flame 2 · Fan 3"
    assert len(backend.sent_packets) == 0

    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    assert len(backend.sent_packets) == 1
    assert backend.sent_packets[0].state.flame == 2
    assert backend.sent_packets[0].state.fan == 3
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.state == "On · Flame 2 · Fan 3"
    assert primary.attributes["operational_status"] == "ready"
    assert primary.attributes["pending_state"] is None
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_REQUESTED


async def test_controls_show_desired_state_during_debounce_and_active_send_without_flicker(hass, monkeypatch) -> None:
    """Controls should keep showing desired values until TX finishes successfully."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    send_started = asyncio.Event()
    allow_send_finish = asyncio.Event()

    async def slow_send(self, packet):
        send_started.set()
        await allow_send_finish.wait()
        self.sent_packets.append(packet)
        return SendResult(packet=packet, backend_name=self.name)

    monkeypatch.setattr(FakeRFBackend, "send", slow_send)

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 3},
        blocking=True,
    )
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Fan"), "value": 6},
        blocking=True,
    )

    flame = hass.states.get(_number_entity_id(entry.title, "Flame"))
    fan = hass.states.get(_number_entity_id(entry.title, "Fan"))
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert flame is not None and flame.state == "3"
    assert fan is not None and fan.state == "6"
    assert primary is not None
    assert primary.state == "On · Flame 1"
    assert primary.attributes["pending_state"] == "On · Flame 3 · Fan 6"
    assert primary.attributes["operational_status"] == "pending"

    await asyncio.wait_for(send_started.wait(), timeout=1)
    await asyncio.sleep(0)

    flame = hass.states.get(_number_entity_id(entry.title, "Flame"))
    fan = hass.states.get(_number_entity_id(entry.title, "Fan"))
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert flame is not None and flame.state == "3"
    assert fan is not None and fan.state == "6"
    assert primary is not None
    assert primary.state == "On · Flame 1"
    assert primary.attributes["pending_state"] == "On · Flame 3 · Fan 6"
    assert primary.attributes["operational_status"] == "sending"

    allow_send_finish.set()
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    flame = hass.states.get(_number_entity_id(entry.title, "Flame"))
    fan = hass.states.get(_number_entity_id(entry.title, "Fan"))
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert flame is not None and flame.state == "3"
    assert fan is not None and fan.state == "6"
    assert primary is not None
    assert primary.state == "On · Flame 3 · Fan 6"
    assert primary.attributes["pending_state"] is None
    assert primary.attributes["operational_status"] == "ready"


async def _wait_for_control(predicate) -> None:
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0)


async def test_edits_during_tx_preserve_one_latest_full_state(hass, monkeypatch) -> None:
    """A completion must not erase newer intent or permit overlapping sends."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0
    hass.data[DOMAIN][DATA_CONFIRMATION_WINDOW_SECONDS] = 0
    started = asyncio.Event()
    finish = asyncio.Event()
    active = 0
    maximum_active = 0

    async def blocked_send(self, packet):
        nonlocal active, maximum_active
        active += 1
        maximum_active = max(maximum_active, active)
        self.sent_packets.append(packet)
        try:
            if len(self.sent_packets) == 1:
                started.set()
                await finish.wait()
            return SendResult(packet=packet, backend_name=self.name)
        finally:
            active -= 1

    monkeypatch.setattr(FakeRFBackend, "send", blocked_send)
    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    from custom_components.proflame2.services import async_stage_control_change

    try:
        await async_stage_control_change(hass, runtime, {CONF_FLAME: 2})
        await started.wait()
        await async_stage_control_change(hass, runtime, {CONF_LIGHT: 4})
        await async_stage_control_change(hass, runtime, {CONF_LIGHT: 6, CONF_FAN: 5})
        for _ in range(10):
            await asyncio.sleep(0)
        assert len(runtime.backend.sent_packets) == 1
        assert runtime.desired_state.light == 6
        finish.set()
        await _wait_for_control(lambda: runtime.desired_state is None)
        assert maximum_active == 1
        assert len(runtime.backend.sent_packets) == 2
        final = runtime.backend.sent_packets[-1].state
        assert (final.flame, final.light, final.fan) == (2, 6, 5)
        assert runtime_current_state(runtime) == final
    finally:
        finish.set()


async def test_return_to_baseline_during_tx_sends_corrective_state(hass, monkeypatch) -> None:
    """Returning to the accepted value is not a no-op while another value sends."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0
    hass.data[DOMAIN][DATA_CONFIRMATION_WINDOW_SECONDS] = 0
    started = asyncio.Event()
    finish = asyncio.Event()

    async def blocked_send(self, packet):
        self.sent_packets.append(packet)
        if len(self.sent_packets) == 1:
            started.set()
            await finish.wait()
        return SendResult(packet=packet, backend_name=self.name)

    monkeypatch.setattr(FakeRFBackend, "send", blocked_send)
    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    from custom_components.proflame2.services import async_stage_control_change

    try:
        await async_stage_control_change(hass, runtime, {CONF_FLAME: 3})
        await started.wait()
        await async_stage_control_change(hass, runtime, {CONF_FLAME: 1})
        finish.set()
        await _wait_for_control(lambda: runtime.active_send_task is None and runtime.debounce_task is None)
        assert [packet.state.flame for packet in runtime.backend.sent_packets] == [3, 1]
        assert runtime_current_state(runtime).flame == 1
    finally:
        finish.set()


async def test_flame_control_forces_power_on(hass) -> None:
    """Setting flame while off should create an ON desired state."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": _switch_entity_id(entry.title, "Power")},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 3},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    assert backend.sent_packets[-1].state.power is True
    assert backend.sent_packets[-1].state.flame == 3


async def test_number_controls_normalize_integer_like_input_and_reject_fractional_values(
    hass,
) -> None:
    """Whole-number values should stage as ints, while fractional levels are rejected."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 6.0},
        blocking=True,
    )

    assert runtime_entry.desired_state is not None
    assert runtime_entry.desired_state.flame == 6
    assert isinstance(runtime_entry.desired_state.flame, int)

    with pytest.raises(HomeAssistantError, match="Flame must be set to a whole-number level."):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 2.5},
            blocking=True,
        )

    assert runtime_entry.desired_state is not None
    assert runtime_entry.desired_state.flame == 6


async def test_power_off_preserves_existing_feature_values_in_controls_and_packet(
    hass,
) -> None:
    """Power OFF should preserve current feature values instead of resetting them."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(
        hass,
        options={
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_FRONT: True,
            CONF_AUX: False,
            CONF_CPI: False,
        },
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)
    await async_set_runtime_current_state(
        hass,
        runtime_entry,
        FireplaceState(
            power=True,
            flame=5,
            fan=3,
            light=2,
            front=True,
        ),
        source="observed_packet",
        confidence=STATE_CONFIDENCE_OBSERVED,
    )
    backend.sent_packets.clear()

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": _switch_entity_id(entry.title, "Power")},
        blocking=True,
    )

    primary = hass.states.get(_sensor_entity_id(entry.title))
    flame = hass.states.get(_number_entity_id(entry.title, "Flame"))
    fan = hass.states.get(_number_entity_id(entry.title, "Fan"))
    light = hass.states.get(_number_entity_id(entry.title, "Light"))
    front = hass.states.get(_switch_entity_id(entry.title, "Front Burner"))
    power = hass.states.get(_switch_entity_id(entry.title, "Power"))
    assert primary is not None
    assert primary.state == "On · Flame 5 · Fan 3 · Light 2 · Front On"
    assert primary.attributes["pending_state"] == "Off"
    assert power is not None and power.state == "off"
    assert flame is not None and flame.state == "5"
    assert fan is not None and fan.state == "3"
    assert light is not None and light.state == "2"
    assert front is not None and front.state == "on"

    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    packet = backend.sent_packets[-1]
    assert packet.state.power is False
    assert packet.state.flame == 5
    assert packet.state.fan == 3
    assert packet.state.light == 2
    assert packet.state.front is True

    primary = hass.states.get(_sensor_entity_id(entry.title))
    flame = hass.states.get(_number_entity_id(entry.title, "Flame"))
    fan = hass.states.get(_number_entity_id(entry.title, "Fan"))
    light = hass.states.get(_number_entity_id(entry.title, "Light"))
    front = hass.states.get(_switch_entity_id(entry.title, "Front Burner"))
    power = hass.states.get(_switch_entity_id(entry.title, "Power"))
    assert primary is not None
    assert primary.state == "Off"
    assert primary.attributes["power"] == "Off"
    assert primary.attributes["flame"] == "Level 5"
    assert primary.attributes["fan"] == "Level 3"
    assert primary.attributes["light"] == "Level 2"
    assert primary.attributes["front_burner"] == "On"
    assert primary.attributes["pending_state"] is None
    assert power is not None and power.state == "off"
    assert flame is not None and flame.state == "5"
    assert fan is not None and fan.state == "3"
    assert light is not None and light.state == "2"
    assert front is not None and front.state == "on"


async def test_power_on_after_power_off_preserves_prior_feature_values(hass) -> None:
    """Turning power back on should reuse the preserved off-state values."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(
        hass,
        options={
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_FRONT: True,
            CONF_AUX: False,
            CONF_CPI: False,
        },
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)
    await async_set_runtime_current_state(
        hass,
        runtime_entry,
        FireplaceState(
            power=False,
            flame=5,
            fan=3,
            light=2,
            front=True,
        ),
        source="observed_packet",
        confidence=STATE_CONFIDENCE_OBSERVED,
        packet=ProflamePacket.from_frame(
            ProflameFrame(
                serial_id=0x3B3F02,
                cmd1=0x20,
                err1=0x00,
                cmd2=0xB5,
                err2=0x00,
            ),
            source="observed_packet",
        ),
    )
    backend.sent_packets.clear()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": _switch_entity_id(entry.title, "Power")},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    packet = backend.sent_packets[-1]
    assert packet.state.power is True
    assert packet.state.flame == 5
    assert packet.state.fan == 3
    assert packet.state.light == 2
    assert packet.state.front is True


async def test_light_change_while_off_is_used_on_next_power_on(hass) -> None:
    """Changing light while off should update the retained value for power on."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(
        hass,
        options={
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_FRONT: False,
            CONF_AUX: False,
            CONF_CPI: False,
        },
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)
    await async_set_runtime_current_state(
        hass,
        runtime_entry,
        FireplaceState(power=False, flame=5, fan=0, light=2),
        source="observed_packet",
        confidence=STATE_CONFIDENCE_OBSERVED,
        packet=ProflamePacket.from_frame(
            ProflameFrame(
                serial_id=0x3B3F02,
                cmd1=0x20,
                err1=0x00,
                cmd2=0x05,
                err2=0x00,
            ),
            source="observed_packet",
        ),
    )
    backend.sent_packets.clear()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Light"), "value": 4},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    light = hass.states.get(_number_entity_id(entry.title, "Light"))
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert light is not None and light.state == "4"
    assert primary is not None
    assert primary.state == "Off"
    assert primary.attributes["light"] == "Level 4"
    assert primary.attributes["operational_status"] == "ready"
    assert primary.attributes["pending_state"] is None
    assert len(backend.sent_packets) == 0

    assert runtime_current_state(runtime_entry) == FireplaceState(power=False, flame=5, fan=0, light=4)

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": _switch_entity_id(entry.title, "Power")},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    packet = backend.sent_packets[-1]
    assert packet.state.power is True
    assert packet.state.flame == 5
    assert packet.state.light == 4


async def test_tx_failure_rolls_back_pending_controls(hass, monkeypatch) -> None:
    """A failed debounced TX should clear pending state and revert controls."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]

    async def fake_send(self, packet):
        raise RuntimeError("boom")

    monkeypatch.setattr(FakeRFBackend, "send", fake_send)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.state == "On · Flame 1"
    assert primary.attributes["operational_status"] == "failed"
    assert primary.attributes["pending_state"] is None
    assert primary.attributes["last_issue"] == "Transmit failed because boom; controls reverted to last known state."
    assert runtime_entry.desired_state is None


async def test_switch_turn_on_schedules_one_debounced_send_and_stays_on(hass) -> None:
    """Turning power on through the switch should debounce once and remain on after send."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": _switch_entity_id(entry.title, "Power")},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    backend.sent_packets.clear()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": _switch_entity_id(entry.title, "Power")},
        blocking=True,
    )

    assert runtime_entry.debounce_task is not None
    power_state = hass.states.get(_switch_entity_id(entry.title, "Power"))
    assert power_state is not None
    assert power_state.state == "on"

    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    assert len(backend.sent_packets) == 1
    assert backend.sent_packets[0].state.power is True
    power_state = hass.states.get(_switch_entity_id(entry.title, "Power"))
    assert power_state is not None
    assert power_state.state == "on"
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.attributes["operational_status"] == "ready"
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_REQUESTED


async def test_successful_learning_bootstrap_creates_known_observed_state(hass) -> None:
    """A learned entry should start from its final observed packet, not unknown."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Living Room Fireplace",
        data={
            "name": "Living Room Fireplace",
            CONF_BACKEND_TYPE: BACKEND_YARDSTICK,
            CONF_REMOTE_ID: 0x3B3F02,
            CONF_C1: 5,
            CONF_D1: 7,
            CONF_C2: 1,
            CONF_D2: 8,
            CONF_INITIAL_FRAME: {
                "serial_id": 0x3B3F02,
                "cmd1": 0x01,
                "err1": 0x76,
                "cmd2": 0x05,
                "err2": 0xBD,
            },
            CONF_INITIAL_PACKET_SOURCE: "observed_packet",
        },
        options={
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_FRONT: False,
            CONF_AUX: False,
            CONF_CPI: False,
        },
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.state == "On · Flame 5"
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_OBSERVED
    assert primary.attributes["operational_status"] == "ready"
    assert runtime_entry.last_packet is not None
    assert runtime_entry.last_packet.state.flame == 5


async def test_debounced_control_with_unknown_current_state_fails_visibly(hass) -> None:
    """Controls should fail loudly instead of staging from an unknown state."""

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)
    runtime_entry.last_packet = None

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": _switch_entity_id(entry.title, "Power")},
        blocking=True,
    )
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.attributes["operational_status"] == "failed"
    assert primary.attributes["last_issue"] == "Cannot stage fireplace control because current state is unknown."
    assert primary.attributes["pending_state"] is None
    assert runtime_entry.desired_state is None
    assert len(backend.sent_packets) == 0


async def test_existing_entry_without_persisted_state_initializes_safe_off_and_controls_work(
    hass,
) -> None:
    """Older learned entries without runtime state should fall back to safe OFF."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Legacy Fireplace",
        data={
            "name": "Legacy Fireplace",
            CONF_BACKEND_TYPE: BACKEND_YARDSTICK,
            CONF_REMOTE_ID: 0x3B3F02,
            CONF_C1: 5,
            CONF_D1: 7,
            CONF_C2: 1,
            CONF_D2: 8,
        },
        options={
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_FRONT: False,
            CONF_AUX: False,
            CONF_CPI: False,
        },
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.state == "Off"
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_RESTORED
    assert (
        primary.attributes["last_issue"]
        == "State initialized from safe defaults; no observed fireplace state was available."
    )


async def test_flame_change_from_safe_off_fallback_forces_power_on_and_sends(hass, monkeypatch) -> None:
    """Fallback OFF state should still allow normal staged control sends."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    sent_packets = []

    async def fake_send(self, packet):
        sent_packets.append(packet)
        from custom_components.proflame2.rf.base import SendResult

        return SendResult(packet=packet, backend_name="yardstick")

    monkeypatch.setattr("custom_components.proflame2.rf.yardstick.YardStickBackend.send", fake_send)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Legacy Fireplace",
        data={
            "name": "Legacy Fireplace",
            CONF_BACKEND_TYPE: BACKEND_YARDSTICK,
            CONF_REMOTE_ID: 0x3B3F02,
            CONF_C1: 5,
            CONF_D1: 7,
            CONF_C2: 1,
            CONF_D2: 8,
        },
        options={
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_FRONT: False,
            CONF_AUX: False,
            CONF_CPI: False,
        },
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 6},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    assert len(sent_packets) == 1
    assert sent_packets[0].state.power is True
    assert sent_packets[0].state.flame == 6


async def test_debounce_task_exception_is_logged_and_surfaces_last_issue(hass, monkeypatch, caplog) -> None:
    """Unexpected debounce-task failures should be logged and reflected in runtime state."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]

    async def fake_execute(*args, **kwargs):
        raise ValueError("explode")

    monkeypatch.setattr(
        "custom_components.proflame2.services._async_execute_requested_state",
        fake_execute,
    )
    caplog.set_level(logging.INFO, logger="custom_components.proflame2.services")

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.attributes["operational_status"] == "failed"
    assert primary.attributes["pending_state"] is None
    assert primary.attributes["last_issue"] == "ValueError: explode."
    assert runtime_entry.desired_state is None
    assert "debounce task failed" in caplog.text
    assert "Traceback" in caplog.text
    assert "debounced send terminal result=exception" in caplog.text


async def test_debounced_send_logs_terminal_success(hass, caplog) -> None:
    """A successful debounced send should always emit a terminal success log."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    caplog.set_level(logging.INFO, logger="custom_components.proflame2.services")

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    assert "packet build start" in caplog.text
    assert "PROFLAME_TX_PRESEND" in caplog.text


async def test_send_does_not_start_confirmation_for_backend_without_receive(hass, monkeypatch, caplog) -> None:
    """Backends that report can_receive=False should not enter the confirmation window."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 20.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)

    async def fake_capabilities():
        return BackendCapabilities(can_send=True, can_receive=False, can_learn=False)

    async def fail_receive(timeout: float | None = None):
        raise AssertionError("receive() should not be called when can_receive=False")

    monkeypatch.setattr(backend, "capabilities", fake_capabilities)
    monkeypatch.setattr(backend, "receive", fail_receive)
    caplog.set_level(logging.INFO, logger="custom_components.proflame2.services")

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.attributes["operational_status"] == "ready"
    assert runtime_entry.confirmation_task is None
    assert "starting post-TX confirmation" not in caplog.text
    assert "post-TX confirmation started" not in caplog.text
    assert "source=debounced_control" in caplog.text
    assert "cmd1=0x01" in caplog.text
    assert "backend send start" in caplog.text
    assert "send execution succeeded" in caplog.text
    assert "debounced send terminal result=succeeded" in caplog.text


async def test_send_starts_confirmation_for_backend_with_receive(hass, monkeypatch, caplog) -> None:
    """Backends that report can_receive=True should enter the confirmation window."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 20.0
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_RECEIVE_TIMEOUT_SECONDS] = 0.01

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)

    async def fake_capabilities():
        return BackendCapabilities(can_send=True, can_receive=True, can_learn=False)

    monkeypatch.setattr(backend, "capabilities", fake_capabilities)
    backend.queue_packets(None)
    caplog.set_level(logging.INFO, logger="custom_components.proflame2.services")

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert "starting post-TX confirmation" in caplog.text


async def test_restarting_pre_send_debounce_logs_timer_cancel_without_terminal_cancel(hass, caplog) -> None:
    """Restarting the debounce window should not look like a cancelled send."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.05
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    caplog.set_level(logging.DEBUG, logger="custom_components.proflame2.services")

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4},
        blocking=True,
    )
    await asyncio.sleep(0.01)
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Fan"), "value": 2},
        blocking=True,
    )
    await asyncio.sleep(0.08)
    await hass.async_block_till_done()

    assert "debounce_timer_cancelled reason=restart_debounce_after_new_user_edit" in caplog.text
    assert "debounced send terminal result=cancelled" not in caplog.text


async def test_power_off_from_on_state_transmits_without_cancellation(hass, caplog) -> None:
    """Once debounce fires, the active send must not cancel itself before backend TX."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)

    caplog.set_level(logging.INFO, logger="custom_components.proflame2.services")

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": _switch_entity_id(entry.title, "Power")},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    assert len(backend.sent_packets) == 1
    assert backend.sent_packets[0].state.power is False
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.state == "Off"
    assert "backend send start" in caplog.text
    assert "debounced send terminal result=succeeded" in caplog.text
    assert "send execution cancelled" not in caplog.text


async def test_debounced_send_timeout_fails_visibly(hass, monkeypatch) -> None:
    """A hung backend send should end in a visible timeout, not a silent rollback."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0
    monkeypatch.setattr("custom_components.proflame2.services.BACKEND_SEND_TIMEOUT_SECONDS", 0.01)

    async def fake_send(self, packet):
        await asyncio.sleep(1)

    monkeypatch.setattr("custom_components.proflame2.rf.yardstick.YardStickBackend.send", fake_send)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Living Room Fireplace",
        data={
            "name": "Living Room Fireplace",
            CONF_BACKEND_TYPE: BACKEND_YARDSTICK,
            CONF_REMOTE_ID: 0x3B3F02,
            CONF_C1: 5,
            CONF_D1: 7,
            CONF_C2: 1,
            CONF_D2: 8,
        },
        options={
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_FRONT: False,
            CONF_AUX: False,
            CONF_CPI: False,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 6},
        blocking=True,
    )
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.attributes["operational_status"] == "failed"
    assert (
        primary.attributes["last_issue"] == "Transmit timed out after 0 seconds; controls reverted to last known state."
    )


async def test_send_failure_logs_backend_cause_without_packet_debug(hass, monkeypatch, caplog) -> None:
    """Normal HA logs should show the backend/controller failure cause without packet debug."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    async def fake_send(self, packet):
        raise RuntimeError("controller unavailable")

    monkeypatch.setattr(FakeRFBackend, "send", fake_send)
    caplog.set_level(logging.ERROR, logger="custom_components.proflame2.services")

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    assert "send execution failed" in caplog.text
    assert "RuntimeError: controller unavailable" in caplog.text


async def test_missing_lilygo_confirmation_has_actionable_message_without_retry(hass, monkeypatch, caplog):
    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0
    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    previous_state = runtime_current_state(runtime)
    previous_confidence = runtime.state_confidence
    attempts = []

    async def missing_confirmation(self, packet):
        attempts.append(packet)
        raise ESPHomeTXConfirmationError("endpoint telemetry did not confirm the request")

    monkeypatch.setattr(FakeRFBackend, "send", missing_confirmation)
    caplog.set_level(logging.ERROR, logger="custom_components.proflame2.services")
    await hass.services.async_call(
        "number", "set_value", {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4}, blocking=True
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()
    primary = hass.states.get(_sensor_entity_id(entry.title))
    message = primary.attributes["last_issue"]
    assert message.startswith("LilyGO did not confirm sending the command.")
    assert "powered on and connected to Wi-Fi" in message
    assert "may still have been sent; check the fireplace before trying again" in message
    assert "Home Assistant restored the controls to their previous settings." in message
    assert "ESPHome backend" not in message
    assert "endpoint telemetry" not in message
    assert len(message) <= 255  # HA also exposes this text as a sensor state.
    assert "ESPHomeTXConfirmationError: endpoint telemetry did not confirm the request" in caplog.text
    assert len(attempts) == 1
    assert runtime_current_state(runtime) == previous_state
    assert runtime.state_confidence == previous_confidence
    assert runtime.desired_state is None
    assert primary.attributes["operational_status"] == "failed"


@pytest.mark.parametrize("wrapped", [False, True])
async def test_offline_lilygo_guidance_preserves_rollback_and_technical_log(hass, monkeypatch, caplog, wrapped):
    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0
    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    previous = runtime_current_state(runtime)
    confidence = runtime.state_confidence
    attempts = []

    async def offline(self, packet):
        attempts.append(packet)
        error = ESPHomeControllerOfflineError(
            "Linked ESPHome controller is offline; unavailable proflame2_last_payload_length"
        )
        if wrapped:
            raise RuntimeError(f"ESPHome backend is unavailable: {error}") from error
        raise error

    monkeypatch.setattr(FakeRFBackend, "send", offline)
    caplog.set_level(logging.ERROR, logger="custom_components.proflame2.services")
    await hass.services.async_call(
        "number", "set_value", {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4}, blocking=True
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()
    primary = hass.states.get(_sensor_entity_id(entry.title))
    message = primary.attributes["last_issue"]
    assert message.startswith("LilyGO is unavailable.")
    assert "may be powered off" in message
    assert "Wi-Fi/network connection" in message
    assert "restored the controls to their previous settings" in message
    assert "proflame2_last_payload_length" not in message
    assert len(message) <= 255
    assert "unavailable proflame2_last_payload_length" in caplog.text
    assert len(attempts) == 1
    assert runtime_current_state(runtime) == previous
    assert runtime.state_confidence == confidence
    assert runtime.desired_state is None
    assert primary.attributes["operational_status"] == "failed"


def test_disabled_telemetry_keeps_specific_error_instead_of_power_guidance():
    from custom_components.proflame2.services import _transmit_failure_message

    error = ESPHomeControllerUnavailableError("Enable the required telemetry entities: last_request_id (disabled)")
    message = _transmit_failure_message(error)
    assert "Enable the required telemetry entities" in message
    assert "powered off" not in message
    # An unrelated exception context is not an explicit backend wrapper.
    error.__context__ = ESPHomeControllerOfflineError("offline")
    assert _transmit_failure_message(error) == message


async def test_debug_logging_enables_packet_debug_for_control_send_path(hass, monkeypatch) -> None:
    """The config-entry debug flag should activate packet debug outside learning too."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.0

    enable_calls: list[str] = []
    packet_logs: list[str] = []

    async def fake_enable_packet_debug_logging(_hass):
        enable_calls.append("enabled")
        return PacketDebugLogPaths(
            primary_log_path=Path("/config/proflame2_debug.log"),
            decode_failure_log_path=Path("/config/proflame2_decode_failures.log"),
        )

    class FakePacketLogger:
        def log(self, level, message, *args):
            packet_logs.append(message % args if args else message)

        def exception(self, message, *args):
            packet_logs.append(message % args if args else message)

    monkeypatch.setattr(
        "custom_components.proflame2.runtime.async_enable_packet_debug_logging",
        fake_enable_packet_debug_logging,
    )
    monkeypatch.setattr(
        "custom_components.proflame2.services.get_packet_debug_logger",
        lambda: FakePacketLogger(),
    )

    entry = _add_entry(
        hass,
        options={
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_FRONT: False,
            CONF_AUX: False,
            CONF_CPI: False,
            CONF_DEBUG_LOGGING: True,
        },
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert enable_calls == ["enabled"]

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 2},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    assert any("desired state staged" in message for message in packet_logs)
    assert any("debounce task fired" in message for message in packet_logs)
    assert any("send execution started" in message for message in packet_logs)
    assert any("send execution succeeded" in message for message in packet_logs)


async def test_post_tx_confirmation_updates_state_confidence_to_observed(hass) -> None:
    """A valid queued echo should flip state_confidence from requested to observed."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.05
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_RECEIVE_TIMEOUT_SECONDS] = 0.01

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)
    backend.queue_packets(
        ProflamePacket.from_frame(
            ProflameFrame(
                serial_id=0x3B3F02,
                cmd1=0x01,
                err1=0x76,
                cmd2=0x02,
                err2=0x6A,
            ),
            source="observed_packet",
        )
    )

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 2},
        blocking=True,
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_OBSERVED
    assert primary.attributes["operational_status"] == "ready"


async def test_post_tx_confirmation_ignores_mismatched_state_echo(hass, caplog) -> None:
    """A stale same-remote packet should not roll back a successful send."""

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.05
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_RECEIVE_TIMEOUT_SECONDS] = 0.01

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)
    await async_set_runtime_current_state(
        hass,
        runtime_entry,
        FireplaceState(power=False, flame=0),
        source="test_setup",
        confidence=STATE_CONFIDENCE_OBSERVED,
    )
    backend.queue_packets(
        ProflamePacket.from_frame(
            ProflameFrame(
                serial_id=0x3B3F02,
                cmd1=0x00,
                err1=0x57,
                cmd2=0x01,
                err2=0x39,
            ),
            source="observed_packet",
        )
    )
    caplog.set_level(logging.INFO, logger="custom_components.proflame2.services")

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 1},
        blocking=True,
    )
    await asyncio.sleep(0.08)
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.state == "On · Flame 1"
    assert primary.attributes["flame"] == "Level 1"
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_REQUESTED
    assert primary.attributes["operational_status"] == "ready"
    assert "post-TX confirmation observed state=Off match=no" in caplog.text
    assert "post-TX confirmation ignored mismatched state observed=Off expected=On" in caplog.text


@pytest.mark.parametrize("action", ["entity", "service"])
async def test_successful_send_with_active_listening_is_ready_until_remote_observation(hass, action):
    """Local TX completion is ready/requested; RX independently establishes observed state."""

    from custom_components.proflame2.protocol.encoder import encode_packet

    hass.data.setdefault(DOMAIN, {})[DATA_ACTIVE_LISTENING] = True
    hass.data[DOMAIN][DATA_CONTROL_DEBOUNCE_SECONDS] = 0.001
    hass.data[DOMAIN][DATA_CONFIRMATION_RECEIVE_TIMEOUT_SECONDS] = 0.01
    entry = _add_entry(hass, remote_id=0x123456)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime.backend
    assert isinstance(backend, FakeRFBackend)
    if action == "entity":
        await hass.services.async_call(
            "number", "set_value", {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 3}, blocking=True
        )
    else:
        await hass.services.async_call(DOMAIN, "set_state", {"power": True, "flame": 3}, blocking=True)
    async with asyncio.timeout(2):
        while len(backend.sent_packets) != 1 or runtime.control_task is not None:
            await asyncio.sleep(0.001)
    await hass.async_block_till_done()
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary.attributes["operational_status"] == "ready"
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_REQUESTED
    assert runtime.confirmation_task is None
    listener = runtime.active_listener_task
    assert listener is not None and not listener.done()
    observed_state = FireplaceState(True, flame=5)
    backend.queue_packets(encode_packet(observed_state, runtime.remote_profile, source="observed_packet"))
    async with asyncio.timeout(2):
        while runtime.state_confidence != STATE_CONFIDENCE_OBSERVED:
            await asyncio.sleep(0.001)
    await hass.async_block_till_done()
    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert runtime_current_state(runtime) == observed_state
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_OBSERVED
    assert primary.attributes["operational_status"] == "ready"
    assert runtime.active_listener_task is listener and not listener.done()
    assert len(backend.sent_packets) == 1


async def test_active_listening_updates_current_state_when_forced_in_tests(hass) -> None:
    """The hidden active-listening mode should update current state from observed packets."""

    hass.data.setdefault(DOMAIN, {})[DATA_ACTIVE_LISTENING] = True
    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_RECEIVE_TIMEOUT_SECONDS] = 0.01

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)

    backend.queue_packets(
        ProflamePacket.from_frame(
            ProflameFrame(
                serial_id=0x3B3F02,
                cmd1=0x01,
                err1=0x76,
                cmd2=0x03,
                err2=0x8B,
            ),
            source="observed_packet",
        )
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.state == "On · Flame 3"
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_OBSERVED


_NATIVE_THERMOSTAT_ERROR = (
    "Fireplace Thermostat or SMART mode is active - only the original remote can be used at this time. "
    "To enable Home Assistant control, use the original remote to turn these settings OFF."
)


def _native_control_packet(runtime, cmd1, cmd2):
    from custom_components.proflame2.protocol.ecc import err1_for, err2_for

    profile = runtime.remote_profile
    frame = ProflameFrame(profile.serial_id, cmd1, err1_for(cmd1, profile.ecc), cmd2, err2_for(cmd2, profile.ecc))
    return ProflamePacket.from_frame(frame, source="observed_packet")


@pytest.mark.parametrize("cmd1,cmd2", [(0x56, 0x20), (0x57, 0x26)], ids=["thermostat-idle", "smart-heating"])
async def test_native_thermostat_blocks_fireplace_commands_until_manual_observation(hass, cmd1, cmd2):
    from custom_components.proflame2.const import CONF_ALLOW_FLAME_OFF_WHEN_ON, CONF_PROFILES
    from custom_components.proflame2.services import async_apply_observed_packet

    entry = _add_entry(
        hass,
        options={
            CONF_LIGHT: True,
            CONF_FAN: True,
            CONF_ALLOW_FLAME_OFF_WHEN_ON: True,
            CONF_PROFILES: {"off": {"name": "Off", CONF_POWER: False, CONF_FLAME: 0}},
        },
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    observed = _native_control_packet(runtime, cmd1, cmd2)
    await async_apply_observed_packet(hass, runtime, observed)
    power_entity = {"entity_id": _switch_entity_id(entry.title, "Power")}
    commands = (
        ("number", "set_value", {"entity_id": _number_entity_id(entry.title, "Light"), "value": 4}),
        ("number", "set_value", {"entity_id": _number_entity_id(entry.title, "Fan"), "value": 3}),
        ("switch", "turn_on", power_entity),
        ("switch", "turn_off", power_entity),
        (DOMAIN, "set_state", {CONF_POWER: False}),
        (DOMAIN, "set_state", {CONF_POWER: True, CONF_FLAME: 2}),
        (DOMAIN, "apply_profile", {"profile_id": "off"}),
    )
    for domain, service, data in commands:
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call(domain, service, data, blocking=True)
        assert str(error.value) == _NATIVE_THERMOSTAT_ERROR
    assert runtime_current_state(runtime) == observed.state
    assert runtime.desired_state is None
    assert runtime.backend.sent_packets == []

    # A restart does not establish that the native remote left thermostat mode.
    assert await hass.config_entries.async_reload(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    with pytest.raises(HomeAssistantError) as error:
        await hass.services.async_call(DOMAIN, "set_state", {CONF_POWER: False}, blocking=True)
    assert str(error.value) == _NATIVE_THERMOSTAT_ERROR
    assert runtime.backend.sent_packets == []

    await async_apply_observed_packet(hass, runtime, _native_control_packet(runtime, 0x54, 0x26))
    await hass.services.async_call(DOMAIN, "set_state", {CONF_POWER: True, CONF_FLAME: 2}, blocking=True)
    assert len(runtime.backend.sent_packets) == 1
    assert runtime.backend.sent_packets[0].state.flame == 2


@pytest.mark.parametrize("during_handoff", [False, True], ids=["debounce", "rx-handoff"])
async def test_native_thermostat_blocks_queued_fireplace_command(hass, monkeypatch, during_handoff):
    from custom_components.proflame2 import services

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.02
    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    await services.async_apply_observed_packet(hass, runtime, _native_control_packet(runtime, 0x55, 0x26))
    thermostat = _native_control_packet(runtime, 0x56, 0x20)
    restored_rx = []
    if during_handoff:

        async def observe_during_stop(entry):
            await services.async_apply_observed_packet(hass, entry, thermostat)

        async def restore_rx(entry):
            restored_rx.append(entry.config_entry_id)

        monkeypatch.setattr(services, "_async_stop_rx", observe_during_stop)
        monkeypatch.setattr(services, "async_sync_runtime_rx_policy", restore_rx)

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": _switch_entity_id(entry.title, "Power")}, blocking=True
    )
    assert runtime.control_intents.pending is not None
    if not during_handoff:
        await services.async_apply_observed_packet(hass, runtime, thermostat)
    await hass.async_block_till_done()

    assert runtime.backend.sent_packets == []
    assert runtime_current_state(runtime) == thermostat.state
    assert runtime.desired_state is None
    assert runtime.control_intents.pending is None
    assert runtime.control_intents.in_flight is None
    assert runtime.last_error == _NATIVE_THERMOSTAT_ERROR
    assert restored_rx == ([entry.entry_id] if during_handoff else [])


async def test_control_actions_fail_quickly_when_runtime_entry_is_shutting_down(hass) -> None:
    """Controls should not stage or send new work once shutdown has started."""

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    runtime_entry.shutting_down = True
    runtime_entry.shutdown_reason = "config_entry_unload"

    with pytest.raises(HomeAssistantError, match="shutting down"):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": _switch_entity_id(entry.title, "Power")},
            blocking=True,
        )


async def test_homeassistant_stop_closes_backend_and_marks_shutdown(hass, monkeypatch) -> None:
    """Home Assistant stop should shut down runtime backends without unloading entries first."""

    entry = _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    close_reasons: list[str | None] = []

    async def fake_close(*, reason: str | None = None) -> None:
        close_reasons.append(reason)

    monkeypatch.setattr(runtime_entry.backend, "close", fake_close)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert runtime_entry.shutting_down is True
    assert runtime_entry.shutdown_reason == "ha_shutdown"
    assert close_reasons == ["ha_shutdown"]


async def test_startup_restores_last_known_state_without_transmitting(hass) -> None:
    """Persisted runtime state should restore on startup with restored confidence."""

    entry = _add_entry(hass)
    await _runtime_store(hass).async_save(
        {
            entry.entry_id: {
                "state": {
                    "power": True,
                    "flame": 4,
                    "fan": 1,
                    "light": 0,
                    "front": False,
                    "aux": False,
                    "thermostat": False,
                    "cpi": False,
                },
                "state_confidence": STATE_CONFIDENCE_RESTORED,
                "source": "restored_state",
            }
        }
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    runtime_entry = async_get_runtime_entries(hass)[entry.entry_id]
    backend = runtime_entry.backend
    assert isinstance(backend, FakeRFBackend)
    assert len(backend.sent_packets) == 0

    primary = hass.states.get(_sensor_entity_id(entry.title))
    assert primary is not None
    assert primary.state == "On · Flame 4 · Fan 1"
    assert primary.attributes["state_confidence"] == STATE_CONFIDENCE_RESTORED
    assert primary.attributes["operational_status"] == "ready"


@pytest.mark.parametrize("enabled", [False, True])
async def test_observed_flame_zero_is_honest_in_number_ui_and_survives_reload(hass, enabled):
    from custom_components.proflame2.const import CONF_ALLOW_FLAME_OFF_WHEN_ON
    from custom_components.proflame2.protocol.encoder import encode_packet
    from custom_components.proflame2.services import async_apply_observed_packet

    entry = _add_entry(hass, options={CONF_FAN: True, CONF_LIGHT: True, CONF_ALLOW_FLAME_OFF_WHEN_ON: enabled})
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    packet = encode_packet(
        FireplaceState(True, flame=0, fan=3, light=2), runtime.remote_profile, allow_flame_off_when_on=True
    )
    await async_apply_observed_packet(hass, runtime, packet)
    await hass.async_block_till_done()
    number = hass.states.get(_number_entity_id(entry.title, "Flame"))
    assert float(number.state) == 0
    assert number.attributes["min"] == 0
    assert runtime.backend.sent_packets == []
    if not enabled:
        with pytest.raises(HomeAssistantError, match="flame"):
            await hass.services.async_call(
                "number", "set_value", {"entity_id": _number_entity_id(entry.title, "Light"), "value": 4}, blocking=True
            )
        assert runtime.backend.sent_packets == []
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    restored = async_get_runtime_entries(hass)[entry.entry_id]
    assert runtime_current_state(restored) == packet.state
    assert restored.allow_flame_off_when_on is enabled
    assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == 0
    assert restored.backend.sent_packets == []


@pytest.mark.parametrize("extended", [False, True])
async def test_flame_zero_service_entity_profile_and_coalescing(hass, extended):
    from custom_components.proflame2.const import CONF_ALLOW_FLAME_OFF_WHEN_ON, CONF_PROFILES
    from custom_components.proflame2.protocol.decoder import decode_state

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data[DOMAIN][DATA_CONFIRMATION_WINDOW_SECONDS] = 0
    data = (
        {
            CONF_PROTOCOL_VARIANT: PROTOCOL_VARIANT_EXTENDED_10_WORD,
            CONF_EXTENDED_W4_BASE: 0x80,
            CONF_EXTENDED_W6: 20,
            CONF_EXTENDED_W7: 200,
            CONF_EXTENDED_W8: 0,
        }
        if extended
        else {}
    )
    entry = _add_entry(
        hass,
        profile_data=data,
        options={
            CONF_FAN: True,
            CONF_LIGHT: True,
            CONF_AUX: True,
            CONF_FRONT: True,
            CONF_CPI: not extended,
            CONF_ALLOW_FLAME_OFF_WHEN_ON: True,
            CONF_PROFILES: {
                "lights": {
                    "name": "Lights",
                    CONF_POWER: True,
                    CONF_FLAME: 0,
                    CONF_FAN: 3,
                    CONF_LIGHT: 2,
                    CONF_AUX: True,
                }
            },
        },
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    await hass.services.async_call(
        DOMAIN,
        "set_state",
        {CONF_POWER: True, CONF_FLAME: 0, CONF_FAN: 3, CONF_LIGHT: 6, CONF_AUX: True},
        blocking=True,
    )
    zero = runtime_current_state(runtime)
    assert zero == FireplaceState(True, flame=0, fan=3, light=6, aux=True, cpi=extended)
    assert runtime.backend.sent_packets[-1].frame.cmd1 & 1
    assert runtime.backend.sent_packets[-1].frame.cmd2 & 7 == 0
    await hass.services.async_call(
        "number", "set_value", {"entity_id": _number_entity_id(entry.title, "Light"), "value": 2}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": _number_entity_id(entry.title, "Fan"), "value": 6}, blocking=True
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": _switch_entity_id(entry.title, "Power")}, blocking=True
    )
    await asyncio.sleep(0.05)
    assert runtime_current_state(runtime) == FireplaceState(True, flame=0, fan=6, light=2, aux=True, cpi=extended)
    for packet in runtime.backend.sent_packets:
        assert packet.state.flame == 0 and packet.state.power
        assert decode_state(packet.frame, runtime.remote_profile) == packet.state
    await hass.services.async_call(DOMAIN, "apply_profile", {"profile_id": "lights"}, blocking=True)
    assert runtime_current_state(runtime) == FireplaceState(True, flame=0, fan=3, light=2, aux=True, cpi=extended)
    await hass.services.async_call(
        "number", "set_value", {"entity_id": _number_entity_id(entry.title, "Flame"), "value": 4}, blocking=True
    )
    await asyncio.sleep(0.05)
    assert runtime_current_state(runtime) == FireplaceState(True, flame=4, fan=3, light=2, aux=True, cpi=extended)


@pytest.mark.parametrize("value", [-1, 7, 0.5, "0.5", True])
async def test_flame_zero_service_rejects_invalid_levels_before_tx(hass, value):
    from custom_components.proflame2.const import CONF_ALLOW_FLAME_OFF_WHEN_ON

    entry = _add_entry(hass, options={CONF_ALLOW_FLAME_OFF_WHEN_ON: True})
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    with pytest.raises((HomeAssistantError, ValueError)):
        await hass.services.async_call(DOMAIN, "set_state", {CONF_POWER: True, CONF_FLAME: value}, blocking=True)
    assert runtime.backend.sent_packets == []


async def test_flame_zero_confirmation_retains_zero_and_accessory_state(hass):
    from custom_components.proflame2.const import CONF_ALLOW_FLAME_OFF_WHEN_ON
    from custom_components.proflame2.protocol.encoder import encode_packet

    hass.data.setdefault(DOMAIN, {})[DATA_CONFIRMATION_WINDOW_SECONDS] = 0.05
    hass.data[DOMAIN][DATA_CONFIRMATION_RECEIVE_TIMEOUT_SECONDS] = 0.01
    entry = _add_entry(hass, options={CONF_FAN: True, CONF_LIGHT: True, CONF_ALLOW_FLAME_OFF_WHEN_ON: True})
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    zero = FireplaceState(True, flame=0, fan=3, light=2)
    runtime.backend.queue_packets(encode_packet(zero, runtime.remote_profile, allow_flame_off_when_on=True))
    await hass.services.async_call(
        DOMAIN, "set_state", {CONF_POWER: True, CONF_FLAME: 0, CONF_FAN: 3, CONF_LIGHT: 2}, blocking=True
    )
    await asyncio.sleep(0.07)
    await hass.async_block_till_done()
    assert runtime_current_state(runtime) == zero
    assert runtime.state_confidence == STATE_CONFIDENCE_OBSERVED
    assert len(runtime.backend.sent_packets) == 1
    assert runtime.backend.sent_packets[0].state == zero


@pytest.mark.parametrize("extended", [False, True])
async def test_restart_off_light_edit_and_zero_flame_power_on_match_entity_states(hass, extended):
    """Reproduce the reported sequence through HA's standard entity services."""
    from custom_components.proflame2.const import CONF_ALLOW_FLAME_OFF_WHEN_ON

    hass.data.setdefault(DOMAIN, {})[DATA_CONTROL_DEBOUNCE_SECONDS] = 0.01
    hass.data[DOMAIN][DATA_CONFIRMATION_WINDOW_SECONDS] = 0
    data = (
        {
            CONF_PROTOCOL_VARIANT: PROTOCOL_VARIANT_EXTENDED_10_WORD,
            CONF_EXTENDED_W4_BASE: 0x80,
            CONF_EXTENDED_W6: 20,
            CONF_EXTENDED_W7: 200,
            CONF_EXTENDED_W8: 0,
        }
        if extended
        else {}
    )
    entry = _add_entry(
        hass, profile_data=data, options={CONF_FAN: True, CONF_LIGHT: True, CONF_ALLOW_FLAME_OFF_WHEN_ON: True}
    )
    await _runtime_store(hass).async_save(
        {
            entry.entry_id: {
                "state": {"power": False, "flame": 0, "fan": 0, "light": 2},
                "state_confidence": STATE_CONFIDENCE_RESTORED,
            }
        }
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    assert not runtime_current_state(runtime).power
    assert runtime.backend.sent_packets == []
    assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == 0

    async def set_number(name, value):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": _number_entity_id(entry.title, name), "value": value}, blocking=True
        )
        await asyncio.sleep(0.03)
        await hass.async_block_till_done()

    await set_number("Light", 0)
    assert runtime.backend.sent_packets == []
    assert runtime_current_state(runtime).flame == 0
    assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == 0
    assert float(hass.states.get(_number_entity_id(entry.title, "Light")).state) == 0
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": _switch_entity_id(entry.title, "Power")}, blocking=True
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()
    assert runtime.backend.sent_packets[-1].state == FireplaceState(True, flame=1, fan=0, light=0)
    assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == 1
    assert float(hass.states.get(_number_entity_id(entry.title, "Fan")).state) == 0

    await set_number("Light", 6)
    assert runtime.backend.sent_packets[-1].state == FireplaceState(True, flame=1, fan=0, light=6)
    assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == 1
    await set_number("Flame", 0)
    assert runtime.backend.sent_packets[-1].state == FireplaceState(True, flame=0, fan=0, light=6)
    assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == 0

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": _switch_entity_id(entry.title, "Power")}, blocking=True
    )
    await asyncio.sleep(0.03)
    await hass.async_block_till_done()
    assert runtime.backend.sent_packets[-1].state == FireplaceState(False, flame=0, fan=0, light=6)
    assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == 0
    count = len(runtime.backend.sent_packets)
    await set_number("Light", 2)
    assert len(runtime.backend.sent_packets) == count
    assert runtime_current_state(runtime) == FireplaceState(False, flame=0, fan=0, light=2)


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    "power,flame,explicit",
    [(False, 0, None), (False, 4, None), (True, 0, None), (True, 3, None), (False, 0, 0), (False, 0, 4)],
)
async def test_service_power_on_only_ignites_for_implicit_off_zero(hass, enabled, power, flame, explicit):
    from custom_components.proflame2.const import CONF_ALLOW_FLAME_OFF_WHEN_ON
    from custom_components.proflame2.protocol.encoder import encode_packet

    entry = _add_entry(hass, options={CONF_FAN: True, CONF_LIGHT: True, CONF_ALLOW_FLAME_OFF_WHEN_ON: enabled})
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    state = FireplaceState(power, flame=flame, fan=3, light=2)
    packet = encode_packet(state, runtime.remote_profile, allow_flame_off_when_on=True, allow_power_off_flame=True)
    await async_set_runtime_current_state(
        hass, runtime, state, packet=packet, source="observed_packet", confidence=STATE_CONFIDENCE_OBSERVED
    )
    data = {CONF_POWER: True}
    if explicit is not None:
        data.update({CONF_FLAME: explicit, CONF_FAN: 3, CONF_LIGHT: 2})
    expected = explicit if explicit is not None else (1 if not power and flame == 0 else flame)
    if expected == 0 and not enabled:
        with pytest.raises(HomeAssistantError, match="flame"):
            await hass.services.async_call(DOMAIN, "set_state", data, blocking=True)
        assert runtime.backend.sent_packets == []
        assert runtime_current_state(runtime) == state
    else:
        await hass.services.async_call(DOMAIN, "set_state", data, blocking=True)
        await hass.async_block_till_done()
        expected_state = FireplaceState(True, flame=expected, fan=3, light=2)
        assert runtime.backend.sent_packets[-1].state == expected_state
        assert runtime_current_state(runtime) == expected_state
        assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == expected


@pytest.mark.parametrize("enabled", [False, True])
async def test_off_zero_accessory_edit_keeps_actual_flame_and_ui_zero(hass, enabled):
    from custom_components.proflame2.const import CONF_ALLOW_FLAME_OFF_WHEN_ON

    entry = _add_entry(hass, options={CONF_FAN: True, CONF_LIGHT: True, CONF_ALLOW_FLAME_OFF_WHEN_ON: enabled})
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    await async_set_runtime_current_state(
        hass,
        runtime,
        FireplaceState(False, flame=0, light=2),
        source="observed_packet",
        confidence=STATE_CONFIDENCE_OBSERVED,
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": _number_entity_id(entry.title, "Light"), "value": 0}, blocking=True
    )
    await hass.async_block_till_done()
    assert runtime_current_state(runtime) == FireplaceState(False, flame=0, light=0)
    assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == 0
    assert runtime.backend.sent_packets == []


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("flame", [0, 4])
async def test_power_off_service_without_flame_preserves_current_settings(hass, enabled, flame):
    from custom_components.proflame2.const import CONF_ALLOW_FLAME_OFF_WHEN_ON
    from custom_components.proflame2.protocol.encoder import encode_packet

    entry = _add_entry(hass, options={CONF_FAN: True, CONF_LIGHT: True, CONF_ALLOW_FLAME_OFF_WHEN_ON: enabled})
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    state = FireplaceState(True, flame=flame, fan=3, light=2)
    packet = encode_packet(state, runtime.remote_profile, allow_flame_off_when_on=True)
    await async_set_runtime_current_state(
        hass, runtime, state, packet=packet, source="observed_packet", confidence=STATE_CONFIDENCE_OBSERVED
    )
    await hass.services.async_call(DOMAIN, "set_state", {CONF_POWER: False}, blocking=True)
    await hass.async_block_till_done()
    expected = FireplaceState(False, flame=flame, fan=3, light=2)
    assert runtime.backend.sent_packets[-1].state == expected
    assert runtime_current_state(runtime) == expected
    assert float(hass.states.get(_number_entity_id(entry.title, "Flame")).state) == flame


async def test_unsupported_backend_cannot_start_active_listening_from_saved_option(hass, monkeypatch):
    from unittest.mock import AsyncMock

    from custom_components.proflame2.const import CONF_ACTIVE_LISTENING
    from custom_components.proflame2.services import async_start_active_listener, async_sync_runtime_rx_policy

    # Retain the in-memory backend to prove the guard without touching hardware.
    monkeypatch.setattr(FakeRFBackend, "supports_active_listening", False)
    entry = _add_entry(hass, options={CONF_ACTIVE_LISTENING: True})
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = async_get_runtime_entries(hass)[entry.entry_id]
    assert runtime.active_listening_enabled is False
    assert runtime.active_listener_task is None
    runtime.backend.set_active_listening_enabled = AsyncMock()
    runtime.active_listening_enabled = True
    await async_sync_runtime_rx_policy(runtime)
    runtime.backend.set_active_listening_enabled.assert_not_called()
    assert runtime.active_listening_enabled is False
    runtime.active_listening_enabled = True  # Also protect a direct start request.
    await async_start_active_listener(hass, runtime)
    assert runtime.active_listening_enabled is False
    assert runtime.active_listener_task is None
    assert runtime.backend.connected
    assert (await runtime.backend.capabilities()).can_receive
