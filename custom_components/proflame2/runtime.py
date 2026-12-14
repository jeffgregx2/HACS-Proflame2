"""Runtime state and backend helpers for the Proflame2 integration."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .connection_updates import ConnectionStatePublisher
from .const import (
    BACKEND_ESPHOME,
    BACKEND_FAKE,
    BACKEND_YARDSTICK,
    CONF_ACTIVE_LISTENING,
    CONF_ALLOW_FLAME_OFF_WHEN_ON,
    CONF_AUX,
    CONF_BACKEND_TYPE,
    CONF_C1,
    CONF_C2,
    CONF_CPI,
    CONF_D1,
    CONF_D2,
    CONF_DEBUG_LOGGING,
    CONF_ESPHOME_ENTRY_ID,
    CONF_EXTENDED_W4_BASE,
    CONF_EXTENDED_W6,
    CONF_EXTENDED_W7,
    CONF_EXTENDED_W8,
    CONF_FAN,
    CONF_FIREPLACE_SHORT_NAME,
    CONF_FRONT,
    CONF_INITIAL_FRAME,
    CONF_INITIAL_PACKET_SOURCE,
    CONF_LIGHT,
    CONF_PROFILES,
    CONF_PROTOCOL_VARIANT,
    CONF_REFRESH_PERIOD_MINUTES,
    CONF_REMOTE_ID,
    CONF_RF_BAND,
    DATA_ACTIVE_LISTENING,
    DATA_ESPHOME_TRANSPORT_FACTORY,
    DATA_RUNTIME_ENTRIES,
    DEFAULT_FIREPLACE_SHORT_NAME,
    DOMAIN,
    MANUFACTURER,
    OPERATIONAL_STATUS_READY,
    STATE_CONFIDENCE_OBSERVED,
    STATE_CONFIDENCE_REQUESTED,
    STATE_CONFIDENCE_RESTORED,
    STATE_CONFIDENCE_UNKNOWN,
)
from .control_intent import ControlIntents
from .identity import fireplace_device_identifiers
from .packet_debug import (
    async_disable_packet_debug_logging,
    async_enable_packet_debug_logging,
)
from .profile import normalize_profiles, sanitize_fireplace_short_name, validate_refresh_period
from .protocol.encoder import encode_packet
from .protocol.learning_id import encode_learning_id
from .protocol.manual_profile import canonical_manual_profile
from .protocol.models import (
    PROTOCOL_VARIANT_EXTENDED_10_WORD,
    ECCProfile,
    ExtendedFrameTemplate,
    FireplaceFeatures,
    FireplaceState,
    RemoteProfile,
)
from .protocol.packet import ProflameFrame, ProflamePacket
from .refresh import RefreshSchedule
from .rf.band import DEFAULT_RF_BAND, yardstick_band
from .rf.base import RFBackend, SendResult
from .rf.esphome.transport import ESPHomeTransport, HomeAssistantESPHomeTransport
from .rf.esphome_api import ESPHomeAPIBackend
from .rf.fake import FakeRFBackend
from .rf.registry import normalize_controller_id
from .rf.waveform import ProflameTransmissionPlan
from .rf.yardstick import (
    YARDSTICK_RX_LEARNING_PACKET_BYTES,
    YARDSTICK_RX_LEARNING_SWEEP_ENABLED,
    YardStickBackend,
)

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.runtime_state"

_LOGGER = logging.getLogger(__name__)

ESPHomeTransportFactory = Callable[[HomeAssistant, ConfigEntry], ESPHomeTransport | Awaitable[ESPHomeTransport]]


@dataclass
class Proflame2RuntimeEntry:
    """Live runtime state for one configured fireplace."""

    config_entry_id: str
    title: str
    backend_type: str
    remote_profile: RemoteProfile
    features: FireplaceFeatures
    backend: RFBackend | None
    device_id: str
    fireplace_id: str
    controller_id: str
    rf_band: str | None = None
    radio_configuration_in_progress: bool = False
    radio_configuration_error: str | None = None
    controller_device_id: str | None = None
    controller_device_identifier: tuple[str, str] | None = None
    display_short_name: str = DEFAULT_FIREPLACE_SHORT_NAME
    learning_in_progress: bool = False
    sending_in_progress: bool = False
    last_packet: ProflamePacket | None = None
    last_observed_packet: ProflamePacket | None = None
    last_send_result: SendResult | None = None
    last_error: str | None = None
    last_applied_profile_id: str | None = None
    last_applied_profile_name: str | None = None
    saved_profiles: dict[str, dict[str, Any]] | None = None
    desired_state: FireplaceState | None = None
    control_intents: ControlIntents = field(default_factory=ControlIntents)
    control_task: asyncio.Task[None] | None = None
    control_disconnect_unsub: Callable[[], None] | None = None
    connection_updates_unsub: Callable[[], None] | None = None
    operational_status: str = OPERATIONAL_STATUS_READY
    state_confidence: str = STATE_CONFIDENCE_UNKNOWN
    active_profile_state: FireplaceState | None = None
    active_listening_enabled: bool = False
    allow_flame_off_when_on: bool = False
    debug_logging_enabled: bool = False
    learning_id: str | None = None
    debounce_task: asyncio.Task[None] | None = None
    debounce_cancel_reason: str | None = None
    active_send_task: asyncio.Task[None] | None = None
    confirmation_task: asyncio.Task[None] | None = None
    active_listener_task: asyncio.Task[None] | None = None
    display_sync_task: asyncio.Task[None] | None = None
    refresh_schedule: RefreshSchedule = field(default_factory=RefreshSchedule)
    refresh_task: asyncio.Task[None] | None = None
    last_display_sync_signature: tuple[Any, ...] | None = None
    last_display_sync_monotonic: float | None = None
    shutting_down: bool = False
    shutdown_reason: str | None = None

    @property
    def native_thermostat_active(self) -> bool:
        """Use the latest native observation, including the state restored at startup."""
        packet = self.last_observed_packet or self.last_packet
        return packet is not None and packet.state.thermostat


def _runtime_store(hass: HomeAssistant) -> Store[dict[str, Any]]:
    """Return the persistent store used for restored runtime state."""

    return Store(hass, STORAGE_VERSION, STORAGE_KEY)


async def _async_load_persisted_runtime_state(hass: HomeAssistant) -> dict[str, Any]:
    """Load the persisted runtime-state map once per Home Assistant instance."""

    domain_data = hass.data.setdefault(DOMAIN, {})
    cache = domain_data.get("runtime_state_cache")
    if cache is not None:
        return cache
    loaded = await _runtime_store(hass).async_load()
    cache = loaded if isinstance(loaded, dict) else {}
    domain_data["runtime_state_cache"] = cache
    return cache


async def _async_save_persisted_runtime_state(hass: HomeAssistant) -> None:
    """Persist the current runtime-state cache to Home Assistant storage."""

    domain_data = hass.data.setdefault(DOMAIN, {})
    cache = domain_data.setdefault("runtime_state_cache", {})
    await _runtime_store(hass).async_save(cache)


def runtime_current_state(runtime_entry: Proflame2RuntimeEntry) -> FireplaceState | None:
    """Return the current integration-known fireplace state."""

    return None if runtime_entry.last_packet is None else runtime_entry.last_packet.state


async def async_persist_runtime_entry_state(hass: HomeAssistant, runtime_entry: Proflame2RuntimeEntry) -> None:
    """Persist the current fireplace state used for restart restoration."""

    cache = await _async_load_persisted_runtime_state(hass)
    current_state = runtime_current_state(runtime_entry)
    if current_state is None:
        cache.pop(runtime_entry.config_entry_id, None)
    else:
        frame = runtime_entry.last_packet.frame if runtime_entry.last_packet is not None else None
        cache[runtime_entry.config_entry_id] = {
            "state": asdict(current_state),
            "state_confidence": runtime_entry.state_confidence,
            "last_applied_profile_id": runtime_entry.last_applied_profile_id,
            "last_applied_profile_name": runtime_entry.last_applied_profile_name,
            "frame": asdict(frame) if frame is not None else None,
            "source": None if runtime_entry.last_packet is None else runtime_entry.last_packet.source,
        }
    await _async_save_persisted_runtime_state(hass)


async def async_set_runtime_current_state(
    hass: HomeAssistant,
    runtime_entry: Proflame2RuntimeEntry,
    state: FireplaceState,
    *,
    source: str,
    confidence: str,
    packet: ProflamePacket | None = None,
    notify: bool = True,
) -> None:
    """Update the current known fireplace state and persist it."""

    runtime_entry.last_packet = packet or encode_packet(
        state,
        runtime_entry.remote_profile,
        source=source,
        allow_flame_off_when_on=runtime_entry.allow_flame_off_when_on,
    )
    if runtime_entry.last_packet.source is None:
        runtime_entry.last_packet.source = source
    runtime_entry.state_confidence = confidence
    await async_persist_runtime_entry_state(hass, runtime_entry)
    if notify:
        async_notify_runtime_entry_updated(hass, runtime_entry.config_entry_id)


def clear_active_profile_if_state_differs(runtime_entry: Proflame2RuntimeEntry, state: FireplaceState) -> None:
    """Clear the active profile marker when the current state no longer matches it."""

    if runtime_entry.active_profile_state is None:
        return
    if runtime_entry.active_profile_state != state:
        runtime_entry.last_applied_profile_id = None
        runtime_entry.last_applied_profile_name = None
        runtime_entry.active_profile_state = None


async def async_restore_runtime_state(hass: HomeAssistant, runtime_entry: Proflame2RuntimeEntry) -> None:
    """Restore the last known state from persistent storage if one exists."""

    cache = await _async_load_persisted_runtime_state(hass)
    restored = cache.get(runtime_entry.config_entry_id)
    if not isinstance(restored, dict):
        return

    raw_state = restored.get("state")
    if not isinstance(raw_state, dict):
        return

    restored_state = FireplaceState(
        power=bool(raw_state.get("power", False)),
        flame=int(raw_state.get("flame", 0)),
        fan=int(raw_state.get("fan", 0)),
        light=int(raw_state.get("light", 0)),
        front=bool(raw_state.get("front", False)),
        aux=bool(raw_state.get("aux", False)),
        thermostat=bool(raw_state.get("thermostat", False)),
        cpi=bool(raw_state.get("cpi", False)),
    )
    raw_frame = restored.get("frame")
    if isinstance(raw_frame, dict):
        runtime_entry.last_packet = ProflamePacket.from_frame(
            ProflameFrame(
                serial_id=int(raw_frame["serial_id"]),
                cmd1=int(raw_frame["cmd1"]),
                err1=int(raw_frame["err1"]),
                cmd2=int(raw_frame["cmd2"]),
                err2=int(raw_frame["err2"]),
                extension_words=tuple(int(word) for word in raw_frame.get("extension_words", ())),
            ),
            source=str(restored.get("source", "restored_state")),
        )
    else:
        runtime_entry.last_packet = encode_packet(
            restored_state,
            runtime_entry.remote_profile,
            source="restored_state",
            # Reconstruct stored observations; this is not a transmit path.
            allow_flame_off_when_on=True,
        )
    runtime_entry.state_confidence = str(restored.get("state_confidence", STATE_CONFIDENCE_RESTORED))
    runtime_entry.last_applied_profile_id = restored.get("last_applied_profile_id")
    runtime_entry.last_applied_profile_name = restored.get("last_applied_profile_name")
    runtime_entry.operational_status = OPERATIONAL_STATUS_READY
    if runtime_entry.last_applied_profile_id and runtime_entry.last_applied_profile_name:
        runtime_entry.active_profile_state = restored_state


async def async_bootstrap_runtime_state_from_entry_data(
    hass: HomeAssistant, runtime_entry: Proflame2RuntimeEntry, entry: ConfigEntry
) -> None:
    """Seed current state from the learned packet stored in entry data, if present."""

    if runtime_entry.last_packet is not None:
        return

    raw_frame = entry.data.get(CONF_INITIAL_FRAME)
    if not isinstance(raw_frame, dict):
        return

    runtime_entry.last_packet = ProflamePacket.from_frame(
        ProflameFrame(
            serial_id=int(raw_frame["serial_id"]),
            cmd1=int(raw_frame["cmd1"]),
            err1=int(raw_frame["err1"]),
            cmd2=int(raw_frame["cmd2"]),
            err2=int(raw_frame["err2"]),
            extension_words=tuple(int(word) for word in raw_frame.get("extension_words", ())),
        ),
        source=str(entry.data.get(CONF_INITIAL_PACKET_SOURCE, "observed_packet")),
    )
    runtime_entry.state_confidence = STATE_CONFIDENCE_OBSERVED
    runtime_entry.operational_status = OPERATIONAL_STATUS_READY
    await async_persist_runtime_entry_state(hass, runtime_entry)
    _LOGGER.warning(
        "Proflame2 bootstrapped runtime state from learned packet config_entry_id=%s source=%s state=%s",
        runtime_entry.config_entry_id,
        runtime_entry.last_packet.source,
        runtime_entry.last_packet.state,
    )


def _initial_cpi(profile: RemoteProfile) -> bool:
    """Seed extended Pilot mode from its template only before state is known."""

    template = profile.extended_template
    return template is not None and bool(template.w4_base & 0x80)


async def async_initialize_safe_default_runtime_state(
    hass: HomeAssistant, runtime_entry: Proflame2RuntimeEntry
) -> None:
    """Seed a safe OFF/default state when no observed or restored state exists."""

    if runtime_entry.last_packet is not None:
        return

    safe_state = FireplaceState(
        power=False,
        flame=0,
        fan=0,
        light=0,
        front=False,
        aux=False,
        cpi=_initial_cpi(runtime_entry.remote_profile),
    )
    runtime_entry.last_packet = encode_packet(
        safe_state,
        runtime_entry.remote_profile,
        source="restored_state",
    )
    runtime_entry.state_confidence = STATE_CONFIDENCE_RESTORED
    runtime_entry.operational_status = OPERATIONAL_STATUS_READY
    runtime_entry.last_error = "State initialized from safe defaults; no observed fireplace state was available."
    await async_persist_runtime_entry_state(hass, runtime_entry)
    _LOGGER.warning(
        "Proflame2 initialized safe default runtime state config_entry_id=%s state=%s",
        runtime_entry.config_entry_id,
        runtime_entry.last_packet.state,
    )


def _linked_esphome_entry_id(entry: ConfigEntry) -> str | None:
    """Return the linked ESPHome config entry id, if configured."""

    linked_entry_id = entry.options.get(CONF_ESPHOME_ENTRY_ID) or entry.data.get(CONF_ESPHOME_ENTRY_ID)
    return linked_entry_id if isinstance(linked_entry_id, str) and linked_entry_id else None


def _controller_instance_id(entry: ConfigEntry, backend_type: str) -> str:
    """Return a stable controller identity scoped to one config entry/backend."""

    if backend_type == BACKEND_ESPHOME:
        linked_entry_id = _linked_esphome_entry_id(entry)
        if linked_entry_id is not None:
            return f"esphome:{linked_entry_id}"
    return f"{backend_type}:{entry.entry_id}"


def _pick_controller_identifier(
    device: dr.DeviceEntry,
) -> tuple[str, str] | None:
    """Return one stable identifier tuple when the controller happens to have one."""

    if not device.identifiers:
        return None

    esphome_identifiers = sorted(identifier for identifier in device.identifiers if identifier[0] == "esphome")
    if esphome_identifiers:
        return esphome_identifiers[0]
    return sorted(device.identifiers)[0]


def _resolve_linked_controller_device(
    hass: HomeAssistant, entry: ConfigEntry
) -> tuple[str, tuple[str, str] | None] | None:
    """Resolve the linked ESPHome controller device id and optional identifier."""

    linked_entry_id = _linked_esphome_entry_id(entry)
    if linked_entry_id is None:
        return None

    device_registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(device_registry, linked_entry_id)
    ranked_devices: list[tuple[tuple[int, int, int, str], dr.DeviceEntry]] = []
    for device in devices:
        ranked_devices.append(
            (
                (
                    0 if device.via_device_id is None else 1,
                    0 if device.connections else 1,
                    0 if device.identifiers else 1,
                    device.name or "",
                ),
                device,
            )
        )
    if ranked_devices:
        _, device = min(ranked_devices, key=lambda item: item[0])
        return device.id, _pick_controller_identifier(device)
    return None


def _create_fireplace_device(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    fireplace_id: str,
    backend_type: str,
) -> dr.DeviceEntry:
    """Create or update the fireplace device without assuming controller identifiers."""

    device_registry = dr.async_get(hass)
    return device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=fireplace_device_identifiers(fireplace_id),
        manufacturer=MANUFACTURER,
        name=entry.title,
        model=f"Backend: {backend_type}",
    )


def async_refresh_runtime_device_link(
    hass: HomeAssistant, runtime_entry: Proflame2RuntimeEntry, entry: ConfigEntry
) -> bool:
    """Refresh the fireplace -> controller registry link when the controller exists."""

    resolved = _resolve_linked_controller_device(hass, entry)
    if resolved is None:
        _LOGGER.debug(
            "Proflame2 controller link unresolved config_entry_id=%s linked_esphome_entry_id=%s",
            entry.entry_id,
            _linked_esphome_entry_id(entry),
        )
        return False

    controller_device_id, controller_identifier = resolved
    runtime_entry.controller_device_id = controller_device_id
    runtime_entry.controller_device_identifier = controller_identifier

    device_registry = dr.async_get(hass)
    device_registry.async_update_device(
        runtime_entry.device_id,
        via_device_id=controller_device_id,
    )
    _LOGGER.debug(
        "Proflame2 controller link refreshed config_entry_id=%s fireplace_device_id=%s controller_device_id=%s via_identifier=%s",
        entry.entry_id,
        runtime_entry.device_id,
        controller_device_id,
        controller_identifier,
    )
    return True


async def async_retry_runtime_device_link(
    hass: HomeAssistant,
    runtime_entry: Proflame2RuntimeEntry,
    entry: ConfigEntry,
    *,
    delays: tuple[float, ...],
) -> bool:
    """Retry linking the fireplace device through the ESPHome controller device."""

    if async_refresh_runtime_device_link(hass, runtime_entry, entry):
        return True

    for delay in delays:
        await asyncio.sleep(delay)
        if runtime_entry.shutting_down:
            return False
        if async_refresh_runtime_device_link(hass, runtime_entry, entry):
            return True

    return False


def async_get_runtime_entries(hass: HomeAssistant) -> dict[str, Proflame2RuntimeEntry]:
    """Return the integration runtime map."""

    return hass.data.setdefault(DOMAIN, {}).setdefault(DATA_RUNTIME_ENTRIES, {})


@callback
def async_runtime_signal(config_entry_id: str) -> str:
    """Return the dispatcher signal used for runtime updates."""

    return f"{DOMAIN}_runtime_updated_{config_entry_id}"


@callback
def async_notify_runtime_entry_updated(hass: HomeAssistant, config_entry_id: str) -> None:
    """Notify listeners that runtime data changed for one fireplace."""

    async_dispatcher_send(hass, async_runtime_signal(config_entry_id))


async def async_setup_runtime_entry(hass: HomeAssistant, entry: ConfigEntry) -> Proflame2RuntimeEntry:
    """Create and store runtime state for one config entry."""

    features = FireplaceFeatures(
        fan=bool(entry.options.get(CONF_FAN, True)),
        light=bool(entry.options.get(CONF_LIGHT, True)),
        front=bool(entry.options.get(CONF_FRONT, False)),
        aux=bool(entry.options.get(CONF_AUX, False)),
        cpi=bool(entry.options.get(CONF_CPI, False)),
    )
    protocol_variant = str(entry.data.get(CONF_PROTOCOL_VARIANT, "legacy_7_word"))
    extended_template = None
    if protocol_variant == PROTOCOL_VARIANT_EXTENDED_10_WORD:
        extended_template = ExtendedFrameTemplate(
            w4_base=int(entry.data[CONF_EXTENDED_W4_BASE]),
            w6=int(entry.data[CONF_EXTENDED_W6]),
            w7=int(entry.data[CONF_EXTENDED_W7]),
            w8=int(entry.data[CONF_EXTENDED_W8]),
        )
    remote_profile = canonical_manual_profile(
        RemoteProfile(
            serial_id=int(entry.data[CONF_REMOTE_ID]),
            ecc=ECCProfile(
                c1=int(entry.data.get(CONF_C1, 0)),
                d1=int(entry.data.get(CONF_D1, 0)),
                c2=int(entry.data.get(CONF_C2, 0)),
                d2=int(entry.data.get(CONF_D2, 0)),
            ),
            features=features,
            protocol_variant=protocol_variant,
            extended_template=extended_template,
        )
    )

    backend_type = normalize_controller_id(entry.data[CONF_BACKEND_TYPE])
    fireplace_id = entry.entry_id
    controller_id = _controller_instance_id(entry, backend_type)
    linked_controller = _resolve_linked_controller_device(hass, entry)
    controller_device_id = linked_controller[0] if linked_controller is not None else None
    controller_device_identifier = linked_controller[1] if linked_controller is not None else None
    device = _create_fireplace_device(
        hass,
        entry,
        fireplace_id=fireplace_id,
        backend_type=backend_type,
    )
    backend: RFBackend | None
    active_listening_enabled = bool(
        entry.options.get(
            CONF_ACTIVE_LISTENING,
            hass.data.setdefault(DOMAIN, {}).get(DATA_ACTIVE_LISTENING, False),
        )
    )
    debug_logging_enabled = bool(entry.options.get(CONF_DEBUG_LOGGING, False))

    if backend_type == BACKEND_FAKE:
        backend = FakeRFBackend()
        await backend.connect()
    elif backend_type == BACKEND_ESPHOME:
        backend = ESPHomeAPIBackend(
            transport=await async_create_esphome_transport(
                hass,
                entry,
                controller_id=controller_id,
                debug_logging_enabled=debug_logging_enabled,
            ),
            remote_profile=remote_profile,
            debug_logging_enabled=debug_logging_enabled,
        )
    elif backend_type == BACKEND_YARDSTICK:
        band = yardstick_band(entry.data.get(CONF_RF_BAND, DEFAULT_RF_BAND))
        backend = YardStickBackend(
            hass=hass,
            frequency_hz=band.rx_frequency_hz,
            tx_frequency_hz=band.tx_frequency_hz,
            packet_length_bytes=YARDSTICK_RX_LEARNING_PACKET_BYTES,
            sweep_enabled=YARDSTICK_RX_LEARNING_SWEEP_ENABLED,
        )
    else:
        raise ValueError(f"Unsupported backend type: {backend_type}")

    active_listening_enabled = active_listening_enabled and backend.supports_active_listening
    set_active_listening_enabled = getattr(backend, "set_active_listening_enabled", None)
    if callable(set_active_listening_enabled):
        maybe_awaitable = set_active_listening_enabled(
            active_listening_enabled,
            remote_profile,
        )
        if inspect.isawaitable(maybe_awaitable):
            await maybe_awaitable

    runtime_entry = Proflame2RuntimeEntry(
        config_entry_id=entry.entry_id,
        title=entry.title,
        backend_type=backend_type,
        remote_profile=remote_profile,
        features=features,
        backend=backend,
        device_id=device.id,
        fireplace_id=fireplace_id,
        controller_id=controller_id,
        rf_band=entry.data.get(CONF_RF_BAND, DEFAULT_RF_BAND) if backend_type == BACKEND_YARDSTICK else None,
        controller_device_id=controller_device_id,
        controller_device_identifier=controller_device_identifier,
        display_short_name=sanitize_fireplace_short_name(
            entry.options.get(CONF_FIREPLACE_SHORT_NAME, DEFAULT_FIREPLACE_SHORT_NAME)
        ),
        saved_profiles=normalize_profiles(
            entry.options.get(CONF_PROFILES, {}),
            features=features,
            allow_flame_off_when_on=bool(entry.options.get(CONF_ALLOW_FLAME_OFF_WHEN_ON, False)),
        ),
        refresh_schedule=RefreshSchedule(
            period_seconds=60 * validate_refresh_period(entry.options.get(CONF_REFRESH_PERIOD_MINUTES, 0))
        ),
        active_listening_enabled=active_listening_enabled,
        allow_flame_off_when_on=bool(entry.options.get(CONF_ALLOW_FLAME_OFF_WHEN_ON, False)),
        debug_logging_enabled=debug_logging_enabled,
    )
    try:
        runtime_entry.learning_id = encode_learning_id(remote_profile)
    except ValueError:
        # A diagnostic export failure must not disable an otherwise usable fireplace.
        _LOGGER.warning("Unable to generate Learning ID from the loaded remote profile.")
    if controller_device_id is not None:
        device_registry = dr.async_get(hass)
        device_registry.async_update_device(
            runtime_entry.device_id,
            via_device_id=controller_device_id,
        )
    if debug_logging_enabled:
        log_paths = await async_enable_packet_debug_logging(hass)
        _LOGGER.warning(
            "Proflame2 packet debug logging is ENABLED for config_entry_id=%s primary_log=%s decode_failures_log=%s",
            entry.entry_id,
            log_paths.primary_log_path,
            log_paths.decode_failure_log_path,
        )
    if backend_type == BACKEND_FAKE:
        runtime_entry.last_packet = encode_packet(
            FireplaceState(
                power=True,
                flame=1,
                fan=0,
                light=0,
                front=False,
                aux=False,
                cpi=_initial_cpi(remote_profile),
            ),
            remote_profile,
            source="fake_default",
        )
        runtime_entry.state_confidence = STATE_CONFIDENCE_REQUESTED
    await async_restore_runtime_state(hass, runtime_entry)
    if runtime_entry.last_packet is None:
        await async_bootstrap_runtime_state_from_entry_data(hass, runtime_entry, entry)
    if runtime_entry.last_packet is None:
        await async_initialize_safe_default_runtime_state(hass, runtime_entry)
    async_get_runtime_entries(hass)[entry.entry_id] = runtime_entry
    connection_updates = ConnectionStatePublisher(
        hass,
        backend,
        is_current=lambda: (
            not runtime_entry.shutting_down
            and async_get_runtime_entries(hass).get(entry.entry_id) is runtime_entry
            and runtime_entry.backend is backend
        ),
        publish=lambda: async_notify_runtime_entry_updated(hass, entry.entry_id),
    )
    runtime_entry.connection_updates_unsub = connection_updates.close
    entry.async_on_unload(connection_updates.close)
    from .services import async_observe_controller_connection

    try:
        async_observe_controller_connection(hass, runtime_entry)
    except BaseException:
        connection_updates.close()
        raise
    return runtime_entry


async def async_create_esphome_transport(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    controller_id: str,
    debug_logging_enabled: bool,
) -> ESPHomeTransport:
    """Create the gated ESPHome transport for tests/dev wiring."""

    factory = hass.data.setdefault(DOMAIN, {}).get(DATA_ESPHOME_TRANSPORT_FACTORY)
    if factory is not None:
        maybe_transport = factory(hass, entry)
        return await maybe_transport if inspect.isawaitable(maybe_transport) else maybe_transport

    linked_entry_id = _linked_esphome_entry_id(entry)
    if isinstance(linked_entry_id, str) and linked_entry_id:
        return HomeAssistantESPHomeTransport(
            hass,
            linked_entry_id=linked_entry_id,
            controller_id=controller_id,
            debug_logging_enabled=debug_logging_enabled,
        )

    raise RuntimeError(
        "ESPHome backend is not configured; no ESPHome transport factory is registered and no linked ESPHome entry id is present."
    )


async def async_unload_runtime_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload and discard runtime state for one config entry."""

    runtime_entry = async_get_runtime_entries(hass).pop(entry.entry_id, None)
    if runtime_entry:
        runtime_entry.shutting_down = True
        if runtime_entry.connection_updates_unsub is not None:
            runtime_entry.connection_updates_unsub()
            runtime_entry.connection_updates_unsub = None
        if runtime_entry.control_disconnect_unsub is not None:
            runtime_entry.control_disconnect_unsub()
            runtime_entry.control_disconnect_unsub = None
        runtime_entry.shutdown_reason = "config_entry_unload"
        runtime_entry.active_listening_enabled = False
        for task in (
            runtime_entry.control_task,
            runtime_entry.debounce_task,
            runtime_entry.active_send_task,
            runtime_entry.confirmation_task,
            runtime_entry.active_listener_task,
            runtime_entry.display_sync_task,
            runtime_entry.refresh_task,
        ):
            if task is not None:
                task.cancel()
        pending_tasks = [
            task
            for task in (
                runtime_entry.control_task,
                runtime_entry.debounce_task,
                runtime_entry.active_send_task,
                runtime_entry.confirmation_task,
                runtime_entry.active_listener_task,
                runtime_entry.display_sync_task,
                runtime_entry.refresh_task,
            )
            if task is not None
        ]
        if pending_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending_tasks, return_exceptions=True),
                    timeout=2.0,
                )
            except asyncio.TimeoutError:
                _LOGGER.warning(
                    "Proflame2 runtime task shutdown timed out config_entry_id=%s",
                    runtime_entry.config_entry_id,
                )
        if runtime_entry.backend is not None:
            await runtime_entry.backend.close(reason="config_entry_unload")
        if runtime_entry.debug_logging_enabled:
            await async_disable_packet_debug_logging(hass)


