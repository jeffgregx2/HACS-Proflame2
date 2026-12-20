# LilyGO CC1101 Controller Developer Notes

These notes describe the LilyGO backend at the level needed to implement or
verify a compatible controller. End-user setup is documented in
[LilyGO T-Embed CC1101 Controller](lilygo_cc1101_controller.md).

## Scope

The LilyGO controller is an ESPHome device built around an ESP32-S3 and CC1101.
Home Assistant owns profile storage, command policy, and Proflame2 packet
construction. The firmware is responsible for:

- Emitting the exact transmit bitstream supplied by Home Assistant.
- Capturing GDO0/RMT PCM windows for guided learning, with FIFO available as a
  rollback path.
- Publishing bounded RMT captures for Home Assistant to validate against the learned profile.
- Filtering legacy packets by serial and C/D profile on the FIFO fallback path.

The [Proflame2 RF Protocol](proflame2_rf_protocol.md) defines the legacy and extended wire formats, integrity checks and burst encoding. The tables below describe the LilyGO implementation of that protocol. Register definitions are in the [TI CC1101 data sheet](https://www.ti.com/lit/ds/symlink/cc1101.pdf).

Measured timing observations and protocol-documentation follow-ups are recorded
in [Measured Proflame2 Waveform Notes](diagnostics/proflame2_waveform_observations.md).
In particular, distinguish observed native repeat gaps from decoder acceptance
thresholds; they are not necessarily the same rule.

## Native API Connection and Availability

The v0.7.2 HA transport uses registered `esphome.<node>_<action>` services and
public HA entity states. It does not reuse ESPHome's private runtime, API client
or state maps. The advertised minimum is HA 2025.8.0, matching the existing
options-flow helper requirement; unchanged released v0.7.1 LilyGO firmware is
the compatibility baseline. RF encoding, repeat counts and firmware timing are
unchanged.

Before the first TX after controller boot, the last-request-ID entity can be
`unknown`: firmware suppresses publication of its initially empty ID. This value
is permitted during readiness checks, while the enabled entity itself and other
live critical telemetry remain required. It cannot confirm a transmission;
confirmation still needs the new matching ID and fresh completion counter.

Endpoint bindings are scoped to the selected ESPHome entry/controller. Registry,
service and public availability events invalidate cached bindings. TX completion
uses matching request identity plus fresh success/failure counters and terminal
telemetry; return from a public HA action call alone does not establish local
TX completion or fireplace reception. Required telemetry disabled by the user
must be re-enabled in HA; there is no fallback to private ESPHome data.

See the [transport design](issues/issue_22_v0_7_2_public_transport_design.md) and
[hardware validation protocol](issues/issue_22_v0_7_2_hardware_validation.md) for the
compatibility/release gates and the remaining real-hardware qualification.

At runtime, Home Assistant's ESPHome integration connects directly to LilyGO
through the native API. ESPHome Builder compiles/installs firmware and provides
a log viewer; it is not an intermediary required for normal fireplace operation.
Restarting Builder alongside HA does not invalidate an HA startup/recovery test.

### Heartbeat and offline detection

The native API already has a ping/pong heartbeat. Source verification for
Home Assistant **2026.11.1**, which pins **aioesphomeapi 46.25.0**, found:

| Setting | Default | Owner |
| --- | --- | --- |
| Ping interval | 20 seconds | HA's native API client library |
| Timeout after the first unanswered ping | 90 seconds (4.5 times the interval) | HA's native API client library |
| Possible detection time after silent connection loss | Approximately 90–110 seconds | Depends on where loss occurs within the ping interval |

If LilyGO loses power without closing its connection cleanly, HA can wait up to
20 seconds before the next ping, then allow 90 seconds for a response. A clean
disconnect or a socket/network error can be detected sooner. These defaults are
version-specific, not a guaranteed detection deadline for every installation.

The maintainer measured **1 minute 50 seconds** from controller power-off to the
fireplace sensor's `operational_status` becoming `unavailable`, without changing
settings or sending commands. That is consistent with the default heartbeat
window. It does not independently prove the precise ping/timeout sequence;
matching native API logs would be needed for that attribution. An earlier test
that became unavailable after a rejected setting edit does not establish that
such an edit is required for detection.

### Configuration limits

- There is no documented native API YAML heartbeat/keepalive interval setting.
  HA's standard ESPHome integration does not expose a keepalive interval option
  in its configuration UI; it creates the client with the library default.
- The Python API client accepts a `keepalive` argument, but HA owns this shared
  client. Proflame2 does not create a separate API connection or modify HA's
  client internals to shorten the timeout.
- `api.reboot_timeout` controls rebooting a running device when no API client
  connects. It does not control how quickly HA detects a powered-off controller.
- RF active listening, delayed retransmission and inactivity refresh are separate
  from this network heartbeat. Changing them is not a supported way to tune
  HA's native API disconnect timeout.

### Connection detection versus sensor publication

The [issue #36 publication fix](issues/issue_36_connection_state_publication_design.md),
targeted for v0.7.1, notifies entities after Proflame2's backend connection flag
changes. Its fixed 100 ms one-shot coalesces notifications; it does not shorten
upstream connection-loss detection or delay reconnection/control work. Entities
publish their current derived status rather than forcing `ready` on recovery.
A connection transition does not change fireplace state or state confidence.

For support, distinguish these two phases: **detect the lost/recovered API
connection**, then **publish the current status in HA**. A roughly two-minute
silent-loss interval can be consistent with the heartbeat defaults; remaining
`unavailable` after the backend has recovered is the stale-publication problem
addressed by #36. `ready` means the integration is ready for operation, not that
the physical fireplace has acknowledged a command.

### Upstream references

- [Native API configuration and reboot_timeout](https://esphome.io/components/api/#configuration-variables)
- [HA 2026.11.1 ESPHome dependency versions](https://github.com/home-assistant/core/blob/2026.11.1/homeassistant/components/esphome/manifest.json)
- [HA 2026.11.1 shared API client creation](https://github.com/home-assistant/core/blob/2026.11.1/homeassistant/components/esphome/manager.py)
- [aioesphomeapi 46.25.0 ping default and keepalive argument](https://github.com/esphome/aioesphomeapi/blob/v46.25.0/aioesphomeapi/client_base.py)
- [aioesphomeapi 46.25.0 timeout ratio and scheduling](https://github.com/esphome/aioesphomeapi/blob/v46.25.0/aioesphomeapi/connection.py)

## HA Device Registry Compatibility

### Tested upgrade and firmware combinations

The v0.7.2 candidate was hardware-tested with ESPHome Builder 2026.6.0 firmware
on HA 2025.8.0, 2026.1.0, 2026.8.0, 2026.9.0 and 2026.11.2. The same HA
configuration passed both the staged chain and a direct restored-baseline
2025.8.0 to 2026.11.2 upgrade, retaining identities and TX/RX operation. A
separate smoke test passed on HA 2026.11.2 with firmware built from the released
v0.7.1 source tag using Builder 2026.6.0. These are sampled tested combinations,
not qualification of every intermediate release or historical firmware binary.

ESPHome 2026.7 removes the legacy object-ID discovery fallback. Older HA
clients cannot reconstruct the missing IDs, causing duplicate unique IDs and
missing entities before Proflame2 can bind telemetry. HA 2026.1 includes that
reconstruction support; HA 2026.8 additionally migrates the entity registry
to the newer unique-ID format. Keep Builder 2026.6.x for HA 2025.8–2025.12,
and upgrade HA before installing firmware built with Builder 2026.7 or newer.
The package's Builder 2026.6.0 minimum expresses existing build requirements;
the transport migration does not require an existing controller to be reflashed.

### Registry adapter

HA 2025.8.0 remains the integration minimum. Registry lookups and ownership
reads go through `DeviceRegistryCompatibility`. Its legacy implementation is
selected before HA 2026.8 and preserves the existing public lookup and ownership
set. The modern implementation uses entry-scoped identifier lookup and the
single owning entry. Selection uses HA's public major/minor version constants;
modern failures do not trigger a hidden legacy fallback.

The same interface is used by identity migration and controller-device event
filtering. Existing migration safeguards preserve registry identity and reject
shared legacy ownership. This is HA-only compatibility code; firmware actions,
telemetry and RF behavior are unchanged. V08-03 removes deprecated entity
parent hints; the existing runtime maintains the parent through the selected
controller registry device ID on both supported HA versions. Entity registration
therefore cannot override that link through a global identifier lookup.

## Hardware Defaults

The production ESPHome package configures the controller for:

| Setting | Value |
| --- | --- |
| Base RX/TX frequency | 314.973 MHz (315 MHz band) or 433.920 MHz (433 MHz band). The optional TX offset applies only to transmission. |
| Data rate | `2400` bps |
| Modulation | ASK/OOK |
| TX payload bit length | Supplied by Home Assistant: `182` bits for legacy frames and `260` bits for supported extended frames |
| TX repeat count | 10 copies with the production package override |
| TX data pin | `GDO0` |
| RX export window | `6000` ms |
| Active-listener scan interval | `1500` ms |
| Active-listener duplicate suppression | `5000` ms |

The firmware treats TX and RX as mutually exclusive radio states. TX has
priority: active listening is paused before transmit and restored afterward if
it was enabled.

## TX Model

Home Assistant sends an already-encoded air payload, payload bit length, and
repeat count. Firmware must not recompute ECC, reinterpret state, or modify the
payload. Its job is to reproduce the RF waveform.

The working LilyGO TX path is `proflame_native_groups` with
`native_remote` timing and `continuous_tx` repeat boundaries. A command is sent
as one RF burst containing multiple copies, with ten copies by default.
This lets `rtl_433` observe one logical Proflame2 command.

The timing-critical transmit loop is intentionally monolithic. The order of
preload writes, enter-TX, TX-ready waits, scheduled GDO writes, repeat
boundaries, and set-idle calls is RF-visible. Do not refactor the inner timing
loop without scope/rtl_433/fireplace validation.

### Command Repeats and Delayed Retransmission

The default settings are intended for normal use; most users should not need to
adjust them. Starting with v0.7.0-beta4, LilyGO uses these defaults:

| Setting | Default | Where to change it |
| --- | --- | --- |
| `proflame2_diagnostic_repeat_count_override` | `10` | ESPHome device YAML, under `substitutions:`; rebuild and install afterward |
| Delayed Retransmission | OFF | The ESPHome device's configuration controls in Home Assistant |

### Why Commands Are Repeated

One press on a native remote sends several copies of the same command in rapid
succession. Our captured native remote sends five copies in one burst; later
duplicate bursts were observed about 15-16 seconds apart. That timing should not
be assumed for every remote model. Copies within a burst and a later repeat of
the whole burst are two different things.

Earlier stable LilyGO firmware also sent five copies, but did not send a later
repeat burst. Extensive repeated testing found that the fireplace occasionally
ignored a command even when an SDR running rtl_433 decoded it correctly. A
successful transmission or decode does not confirm that the fireplace received
and acted on the command.

### Ten Copies Per Command

Increasing the number of copies from five to ten appeared to meaningfully
improve fireplace reception in testing. This is now the default, so no YAML
change is needed unless you previously configured a different override.

The tradeoff is roughly twice the transmission time: about 0.8 seconds for a
legacy remote profile and 1.15 seconds for an extended profile. LilyGO cannot
listen to the native remote during that burst, and the radio cannot start
another transmission until the current one finishes. See
[Using the original remote](lilygo_cc1101_controller.md#using-the-original-remote) for overlapping changes.

### Optional Delayed Retransmission

When enabled, **Delayed Retransmission** sends the whole command burst again
about two seconds after the first burst finishes, unless newer activity cancels
it. This is separate from the ten copies sent within each burst; the two-second
interval is LilyGO's retry timing, not the native remote timing measured above.

The successful ten-copy tests did not require this extra burst, so the default
is OFF. It remains available for troubleshooting intermittent reception. The
switch restores its last saved setting at boot and defaults to OFF if no
setting has been saved. Neither setting guarantees
reception; controller placement, range, and interference still matter.

## Firmware TX Coverage

Run `make firmware-unit-test` to compile and execute the transport-only C++
TX helpers on the host with `gcov` coverage enabled. The test verifies the
seven-word/182-bit and ten-word/260-bit payload layouts, the no-override
default, explicit override behavior, and every reachable validation rejection.

This host test does not prove RF timing or CC1101 behavior. Full target-side
ESP-IDF coverage requires an instrumented firmware build and a physical JTAG
connection with OpenOCD to dump coverage counters from the ESP32-S3. That
hardware coverage workflow is not configured in this repository.

### TX CC1101 Register Settings

The production TX path configures the CC1101 with these register values for
`314973000` Hz and `2400` bps:

| Register | Value | Purpose |
| --- | --- | --- |
| `IOCFG2` | `0x2E` | Leave GDO2 as high-impedance GPIO-style output. |
| `IOCFG1` | `0x2E` | Leave GDO1 unused. |
| `IOCFG0` | `0x2E` | Let firmware drive GDO0 directly for async OOK data. |
| `FIFOTHR` | `0x47` | Conservative FIFO threshold. |
| `PKTLEN` | `0xFF` | Not used for the async GDO transmit waveform. |
| `PKTCTRL1` | `0x04` | Address/check features disabled for this use. |
| `PKTCTRL0` | `0x32` | OOK packet configuration retained from the validated path. |
| `FSCTRL1` | `0x06` | Frequency synthesizer control. |
| `FSCTRL0` | `0x00` | Frequency offset disabled. |
| `FREQ2` | `0x0C` | Frequency word for `314973000` Hz. |
| `FREQ1` | `0x1D` | Frequency word for `314973000` Hz. |
| `FREQ0` | `0x45` | Frequency word for `314973000` Hz. |
| `MDMCFG4` | `0xF6` | Data-rate exponent/filter setting for 2400 bps TX. |
| `MDMCFG3` | `0x83` | Data-rate mantissa for 2400 bps TX. |
| `MDMCFG2` | `0x30` | ASK/OOK, no Manchester. |
| `MDMCFG1` | `0x22` | Channel spacing/config value from validated path. |
| `MDMCFG0` | `0xF8` | Channel spacing/config value from validated path. |
| `DEVIATN` | `0x00` | No FSK deviation for OOK. |
| `MCSM1` | `0x30` | State-machine behavior used by validated TX. |
| `MCSM0` | `0x18` | Calibration behavior used by validated TX. |
| `FOCCFG` | `0x16` | Frequency offset compensation disabled/low impact. |
| `BSCFG` | `0x6C` | Bit synchronization config from validated path. |
| `AGCCTRL2` | `0x43` | AGC config from validated TX path. |
| `AGCCTRL1` | `0x40` | AGC config from validated TX path. |
| `AGCCTRL0` | `0x91` | AGC config from validated TX path. |
| `FREND1` | `0x56` | Front-end TX/RX config from validated path. |
| `FREND0` | `0x11` | OOK PA table entry selection; `PA_POWER=1`. |
| `FSCAL3` | `0xE9` | Frequency synthesizer calibration. |
| `FSCAL2` | `0x2A` | Frequency synthesizer calibration. |
| `FSCAL1` | `0x00` | Frequency synthesizer calibration. |
| `FSCAL0` | `0x1F` | Frequency synthesizer calibration. |
| `TEST2` | `0x81` | CC1101 test register from validated path. |
| `TEST1` | `0x35` | CC1101 test register from validated path. |
| `TEST0` | `0x09` | CC1101 test register from validated path. |
| `PATABLE[0]` | `0x00` | Carrier off. |
| `PATABLE[1..7]` | `0xC6` | Carrier on. |

The PA table is not optional. If every PATABLE entry is nonzero, "off" symbols
become continuous carrier and the fireplace will not see the intended OOK
waveform.

## RX Model

The normal RX path configures the CC1101 for asynchronous OOK data on GDO0 and
uses the ESP32 RMT peripheral to preserve timing. Firmware quantizes bounded
GDO0 runs to 417 us PCM bits and Home Assistant validates the Proflame2 frame.
This is the default for guided learning and active listening.

The previous FIFO path remains available through `Active Listener RX Path:
fifo` only as a fallback when RMT has compatibility problems. It drains raw
FIFO bytes into a rolling window and scans offsets for candidates. Do not
reintroduce the earlier edge-ownership design; it is neither the RMT PCM path
nor the FIFO fallback path.

The persistent first-boot path is controlled by
`proflame2_active_listener_rx_path_default`, which is `rmt_pulse` in the base
package. Selecting `fifo` through the config entity persists across reboots;
changing the substitution later does not override a saved selection.

### RX CC1101 Register Settings

The optional FIFO capture/listener path uses this register set for
`314973000` Hz and `2400` bps:

| Register | Value | Purpose |
| --- | --- | --- |
| `IOCFG2` | `0x2E` | GDO2 unused for FIFO RX. |
| `IOCFG1` | `0x2E` | GDO1 unused. |
| `IOCFG0` | `0x2E` | GDO0 unused for RX edge ownership. |
| `FIFOTHR` | `0x47` | FIFO threshold used by polling drain loop. |
| `SYNC1` | `0x00` | Sync disabled. |
| `SYNC0` | `0x00` | Sync disabled. |
| `PKTLEN` | `0xFF` | Fixed-length byte window source; software scans offsets. |
| `PKTCTRL1` | `0x00` | Address/status filtering disabled. |
| `PKTCTRL0` | `0x00` | Fixed packet mode, CRC/whitening disabled. |
| `FSCTRL1` | `0x06` | Frequency synthesizer control. |
| `FSCTRL0` | `0x00` | Frequency offset disabled. |
| `FREQ2` | `0x0C` | Frequency word for `314973000` Hz. |
| `FREQ1` | `0x1D` | Frequency word for `314973000` Hz. |
| `FREQ0` | `0x45` | Frequency word for `314973000` Hz. |
| `MDMCFG4` | `0x56` | Wide RX bandwidth with 2400 bps exponent. |
| `MDMCFG3` | `0x83` | Data-rate mantissa for 2400 bps. |
| `MDMCFG2` | `0x30` | ASK/OOK, no Manchester, no sync requirement. |
| `MDMCFG1` | `0x02` | Channel spacing/config value from rfcat-like RX. |
| `MDMCFG0` | `0xF8` | Channel spacing/config value from rfcat-like RX. |
| `DEVIATN` | `0x00` | No FSK deviation for OOK. |
| `MCSM1` | `0x3F` | Stay in RX/FIFO-friendly state-machine behavior. |
| `MCSM0` | `0x18` | Calibration behavior used by validated RX. |
| `FOCCFG` | `0x17` | rfcat-like frequency offset compensation setting. |
| `BSCFG` | `0x6C` | Bit synchronization config from validated RX. |
| `AGCCTRL2` | `0x03` | rfcat-like slicer/AGC threshold behavior. |
| `AGCCTRL1` | `0x40` | AGC config from validated RX path. |
| `AGCCTRL0` | `0x91` | AGC config from validated RX path. |
| `FREND1` | `0xB6` | Wide-bandwidth front-end setting. |
| `FREND0` | `0x10` | RX front-end/OOK setting from rfcat-like profile. |
| `FSCAL3` | `0xE9` | Frequency synthesizer calibration. |
| `FSCAL2` | `0x2A` | Frequency synthesizer calibration. |
| `FSCAL1` | `0x00` | Frequency synthesizer calibration. |
| `FSCAL0` | `0x1F` | Frequency synthesizer calibration. |
| `TEST2` | `0x88` | Wide-bandwidth RX test register. |
| `TEST1` | `0x31` | Wide-bandwidth RX test register. |
| `TEST0` | `0x09` | CC1101 test register from validated RX path. |

These values are intentionally close to the rfcat/YardStick receive model:
disable sync/Manchester/CRC assumptions, accept a byte window, and let software
try bit offsets and candidate boundaries. A single register change can turn
valid Proflame2 traffic into all-`0xFF`/all-`0x00` noise or unstable candidate
windows.

## Active Listening

Active listening is enabled by default for LilyGO entries. The default RMT path
rejects short and invalid timing segments in firmware, then Home Assistant
performs Proflame2 validation, learned-profile acceptance, and state policy.
The FIFO rollback path retains its firmware-side learned-profile filtering.

The production behavior is:

- RMT is armed continuously with a 30 ms idle completion threshold and bounded
  256-symbol capture buffer.
- Quantize valid high/low runs to 417 us PCM bits and discard short or invalid
  segments before they reach Home Assistant.
- Publish bounded PCM artifacts for Home Assistant semantic validation.
- Let Home Assistant ignore nonmatching profiles and unchanged observed state.
- Return an accepted observed state to the LilyGO display immediately.

The FIFO rollback path instead maintains a rolling buffer and scans about every
`1500` ms after the initial `6000` ms window is available.

Idle/no-candidate RF noise should not be treated as a dropped Proflame2 packet.
It may be logged at a suppressed diagnostic cadence, but it should not flood
Home Assistant or increment the production dropped-packet counter.

## Validation Expectations

After firmware or register changes, validate at least:

- LilyGO TX is accepted by the fireplace.
- LilyGO TX is decoded by `rtl_433` as one logical command.
- Native remote changes are received when active listening is enabled.
- TX still works after active listening has been enabled.
- Active listening resumes after TX.
- Home Assistant remains responsive and no tight retry/scan loop is introduced.

For deeper RF validation, compare the current implementation against
[esphome/components/proflame2_tembed/README.md](../esphome/components/proflame2_tembed/README.md),
which preserves the detailed scope-derived timing notes.
