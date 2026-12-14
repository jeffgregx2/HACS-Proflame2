"""Tests for backend-independent Proflame2 remote learning."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.protocol

from custom_components.proflame2.const import (
    BACKEND_ESPHOME,
    BACKEND_YARDSTICK,
    DATA_ESPHOME_TRANSPORT_FACTORY,
    DATA_YARDSTICK_LEARNING_FREQUENCY_HZ,
    DATA_YARDSTICK_LEARNING_SWEEP_ENABLED,
    DOMAIN,
    PROTOCOL_VARIANT_EXTENDED_10_WORD,
)
from custom_components.proflame2.learning import (
    ERROR_AMBIGUOUS_PROFILE,
    ERROR_BACKEND_UNAVAILABLE,
    ERROR_CONTRADICTORY_PROFILE,
    ERROR_INCONSISTENT_REMOTE_ID,
    ERROR_TIMEOUT,
    LearnResult,
    LearnSession,
    _learning_frame_key,
    async_capture_next_learning_packet,
    async_close_learning_session,
    async_create_learning_backend,
    async_enable_extended_frame_diagnostics,
    async_learn_remote_profile,
    async_run_learning_with_backend,
    async_start_learning_session,
    derive_learn_result_from_session,
)
from custom_components.proflame2.packet_debug import PacketDebugLogPaths
from custom_components.proflame2.protocol.packet import ProflameFrame, ProflamePacket
from custom_components.proflame2.rf.base import BackendCapabilities, ReceiveStatus, RFBackend
from custom_components.proflame2.rf.esphome.contract import ESPHomeRXEvent
from custom_components.proflame2.rf.esphome.transport import MockESPHomeTransport
from custom_components.proflame2.rf.esphome_api import ESPHomeAPIBackend
from custom_components.proflame2.rf.fake import FakeRFBackend
from custom_components.proflame2.rf.waveform import build_transmission_plan
from custom_components.proflame2.rf.yardstick import (
    PROFLAME2_FREQUENCY_HZ,
    YARDSTICK_RX_LEARNING_FREQUENCY_HZ,
    YARDSTICK_RX_LEARNING_PACKET_BYTES,
    YARDSTICK_RX_LEARNING_SWEEP_ENABLED,
    YardStickBackend,
)


def _packet(
    *,
    remote_id: int,
    cmd1: int,
    err1: int,
    cmd2: int,
    err2: int,
) -> ProflamePacket:
    return ProflamePacket.from_frame(
        ProflameFrame(
            serial_id=remote_id,
            cmd1=cmd1,
            err1=err1,
            cmd2=cmd2,
            err2=err2,
        ),
        source="test",
    )


def _extended_packet(*, cmd1: int, cmd2: int, w6: int = 0x15, w7: int = 0xE1, w8: int = 0x00) -> ProflamePacket:
    from custom_components.proflame2.protocol.ecc import build_extended_integrity_words

    w9, w10 = build_extended_integrity_words(0x08E905, cmd1, cmd2, w6, w7, w8)
    return ProflamePacket.from_frame(
        ProflameFrame(
            serial_id=0x08E905,
            cmd1=cmd1,
            err1=w6,
            cmd2=cmd2,
            err2=w7,
            extension_words=(w8, w9, w10),
        ),
        source="test_extended",
    )


def test_learning_succeeds_from_valid_packets() -> None:
    """Repeated valid packets should converge on one stable remote profile."""

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()
        backend.queue_packets(
            _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x16, err2=0xEF),
            _packet(remote_id=0x3B3F02, cmd1=0x31, err1=0x25, cmd2=0x26, err2=0xBC),
            _packet(remote_id=0x3B3F02, cmd1=0x51, err1=0x83, cmd2=0x36, err2=0x8D),
        )

        result = await async_learn_remote_profile(backend, timeout=0.2, receive_timeout=0.01)

        assert result.success is True
        assert result.remote_id == 0x3B3F02
        assert (result.c1, result.d1, result.c2, result.d2) == (5, 7, 1, 8)
        assert result.packets_seen == 3
        assert result.valid_packets == 3

    asyncio.run(_run())


def test_guided_learning_derives_extended_manual_profile() -> None:
    """Ten-word captures learn a manual template instead of legacy C/D values."""

    session = LearnSession(backend=FakeRFBackend(), step_timeout=1.0, receive_timeout=0.1)
    session.remote_id = 0x08E905
    session.packets = [
        _extended_packet(cmd1=0x81, cmd2=0x06),
        _extended_packet(cmd1=0x80, cmd2=0x06),
        _extended_packet(cmd1=0x81, cmd2=0x06),
        _extended_packet(cmd1=0x81, cmd2=0x05),
    ]
    session.valid_packets = len(session.packets)
    session.packets_seen = len(session.packets)

    result = derive_learn_result_from_session(session)

    assert result is not None
    assert result.success is True
    assert result.protocol_variant == PROTOCOL_VARIANT_EXTENDED_10_WORD
    assert result.data == {
        "remote_id": 0x08E905,
        "protocol_variant": PROTOCOL_VARIANT_EXTENDED_10_WORD,
        "extended_w4_base": 0x80,
        "extended_w6": 20,
        "extended_w7": 0xC8,
        "extended_w8": 0x00,
    }


def test_extended_learning_waits_for_distinct_flame_change_after_restore() -> None:
    """Power On/Off plus a restore duplicate must not prematurely create a profile."""

    session = LearnSession(backend=FakeRFBackend(), step_timeout=1.0, receive_timeout=0.1)
    session.remote_id = 0x08E905
    session.packets = [
        _extended_packet(cmd1=0x81, cmd2=0x06),
        _extended_packet(cmd1=0x80, cmd2=0x06),
    ]
    session.valid_packets = 3  # The restore Power On packet is intentionally a duplicate.
    session.packets_seen = 3

    assert derive_learn_result_from_session(session) is None

    session.packets.append(_extended_packet(cmd1=0x81, cmd2=0x05))
    assert derive_learn_result_from_session(session).success is True


def test_extended_learning_duplicate_identity_includes_extension_words() -> None:
    """Different ten-word frames must not be suppressed as the same capture."""

    first = _extended_packet(cmd1=0x81, cmd2=0x06, w8=0x00)
    changed_extension = _extended_packet(cmd1=0x81, cmd2=0x06, w8=0x01)

    assert _learning_frame_key(first) != _learning_frame_key(changed_extension)


def test_extended_learning_rejects_inconsistent_fixed_template_fields() -> None:
    """Learning must not select one arbitrary template from conflicting captures."""

    session = LearnSession(backend=FakeRFBackend(), step_timeout=1.0, receive_timeout=0.1)
    session.remote_id = 0x08E905
    session.packets = [
        _extended_packet(cmd1=0x81, cmd2=0x06, w6=0x15),
        _extended_packet(cmd1=0x80, cmd2=0x06, w6=0x15),
        _extended_packet(cmd1=0x89, cmd2=0x05, w6=0x16),
    ]
    session.valid_packets = len(session.packets)
    session.packets_seen = len(session.packets)

    result = derive_learn_result_from_session(session)

    assert result is not None
    assert result.success is False
    assert result.error_code == ERROR_CONTRADICTORY_PROFILE
    assert "fixed template fields" in (result.error or "")


def test_learning_times_out_cleanly() -> None:
    """No packets should produce a clean timeout result."""

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()

        result = await async_learn_remote_profile(backend, timeout=0.05, receive_timeout=0.01)

        assert result.success is False
        assert result.error_code == ERROR_TIMEOUT
        assert result.remote_id is None
        assert result.packets_seen == 0
        assert result.valid_packets == 0

    asyncio.run(_run())


def test_guided_learning_timeout_logs_receive_status_summary(caplog) -> None:
    """Prompt timeout should emit one compact diagnostic summary without packet debug."""

    class _NoCandidateBackend(RFBackend):
        name = "yardstick"

        def __init__(self) -> None:
            self.last_receive_status = None

        async def connect(self) -> None:
            return None

        async def close(self, *, reason: str | None = None) -> None:
            return None

        async def send(self, packet):
            raise NotImplementedError

        async def receive(self, timeout: float | None = None):
            if timeout:
                await asyncio.sleep(timeout)
            self.last_receive_status = ReceiveStatus(
                outcome="payload_no_candidates",
                reason="decoder_rejected",
                active_frequency_hz=315000000,
                payload_length_bytes=255,
                candidate_count=0,
            )
            return None

        async def learn(self, timeout: float | None = None):
            raise NotImplementedError

        async def capabilities(self) -> BackendCapabilities:
            return BackendCapabilities(can_receive=True)

    async def _run() -> None:
        session = LearnSession(
            backend=_NoCandidateBackend(),
            step_timeout=0.02,
            receive_timeout=0.01,
            debug_logging_enabled=False,
            prompt_index=0,
            prompt_label="power_on",
        )

        with caplog.at_level(logging.WARNING):
            result = await async_capture_next_learning_packet(session)

        assert result.success is False
        assert result.error_code == ERROR_TIMEOUT
        assert "guided learning prompt timed out" in caplog.text
        assert "last_receive_outcome=payload_no_candidates" in caplog.text
        assert "last_receive_reason=decoder_rejected" in caplog.text
        assert "active_freq_hz=315000000" in caplog.text
        assert "payload_length_bytes=255" in caplog.text
        assert "candidate_count=0" in caplog.text
        assert session.receive_outcome_counts["payload_no_candidates"] >= 1
        assert session.receive_reason_counts["decoder_rejected"] >= 1

    asyncio.run(_run())


def test_learning_rejects_inconsistent_remote_ids() -> None:
    """Mixed remote IDs must fail instead of being guessed."""

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()
        backend.queue_packets(
            _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x16, err2=0xEF),
            _packet(remote_id=0x3B3F02, cmd1=0x51, err1=0x83, cmd2=0x36, err2=0x8D),
            _packet(remote_id=0x3B3F03, cmd1=0x31, err1=0x25, cmd2=0x26, err2=0xBC),
        )

        result = await async_learn_remote_profile(backend, timeout=0.2, receive_timeout=0.01)

        assert result.success is False
        assert result.error_code == ERROR_INCONSISTENT_REMOTE_ID
        assert result.remote_id == 0x3B3F02
        assert result.packets_seen == 3

    asyncio.run(_run())


def test_learning_rejects_contradictory_samples() -> None:
    """Contradictory command/Err observations must fail clearly."""

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()
        backend.queue_packets(
            _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x16, err2=0xEF),
            _packet(remote_id=0x3B3F02, cmd1=0x31, err1=0x25, cmd2=0x26, err2=0xBC),
            _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x77, cmd2=0x16, err2=0xEF),
        )

        result = await async_learn_remote_profile(backend, timeout=0.2, receive_timeout=0.01)

        assert result.success is False
        assert result.error_code == ERROR_CONTRADICTORY_PROFILE
        assert result.remote_id == 0x3B3F02
        assert result.packets_seen == 3

    asyncio.run(_run())


def test_learning_reports_ambiguity_without_guessing() -> None:
    """Ambiguous derivation should time out with a specific ambiguity error."""

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()
        backend.queue_packets(
            _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x16, err2=0xEF),
            _packet(remote_id=0x3B3F02, cmd1=0x31, err1=0x25, cmd2=0x26, err2=0xBC),
            _packet(remote_id=0x3B3F02, cmd1=0x51, err1=0x83, cmd2=0x36, err2=0x8D),
            None,
            None,
        )

        with patch(
            "custom_components.proflame2.learning.derive_ecc_profile",
            side_effect=ValueError("Ambiguous stable C/D derivation: 2 candidates remain."),
        ):
            result = await async_learn_remote_profile(
                backend,
                timeout=0.05,
                receive_timeout=0.01,
            )

        assert result.success is False
        assert result.error_code == ERROR_AMBIGUOUS_PROFILE
        assert result.remote_id == 0x3B3F02
        assert result.packets_seen == 3

    asyncio.run(_run())


def test_yardstick_learning_backend_uses_proven_rx_defaults(monkeypatch) -> None:
    """Guided learning should use the hardware-proven Yard Stick RX profile."""

    class _FakeHass:
        def __init__(self) -> None:
            self.data = {DOMAIN: {}}

        async def async_add_executor_job(self, func, *args):
            return func(*args)

    async def _run() -> None:
        async def fake_connect(self) -> None:
            return None

        monkeypatch.setattr(YardStickBackend, "connect", fake_connect)

        backend = await async_create_learning_backend(_FakeHass(), BACKEND_YARDSTICK)

        assert isinstance(backend, YardStickBackend)
        assert backend._frequency_hz == YARDSTICK_RX_LEARNING_FREQUENCY_HZ
        assert backend._packet_length_bytes == YARDSTICK_RX_LEARNING_PACKET_BYTES
        assert backend._sweep_enabled is YARDSTICK_RX_LEARNING_SWEEP_ENABLED

    asyncio.run(_run())


def test_yardstick_learning_backend_uses_yaml_rx_tuning_overrides(monkeypatch) -> None:
    """Support-only YAML tuning should flow into the YardStick learning backend."""

    class _FakeHass:
        def __init__(self) -> None:
            self.data = {
                DOMAIN: {
                    DATA_YARDSTICK_LEARNING_FREQUENCY_HZ: 314_973_000,
                    DATA_YARDSTICK_LEARNING_SWEEP_ENABLED: True,
                }
            }

        async def async_add_executor_job(self, func, *args):
            return func(*args)

    async def _run() -> None:
        async def fake_connect(self) -> None:
            return None

        monkeypatch.setattr(YardStickBackend, "connect", fake_connect)

        backend = await async_create_learning_backend(_FakeHass(), BACKEND_YARDSTICK)

        assert isinstance(backend, YardStickBackend)
        assert backend._frequency_hz == 314_973_000
        assert backend._packet_length_bytes == YARDSTICK_RX_LEARNING_PACKET_BYTES
        assert backend._sweep_enabled is True

    asyncio.run(_run())


def test_esphome_learning_backend_uses_fifo_transport_factory() -> None:
    """Guided LilyGO learning should construct the FIFO-scanning ESPHome backend."""

    class _FakeHass:
        def __init__(self) -> None:
            self.data = {DOMAIN: {DATA_ESPHOME_TRANSPORT_FACTORY: lambda hass, entry: MockESPHomeTransport()}}

    async def _run() -> None:
        backend = await async_create_learning_backend(
            _FakeHass(),
            BACKEND_ESPHOME,
            esphome_entry_id="esphome-entry-1",
        )

        assert isinstance(backend, ESPHomeAPIBackend)
        assert isinstance(backend.transport, MockESPHomeTransport)
        assert backend.connected is True
        assert backend.transport.active_listening_enabled is False

    asyncio.run(_run())


def test_esphome_learning_session_updates_firmware_learning_mode() -> None:
    """Guided LilyGO learning should explicitly coordinate firmware learning UI/status."""

    transport = MockESPHomeTransport()

    class _FakeHass:
        def __init__(self) -> None:
            self.data = {DOMAIN: {DATA_ESPHOME_TRANSPORT_FACTORY: lambda hass, entry: transport}}

    async def _run() -> None:
        frame = ProflameFrame(
            serial_id=0x3B3F02,
            cmd1=0x01,
            err1=0x76,
            cmd2=0x16,
            err2=0xEF,
        )
        packet = ProflamePacket.from_frame(frame, source="test")
        payload = build_transmission_plan(packet.frame).air_payload
        session = await async_start_learning_session(
            _FakeHass(),
            BACKEND_ESPHOME,
            esphome_entry_id="esphome-entry-1",
        )
        session.prompt_index = 0
        session.prompt_label = "power_on"
        session.prompt_instruction = "Press Power ON"
        transport.push_rx_event(
            ESPHomeRXEvent(
                event_id="learn-1",
                raw_payload=payload,
                capture_metadata={
                    "event_kind": "fifo_capture",
                    "artifact_class": "raw_fifo_window",
                    "source": "lilygo_cc1101_fifo",
                },
            )
        )

        await async_capture_next_learning_packet(session)
        await async_close_learning_session(session)

        assert transport.learning_mode_updates[0]["active"] is True
        assert transport.learning_mode_updates[1] == {
            "active": True,
            "step_title": "Learn 1",
            "instruction": "Press Power ON",
            "status": "Listening",
        }
        assert transport.learning_mode_updates[-1] == {
            "active": False,
            "step_title": "Learn",
            "instruction": "Not active",
            "status": "Idle",
        }

    asyncio.run(_run())


def test_smartfire_tx_reference_frequency_remains_unchanged() -> None:
    """RX learning defaults should not change the SmartFire TX reference."""

    assert PROFLAME2_FREQUENCY_HZ == 314_973_000


def test_learning_accepts_power_on_and_power_off_remote_packets() -> None:
    """Guided learning should accept stock remote off packets as observed state."""

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()
        backend.queue_packets(
            _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x06, err2=0xDE),
            _packet(remote_id=0x3B3F02, cmd1=0x00, err1=0x57, cmd2=0x06, err2=0xDE),
            _packet(remote_id=0x3B3F02, cmd1=0x31, err1=0x25, cmd2=0x16, err2=0xEF),
        )

        result = await async_learn_remote_profile(backend, timeout=0.2, receive_timeout=0.01)

        assert result.success is True
        assert result.remote_id == 0x3B3F02
        assert (result.c1, result.d1, result.c2, result.d2) == (5, 7, 1, 8)

    asyncio.run(_run())


def test_guided_learning_restore_power_on_duplicate_advances() -> None:
    """Restore-power prompt should advance on the expected duplicate Power On packet."""

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()
        power_on = _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x06, err2=0xDE)
        power_off = _packet(remote_id=0x3B3F02, cmd1=0x00, err1=0x57, cmd2=0x06, err2=0xDE)
        backend.queue_packets(power_on, power_off, power_on)

        session = LearnSession(
            backend=backend,
            step_timeout=0.1,
            receive_timeout=0.01,
        )

        session.prompt_index = 0
        session.prompt_label = "power_on"
        first = await async_capture_next_learning_packet(session)
        assert isinstance(first, ProflamePacket)
        assert len(session.packets) == 1

        session.prompt_index = 1
        session.prompt_label = "power_off"
        second = await async_capture_next_learning_packet(session)
        assert isinstance(second, ProflamePacket)
        assert len(session.packets) == 2

        session.prompt_index = 2
        session.prompt_label = "restore_power_on"
        restored = await async_capture_next_learning_packet(session)
        assert isinstance(restored, ProflamePacket)
        assert restored.frame == power_on.frame
        assert len(session.packets) == 2

    asyncio.run(_run())


def test_guided_learning_succeeds_after_restore_duplicate_and_cmd2_change() -> None:
    """Power On + Power Off + restore duplicate + Flame Down should derive C/D."""

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()
        backend.queue_packets(
            _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x06, err2=0xDE),
            _packet(remote_id=0x3B3F02, cmd1=0x00, err1=0x57, cmd2=0x06, err2=0xDE),
            _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x06, err2=0xDE),
            _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x05, err2=0xBD),
        )

        session = LearnSession(
            backend=backend,
            step_timeout=0.1,
            receive_timeout=0.01,
        )

        for prompt_index, prompt_label in enumerate(("power_on", "power_off", "restore_power_on", "flame_down")):
            session.prompt_index = prompt_index
            session.prompt_label = prompt_label
            packet = await async_capture_next_learning_packet(session)
            assert isinstance(packet, ProflamePacket)

        result = derive_learn_result_from_session(session)
        assert result is not None
        assert result.success is True
        assert result.remote_id == 0x3B3F02
        assert (result.c1, result.d1, result.c2, result.d2) == (5, 7, 1, 8)

    asyncio.run(_run())


def test_guided_learning_plain_duplicate_still_ignored_outside_restore() -> None:
    """Non-restore duplicate packets should still be ignored as before."""

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()
        power_on = _packet(remote_id=0x3B3F02, cmd1=0x01, err1=0x76, cmd2=0x06, err2=0xDE)
        backend.queue_packets(power_on, power_on, None)

        session = LearnSession(
            backend=backend,
            step_timeout=0.03,
            receive_timeout=0.01,
        )

        session.prompt_index = 0
        session.prompt_label = "power_on"
        first = await async_capture_next_learning_packet(session)
        assert isinstance(first, ProflamePacket)
        assert len(session.packets) == 1

        session.prompt_index = 1
        session.prompt_label = "power_off"
        second = await async_capture_next_learning_packet(session)
        assert isinstance(second, LearnResult)
        assert second.success is False
        assert second.error_code == ERROR_TIMEOUT
        assert len(session.packets) == 1

    asyncio.run(_run())


def test_extended_frame_diagnostics_promote_buffered_records_once(monkeypatch) -> None:
    """Fallback logging must retain prior extended frames without duplicate entries."""

    class _FakePacketLogger:
        def __init__(self) -> None:
            self.info_messages: list[str] = []

        def info(self, message: str, *args) -> None:
            self.info_messages.append(message % args if args else message)

    async def _run() -> None:
        backend = FakeRFBackend()
        await backend.connect()
        backend.queue_packets(
            _packet(remote_id=0x08E905, cmd1=0x81, err1=0x15, cmd2=0x06, err2=0xE6),
            _packet(remote_id=0x08E905, cmd1=0x80, err1=0x15, cmd2=0x06, err2=0xE6),
        )
        session = LearnSession(
            backend=backend,
            step_timeout=0.1,
            receive_timeout=0.01,
            hass=object(),
            prompt_index=0,
            prompt_label="power_on",
        )
        fake_packet_logger = _FakePacketLogger()

        async def fake_enable_packet_debug_logging(_hass):
            return PacketDebugLogPaths(
                primary_log_path=Path("/tmp/proflame2_debug.log"),
                decode_failure_log_path=Path("/tmp/proflame2_decode_failures.log"),
            )

        monkeypatch.setattr(
            "custom_components.proflame2.learning.async_enable_packet_debug_logging",
            fake_enable_packet_debug_logging,
        )
        monkeypatch.setattr(
            "custom_components.proflame2.learning.get_packet_debug_logger",
            lambda: fake_packet_logger,
        )

        backend.last_fifo_semantic_artifact = {
            "event_id": "extended-1",
            "capture_metadata": "invalid-metadata",
            "raw_payload_hex": "e55959",
            "validation_notes": ("frame_format=extended_10_word_truncated_end_guard",),
        }
        first = await async_capture_next_learning_packet(session)
        assert isinstance(first, ProflamePacket)
        assert session.extended_frame_records[0]["pcm_bit_length"] is None
        assert fake_packet_logger.info_messages == []

        assert await async_enable_extended_frame_diagnostics(session) == "/tmp/proflame2_debug.log"
        assert len(fake_packet_logger.info_messages) == 1

        session.prompt_index = 1
        session.prompt_label = "power_off"
        backend.last_fifo_semantic_artifact = {
            "event_id": "extended-2",
            "capture_metadata": {"pcm_bit_length": "259"},
            "raw_payload_hex": "a59a56",
            "validation_notes": ("frame_format=extended_10_word_truncated_end_guard",),
        }
        second = await async_capture_next_learning_packet(session)
        assert isinstance(second, ProflamePacket)

        assert await async_enable_extended_frame_diagnostics(session) == "/tmp/proflame2_debug.log"
        captures = [message for message in fake_packet_logger.info_messages if "extended_frame_capture" in message]
        assert len(captures) == 2
        assert "event_id': 'extended-1'" in captures[0]
        assert "event_id': 'extended-2'" in captures[1]
        assert session.extended_frame_records_logged == 2

    asyncio.run(_run())


def test_guided_learning_logs_exception_details_in_heartbeat(caplog, monkeypatch) -> None:
    """Guided learning exceptions should include class/message in logs and heartbeat."""

    class _ExplodingBackend(RFBackend):
        def __init__(self) -> None:
            self.last_receive_status = ReceiveStatus(
                outcome="exception",
                exception_type="RuntimeError",
                exception_message="boom",
            )

        async def connect(self) -> None:
            return None

        async def close(self) -> None:
            return None

        async def send(self, packet):
            raise NotImplementedError

        async def receive(self, timeout: float | None = None):
            raise RuntimeError("boom")

        async def learn(self, timeout: float | None = None):
            raise NotImplementedError

        async def capabilities(self) -> BackendCapabilities:
            return BackendCapabilities()

    class _FakePacketLogger:
        def __init__(self) -> None:
            self.info_messages: list[str] = []
            self.exception_messages: list[str] = []

        def info(self, message: str, *args) -> None:
            self.info_messages.append(message % args if args else message)

        def exception(self, message: str, *args) -> None:
            self.exception_messages.append(message % args if args else message)

    async def _run() -> None:
        fake_packet_logger = _FakePacketLogger()
        monkeypatch.setattr(
            "custom_components.proflame2.learning.get_packet_debug_logger",
            lambda: fake_packet_logger,
        )
        session = LearnSession(
            backend=_ExplodingBackend(),
            step_timeout=0.05,
            receive_timeout=0.01,
            debug_logging_enabled=True,
            prompt_index=1,
            prompt_label="power_off",
        )

        with caplog.at_level(logging.ERROR):
            with pytest.raises(RuntimeError, match="boom"):
                await async_capture_next_learning_packet(session)

        assert "guided learning receive failed" in caplog.text
        assert "Traceback" in caplog.text
        assert any(
            "exception_type=RuntimeError error=boom" in message for message in fake_packet_logger.exception_messages
        )
        assert any(
            "outcome=exception" in message and "reason=RuntimeError" in message and "error=boom" in message
            for message in fake_packet_logger.info_messages
        )
        assert not any("reason=None" in message for message in fake_packet_logger.info_messages)

    asyncio.run(_run())


def test_learning_backend_failure_result_includes_exception_class() -> None:
    """Backend setup/receive failures should return meaningful class+message text."""

    class _FakeHass:
        def __init__(self) -> None:
            self.data = {DOMAIN: {}}

        async def async_add_executor_job(self, func, *args):
            return func(*args)

    async def _run() -> None:
        with patch(
            "custom_components.proflame2.learning.async_create_learning_backend",
            side_effect=RuntimeError("backend exploded"),
        ):
            result = await async_run_learning_with_backend(_FakeHass(), BACKEND_YARDSTICK)

        assert result.success is False
        assert result.error_code == ERROR_BACKEND_UNAVAILABLE
        assert result.error == "RuntimeError: backend exploded"

    asyncio.run(_run())


@pytest.mark.parametrize("extended", [False, True])
async def test_power_prerequisite_ignores_off_repeats_until_prompt_timeout(extended):
    backend = FakeRFBackend()
    await backend.connect()
    packet = (
        _extended_packet(cmd1=0x80, cmd2=6)
        if extended
        else _packet(remote_id=0x3B3F02, cmd1=0, err1=0x57, cmd2=6, err2=0xDE)
    )
    backend.queue_packets(*([packet] * 20))
    session = LearnSession(backend=backend, step_timeout=0.02, receive_timeout=0.001, prompt_label="ensure_power_on")
    result = await async_capture_next_learning_packet(session)
    assert result.error_code == ERROR_TIMEOUT
    assert not session.packets
    assert session.last_observed_packet == packet
    await backend.close()


async def test_extended_thermostat_is_not_a_completed_action():
    backend = FakeRFBackend()
    await backend.connect()
    backend.queue_packets(_extended_packet(cmd1=0x86, cmd2=0x00))
    session = LearnSession(backend=backend, step_timeout=0.1, receive_timeout=0.01)
    result = await async_capture_next_learning_packet(session)
    assert not isinstance(result, ProflamePacket)
    assert not session.packets


@pytest.mark.parametrize("extended", [False, True], ids=["legacy", "extended"])
@pytest.mark.parametrize("manual_mode", [0x80, 0x81])
async def test_learning_resumes_without_counting_mode_exit(manual_mode, extended):
    from custom_components.proflame2.learning import LearningModeTransition
    from custom_components.proflame2.protocol.ecc import build_err_byte

    def packet(cmd1, cmd2, **telemetry):
        if extended:
            return _extended_packet(cmd1=cmd1, cmd2=cmd2, **telemetry)
        return _packet(
            remote_id=0x123456,
            cmd1=cmd1,
            cmd2=cmd2,
            err1=build_err_byte(cmd1, 5, 7),
            err2=build_err_byte(cmd2, 1, 8),
        )

    backend = FakeRFBackend()
    await backend.connect()
    session = LearnSession(backend=backend, step_timeout=0.05, receive_timeout=0.001)
    initial = packet(0x85 if extended else 0x81, 6, w6=79, w7=255, w8=2)
    backend.queue_packets(initial)
    assert await async_capture_next_learning_packet(session) == initial
    backend.queue_packets(packet(0x86, 0))
    assert await async_capture_next_learning_packet(session) is LearningModeTransition.MANUAL_REQUIRED
    restored = packet(manual_mode, 6)
    backend.queue_packets(packet(0x87, 0), packet(0x86, 0), restored)
    assert await async_capture_next_learning_packet(session) is LearningModeTransition.MANUAL_RESTORED
    assert session.packets == [initial]
    # Both an exact delayed repeat and a units/temperature-only change must be
    # ignored, including for restore prompts. Only the last command changes controls.
    session.prompt_label = "restore_power_on"
    backend.queue_packets(restored)
    if extended:
        backend.queue_packets(packet(manual_mode | 4, 6, w6=78, w7=0, w8=3))
    next_action = packet(0x81, 5)
    backend.queue_packets(next_action)
    assert await async_capture_next_learning_packet(session) == next_action
    assert len(session.packets) == 2
    assert not session.waiting_for_manual
    await backend.close()


async def test_extended_mode_wait_timeout_is_specific_and_bounded():
    from custom_components.proflame2.learning import LearningModeTransition

    backend = FakeRFBackend()
    await backend.connect()
    session = LearnSession(backend=backend, step_timeout=0.02, receive_timeout=0.001)
    backend.queue_packets(_extended_packet(cmd1=0x86, cmd2=0))
    assert await async_capture_next_learning_packet(session) is LearningModeTransition.MANUAL_REQUIRED
    backend.queue_packets(*[_extended_packet(cmd1=0x87, cmd2=0)] * 20)
    result = await async_capture_next_learning_packet(session)
    assert result.error_code == ERROR_TIMEOUT
    assert "thermostat and SMART" in result.error
    assert not session.packets
    await backend.close()


async def test_invalid_original_frame_cannot_release_manual_mode_wait():
    from dataclasses import replace

    from custom_components.proflame2.learning import LearningModeTransition

    backend = FakeRFBackend()
    await backend.connect()
    session = LearnSession(backend=backend, step_timeout=0.05, receive_timeout=0.001)
    backend.queue_packets(_extended_packet(cmd1=0x86, cmd2=0))
    assert await async_capture_next_learning_packet(session) is LearningModeTransition.MANUAL_REQUIRED
    previous_observation = session.last_observed_packet
    valid = _extended_packet(cmd1=0x81, cmd2=5)
    backend.queue_packets(ProflamePacket.from_frame(replace(valid.frame, err2=valid.frame.err2 ^ 1)))
    result = await async_capture_next_learning_packet(session)
    assert result.error_code == ERROR_CONTRADICTORY_PROFILE
    assert session.last_observed_packet == previous_observation
    assert session.waiting_for_manual
    assert not session.packets
    await backend.close()


def test_learning_accepts_manual_flame_zero_without_granting_transmit_permission():
    """Recorded command pairs with synthetic identity remain valid learning input."""

    async def run():
        backend = FakeRFBackend()
        await backend.connect()
        packets = (
            _packet(remote_id=0x123456, cmd1=0xE1, err1=0xDD, cmd2=0x39, err2=0x10),
            _packet(remote_id=0x123456, cmd1=0xE1, err1=0xDD, cmd2=0x38, err2=0x31),
            _packet(remote_id=0x123456, cmd1=0xA1, err1=0x19, cmd2=0x38, err2=0x31),
        )
        backend.queue_packets(*packets)
        result = await async_learn_remote_profile(backend, timeout=0.2, receive_timeout=0.01)
        assert result.success is True
        assert (result.c1, result.d1, result.c2, result.d2) == (13, 2, 6, 10)
        session = LearnSession(backend=backend, step_timeout=1, receive_timeout=0.1)
        session.remote_id = 0x123456
        session.packets = list(packets)
        session.valid_packets = session.packets_seen = len(packets)
        guided = derive_learn_result_from_session(session)
        assert guided is not None and guided.success
        assert guided.final_packet.state.power and guided.final_packet.state.flame == 0
        assert backend.sent_packets == []  # Learning restoration observes remote actions.

    asyncio.run(run())