async def async_handle_homeassistant_stop(hass: HomeAssistant) -> None:
    """Shut down all runtime entries on Home Assistant stop."""

    runtime_entries = list(async_get_runtime_entries(hass).values())
    for runtime_entry in runtime_entries:
        runtime_entry.shutting_down = True
        if runtime_entry.connection_updates_unsub is not None:
            runtime_entry.connection_updates_unsub()
            runtime_entry.connection_updates_unsub = None
        if runtime_entry.control_disconnect_unsub is not None:
            runtime_entry.control_disconnect_unsub()
            runtime_entry.control_disconnect_unsub = None
        runtime_entry.shutdown_reason = "ha_shutdown"
        runtime_entry.active_listening_enabled = False
        for task in (
            runtime_entry.control_task,
            runtime_entry.debounce_task,
            runtime_entry.active_send_task,
            runtime_entry.confirmation_task,
            runtime_entry.active_listener_task,
            runtime_entry.display_sync_task,
            runtime_entry.refresh_task,
        ):
            if task is not None:
                task.cancel()
        pending_tasks = [
            task
            for task in (
                runtime_entry.control_task,
                runtime_entry.debounce_task,
                runtime_entry.active_send_task,
                runtime_entry.confirmation_task,
                runtime_entry.active_listener_task,
                runtime_entry.display_sync_task,
                runtime_entry.refresh_task,
            )
            if task is not None
        ]
        if pending_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending_tasks, return_exceptions=True),
                    timeout=2.0,
                )
            except asyncio.TimeoutError:
                _LOGGER.warning(
                    "Proflame2 HA-stop task shutdown timed out config_entry_id=%s",
                    runtime_entry.config_entry_id,
                )
        if runtime_entry.backend is not None:
            await runtime_entry.backend.close(reason="ha_shutdown")


@callback
def async_register_shutdown_listener(hass: HomeAssistant) -> None:
    """Register a one-time Home Assistant stop handler."""

    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("shutdown_listener_registered"):
        return

    async def _handle_stop(event) -> None:
        del event
        await async_handle_homeassistant_stop(hass)

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _handle_stop)
    domain_data["shutdown_listener_registered"] = True


def serialize_runtime_entry(runtime_entry: Proflame2RuntimeEntry) -> dict[str, Any]:
    """Convert runtime state into diagnostics-safe data."""

    last_packet = runtime_entry.last_packet

    return {
        "config_entry_id": runtime_entry.config_entry_id,
        "title": runtime_entry.title,
        "backend_type": runtime_entry.backend_type,
        "device_id": runtime_entry.device_id,
        "fireplace_id": runtime_entry.fireplace_id,
        "controller_id": runtime_entry.controller_id,
        "rf_band": runtime_entry.rf_band,
        "radio_configuration_in_progress": runtime_entry.radio_configuration_in_progress,
        "radio_configuration_error": runtime_entry.radio_configuration_error,
        "controller_device_id": runtime_entry.controller_device_id,
        "controller_device_identifier": runtime_entry.controller_device_identifier,
        "display_short_name": runtime_entry.display_short_name,
        "learning_in_progress": runtime_entry.learning_in_progress,
        "sending_in_progress": runtime_entry.sending_in_progress,
        "operational_status": runtime_entry.operational_status,
        "state_confidence": runtime_entry.state_confidence,
        "shutting_down": runtime_entry.shutting_down,
        "shutdown_reason": runtime_entry.shutdown_reason,
        "desired_state": (asdict(runtime_entry.desired_state) if runtime_entry.desired_state is not None else None),
        "control_intents": {
            "revision": runtime_entry.control_intents.revision,
            "epoch": runtime_entry.control_intents.epoch,
            "pending_state": (
                asdict(runtime_entry.control_intents.pending.state)
                if runtime_entry.control_intents.pending is not None
                else None
            ),
            "in_flight_state": (
                asdict(runtime_entry.control_intents.in_flight.state)
                if runtime_entry.control_intents.in_flight is not None
                else None
            ),
        },
        "remote_profile": {
            "serial_id": runtime_entry.remote_profile.serial_id,
            "ecc": asdict(runtime_entry.remote_profile.ecc),
            "features": asdict(runtime_entry.remote_profile.features),
            "protocol_variant": runtime_entry.remote_profile.protocol_variant,
            "extended_template": (
                asdict(runtime_entry.remote_profile.extended_template)
                if runtime_entry.remote_profile.extended_template is not None
                else None
            ),
        },
        "last_packet": serialize_packet(last_packet) if last_packet is not None else None,
        "last_requested_state": asdict(last_packet.state) if last_packet is not None else None,
        "last_encoded_frame": asdict(last_packet.frame) if last_packet is not None else None,
        "last_transmission_plan": (
            serialize_transmission_plan(last_packet.transmission_plan)
            if last_packet is not None and last_packet.transmission_plan is not None
            else None
        ),
        "last_send_result": (
            {
                "packet": serialize_packet(runtime_entry.last_send_result.packet),
                "requested_state": asdict(runtime_entry.last_send_result.requested_state),
                "encoded_frame": asdict(runtime_entry.last_send_result.encoded_frame),
                "backend_name": runtime_entry.last_send_result.backend_name,
                "echo_seen": runtime_entry.last_send_result.echo_seen,
                "echo_delay_ms": runtime_entry.last_send_result.echo_delay_ms,
                "warnings": runtime_entry.last_send_result.warnings,
                "errors": runtime_entry.last_send_result.errors,
            }
            if runtime_entry.last_send_result is not None
            else None
        ),
        "last_error": runtime_entry.last_error,
        "last_applied_profile_id": runtime_entry.last_applied_profile_id,
        "last_applied_profile_name": runtime_entry.last_applied_profile_name,
        "saved_profiles": runtime_entry.saved_profiles,
        "backend_diagnostics": (
            runtime_entry.backend.serialize_worker_diagnostics()
            if isinstance(runtime_entry.backend, YardStickBackend)
            else (
                runtime_entry.backend.serialize_diagnostics()
                if isinstance(runtime_entry.backend, ESPHomeAPIBackend)
                else None
            )
        ),
    }


def serialize_transmission_plan(
    transmission_plan: ProflameTransmissionPlan,
) -> dict[str, Any]:
    """Serialize waveform-plan metadata for diagnostics."""

    return {
        "frame": asdict(transmission_plan.frame),
        "symbol_string": transmission_plan.symbol_string,
        "air_payload": transmission_plan.air_payload.hex(),
        "repeat_count": transmission_plan.repeat_count,
        "backend_repeat_argument": transmission_plan.backend_repeat_argument,
        "sync_strategy": transmission_plan.sync_strategy,
        "repeat_spacing_ms": transmission_plan.repeat_spacing_ms,
        "timing_profile": transmission_plan.timing_profile,
        "source_urls": transmission_plan.source_urls,
        "notes": transmission_plan.notes,
    }


def serialize_packet(packet: ProflamePacket) -> dict[str, Any]:
    """Serialize the unified operational packet model for diagnostics."""

    raw = packet.raw
    if isinstance(raw, bytes):
        raw_value: str | None = raw.hex()
    else:
        raw_value = raw

    return {
        "remote_id": packet.remote_id,
        "state": asdict(packet.state),
        "frame": asdict(packet.frame),
        "raw": raw_value,
        "source": packet.source,
        "received_at": packet.received_at.isoformat() if packet.received_at else None,
        "rssi": packet.rssi,
        "transmission_plan": (
            serialize_transmission_plan(packet.transmission_plan) if packet.transmission_plan is not None else None
        ),
        "is_echo_candidate": packet.is_echo_candidate,
        "echo_delay_ms": packet.echo_delay_ms,
        "warnings": packet.warnings,
    }
