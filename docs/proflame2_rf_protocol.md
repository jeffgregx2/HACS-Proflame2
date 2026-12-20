# SIT Proflame2 Fireplace RF Protocol

## Scope and conventions

A SIT Proflame2 fireplace remote broadcasts a snapshot of fireplace settings using on-off keying (OOK). A command burst contains repeated copies of the frame. Manual power, requested burner level and pilot selection occupy separate fields. In thermostat modes, the two low bits of W4 together identify the operating mode. Reception of a frame establishes the state requested by the transmitter. The protocol provides no fireplace acknowledgement.

The original seven-word (legacy) frame definitions, command check bytes and transmit encoding come from [SmartFire](https://github.com/johnellinwood/SmartFire). The Proflame2 Home Assistant integration decodes both the legacy format and the ten-word extended format. The extended field definitions and integrity checks were established from native remote captures contributed to this project. Radio setup, register values and GPIO timing for the reference controller are in the [LilyGO CC1101 Developer Notes](lilygo_cc1101_controller_dev.md).

| Property | Legacy | Extended |
| --- | --- | --- |
| Project variant name | `legacy_7_word` | `extended_10_word` |
| Decoded words per frame | 7 | 10 |
| Encoded frame length, excluding idle time | 182 channel bits | 260 channel bits |
| Temperature fields | None defined | Units, setpoint and room temperature |
| Frame integrity | Two command check bytes using a profile for the remote | Two check bytes covering alternating words, including the remote ID |

Words are numbered from W1 in transmission order. Each word carries one eight-bit value. Bit 0 is the least significant bit. Decoded byte sequences are hexadecimal and follow transmission order, with the high byte of the 24-bit remote ID first. In the layout tables, [6:4] means bits 6 through 4 inclusive. The mode values 00, 01, 10 and 11 are binary.

### Native remotes used for protocol analysis

| SIT part number | Frame format | Contribution |
| --- | --- | --- |
| `0.584.040` | Legacy | Maintainer’s Mendota handheld remote used to test native transmission and decoding. |
| `0.584.043` | Legacy | Wall-mounted remote. Captured Power ON and OFF frames provide regression vectors for the command and check bytes. [Issue #11 captures](https://github.com/jeffgregx2/HACS-Proflame2/issues/11#issuecomment-5158248072) |
| `0.584.080` (TMFSLA) | Extended | Controlled captures used to establish the ten-word layout and check field changes against remote operations. [Extended frame evidence](issues/issue_15_extended_protocol_evidence.md) |
| `0.584.090` (GTMFSLA) | Extended | Mendota remote with a different transmitter ID. Its captures established that the extended check bytes depend on the remote ID and validated the calculation across both extended remotes. [Extended integrity evidence](issues/issue_26_extended_integrity.md) |

The `0.584.040` and `0.584.080` carry the same FCC ID (`T99058402300`) but transmit different frame formats. The decoded word count distinguishes them. [Remote identification and label evidence](remote_identification.md)

## Frame layout

Each row represents one decoded byte in transmission order. The example column follows a single command down the table. Both examples use the same remote ID and requested state so the format differences are visible at the same word positions.

### Legacy frame

Seven words occupy 182 channel bits before the inter-copy gap. Both command bytes precede both check bytes.

| Word | Field | Contents | Example (hex) |
| --- | --- | --- | --- |
| W1 | Remote ID, high byte | ID bits 23–16 | `12` |
| W2 | Remote ID, middle byte | ID bits 15–8 | `34` |
| W3 | Remote ID, low byte | ID bits 7–0 | `56` |
| W4 | Command 1 | Pilot [7], light [6:4], unassigned [3:2], mode/power [1:0] | `21` |
| W5 | Command 2 | Front/split [7], fan [6:4], auxiliary [3], flame [2:0] | `03` |
| W6 | Err1 | Check byte for W4 using profile constants C1/D1 | `51` |
| W7 | Err2 | Check byte for W5 using profile constants C2/D2 | `57` |

The integration’s internal legacy storage representation interleaves each command with its check byte. The encoder exposes the transmission order above as `ProflameFrame.wire_words`.

### Extended frame

Ten words occupy 260 channel bits before the inter-copy gap. Temperature data follows the two command bytes. The final two words cover alternating bytes from the remote ID, commands and temperature fields.

| Word | Field | Contents | Example (hex) |
| --- | --- | --- | --- |
| W1 | Remote ID, high byte | ID bits 23–16 | `12` |
| W2 | Remote ID, middle byte | ID bits 15–8 | `34` |
| W3 | Remote ID, low byte | ID bits 7–0 | `56` |
| W4 | Command 1 | Pilot [7], light [6:4], unassigned [3], temperature units [2], mode/power [1:0] | `21` |
| W5 | Command 2 | Front/split [7], fan [6:4], auxiliary [3], flame [2:0] | `03` |
| W6 | Setpoint | Whole degrees in the scale selected by W4 bit 2 | `14` |
| W7 | Room temperature, low byte | Bits 7–0 of the temperature in tenths of a degree | `C8` |
| W8 | Room temperature, high byte | Bits 15–8 of the temperature in tenths of a degree | `00` |
| W9 | Odd-word check byte | Computed over W1, W3, W5, W7 in that order | `00` |
| W10 | Even-word check byte | Computed over W2, W4, W6, W8 in that order | `0F` |

## Field definitions

### Command fields

| Word | Bits | Mask | Meaning |
| --- | --- | --- | --- |
| W4 | 1–0 | `03` | Operating mode and power, as defined below |
| W4 | 2 | `04` | Extended temperature units. No legacy meaning established here. |
| W4 | 3 | `08` | Unassigned. The extended manual transmitter retains the learned value. |
| W4 | 6–4 | `70` | Light level |
| W4 | 7 | `80` | Pilot mode |
| W5 | 2–0 | `07` | Flame level |
| W5 | 3 | `08` | Auxiliary output enabled |
| W5 | 6–4 | `70` | Fan level |
| W5 | 7 | `80` | Front/split selection |

Light, flame and fan use levels 0–6 in the supported profiles. The manual legacy encoder emits zero for W4 bits 2 and 3.

| W4 bits 1–0 | Remote mode | Interpretation |
| --- | --- | --- |
| `00` | Manual OFF | Selected flame level may be retained while power is off. |
| `01` | Manual ON | A supported fireplace may keep lights or fan running with flame 0. |
| `10` | Thermostat ON | Remote controls heat demand. Flame 0 requests no main-burner flame. |
| `11` | SMART | Remote controls heat demand and may vary the flame level. |

### Thermostat and SMART broadcasts

In Thermostat ON and SMART modes, the handheld remote compares its measured room temperature with the selected setpoint. It sends a new command burst when it changes the requested burner level, without a button press. Each copy carries the ordinary full-state frame: W4 identifies the mode and carries the light level and pilot selection; W5 carries the requested flame level, fan level, auxiliary output and front/split selection. Legacy receivers can read the requested level but cannot recover the temperatures used to choose it. Extended frames also carry the setpoint and measured room temperature in W6–W8. [Temperature fields and units](#temperature-fields-and-units)

| Mode | Observed burner requests |
| --- | --- |
| Thermostat ON | In a native-remote test with flame level 1 selected, the remote requested level 1 while calling for heat and level 0 when the demand ended. |
| SMART | The remote can request intermediate levels. In one test at a displayed room temperature of 73 °F, setpoints of 72, 73 and 74 °F produced levels 0, 1 and 2. The level increased to 6 at 78 °F and stayed at 6 through 80 °F. |

These observations illustrate the transmitted values. The temperature sampling interval, switching thresholds and delay before transmission have not been established across models. Repeated copies within a burst and a model-specific periodic refresh of unchanged settings are distinct from a new burner request. A receiver cannot infer a state change from elapsed time alone. [Bursts and reception](#bursts-and-reception) · [Reported periodic refresh](../README.md#optional-inactivity-refresh)

A frame with W4 bits 1–0 equal to `10` or `11` and flame 0 requests an idle burner while thermostat control remains active. Accessories retain their own fields. In the reported Power OFF sequence, the remote instead cleared both mode bits and retained the selected manual flame level. Home Assistant suspends manual transmission while either thermostat mode is observed because a subsequent remote broadcast can override a manual command. Control resumes on receipt of a manual-mode frame. [Manual power and flame observations](protocol_manual_state.md)

### Pilot mode: IPI and CPI

W4 bit 7 selects intermittent pilot ignition (0, IPI) or continuous pilot ignition (1, CPI), independently of main power. It expresses the selected mode. Actual pilot flame status is not reported. An extended remote emitted W4 values `14` and `94` when switched from IPI to CPI with the other settings held constant. The integration preserves the current selection in subsequent manual commands unless a pilot-mode change is requested. [Controlled Pilot observations](https://github.com/jeffgregx2/HACS-Proflame2/issues/32)

### Temperature fields and units

On extended remotes, W4 bit 2 selects Celsius (0) or Fahrenheit (1) for both the whole-degree setpoint W6 and the room temperature. Room temperature in degrees is `(256 × W8 + W7) / 10`. The following are separate observations.

| Units | W6 | W7 | W8 | Setpoint | Room |
| --- | --- | --- | --- | --- | --- |
| Fahrenheit | `4F` | `02` | `03` | 79 °F | 77.0 °F |
| Celsius | `1A` | `F5` | `00` | 26 °C | 24.5 °C |

Temperature readings can change between commands from the same remote. The integration uses a canonical manual transmit template with Celsius selected and W6–W8 set to `14 C8 00` (20 °C for both fields). Those transmitted defaults represent no sensor measurement. Incoming integrity is always checked against the bytes actually received, before template normalization. [Temperature observations](https://github.com/jeffgregx2/HACS-Proflame2/issues/32#issuecomment-6566490137) · [Learning ID encoding](learning_id_encoding.md)

## Frame integrity

Both formats use the same byte transform. For input byte `x`, split the high and low nibbles into `h` and `l`. The following pseudocode uses bitwise XOR, shifts and masks. The check bytes are transmitted in addition to the per-word parity described below.

```text
T(x):
    h = x >> 4
    l = x & 0x0F
    high = (h XOR (h << 1) XOR (l << 1)) & 0x0F
    low  = h XOR l
    return (high << 4) | low
```

**Legacy.** Each command has a separate pair of four-bit constants in the learned remote profile. W6 equals `T(W4) XOR ((C1 << 4) | D1)`. W7 equals `T(W5) XOR ((C2 << 4) | D2)`. Both comparisons must match for a known profile.

**Extended.** Each lane starts at zero. For each byte in the listed order, update the lane to `T(lane XOR byte)`. W9 is the result for W1, W3, W5, W7. W10 is the result for W2, W4, W6, W8. Both comparisons must match. The ID participates directly, and no legacy C/D parameters or final XOR are applied. [Extended integrity evidence](issues/issue_26_extended_integrity.md)

## On-air encoding

The LilyGO reference implementation supports the 315 MHz and 433.92 MHz bands. Band selection determines the carrier frequency independently of the frame format. The nominal channel rate is 2400 bits/s, approximately 417 µs per channel bit or 833 µs per two-bit symbol. A channel bit of 1 denotes carrier on, and 0 denotes carrier off. Each word is encoded independently as 13 symbols, in the following order.

| Symbol position | Contents |
| --- | --- |
| 1 | Synchronization symbol S |
| 2 | Start guard, logical 1 |
| 3–10 | Eight data bits, most significant first |
| 11 | Word marker, 1 for W1 and 0 for every subsequent word |
| 12 | Even parity over the eight data bits and marker. Set to 1 when those nine bits contain an odd number of ones. |
| 13 | End guard, logical 1 |

| Symbol | Channel bits in time order |
| --- | --- |
| S | `11` |
| Logical 0 | `01` |
| Logical 1 | `10` |
| Idle (Z in the reference serializer) | `00` |

The word occupies 26 channel bits. For example, W1 = `12` gives `S | 1 | 00010010 | 1 | 1 | 1`. Words follow directly, with no byte-alignment padding between them. A packed buffer starts with its most significant bit. The reference serializer appends nine idle symbols for its single-frame representation. The meaningful transmit length ends at the last word’s guard, independently of buffer padding and repeat spacing.

### Bursts and reception

The final guard ends low, so its last channel bit merges into the inter-copy idle period. A pulse capture that stops at the final falling edge may therefore contain only 181 or 259 channel bits. A missing terminal low can be accounted for only at the expected boundary with the rest of the frame validated. An extra bit inside a word or a truncated data field has no such interpretation.

On one 315 MHz legacy remote, five copies formed a burst. The measured gap was 11–12 additional low periods after the frame core, about 5.0–5.4 ms of continuous low including the final guard bit. This measurement does not establish limits for all remotes. LilyGO’s default ten copies and its optional delayed retransmission are controller policies. [Measured waveform timing](diagnostics/proflame2_waveform_observations.md)

A receiver identifies a complete seven- or ten-word copy, checks symbol pairs, guards, marker positions and parity, then applies the integrity checks for that length. An extended prefix alone cannot establish a legacy frame. For a configured fireplace, the remote ID must match before the observation is applied. A malformed repeat can be skipped when an independently valid copy is available. [LilyGO repeat selection](issues/lilygo_rmt_legacy_repeat_selection_design.md)

## Interoperability examples

The two examples below are synthetic single-frame pulse-code modulation (PCM) vectors. Hex bytes pack demodulated channel bits most significant first. The bit count excludes idle time between repeats and any zero padding in the last storage byte. For a word-level replay, decode exactly the stated number of channel bits. For a replay through the project’s [PCM frame scanner](../custom_components/proflame2/rf/pulse.py), first trim the storage padding, then append 18 low channel bits for the complete legacy example or 10 for the complete extended example. These are the scanner’s boundary checks. Native repeat gaps are described above.

### Decoding a raw legacy frame

```text
PCM (182 bits): E5 65 9A B9 69 95 AE 66 69 5B 96 55 96 E5 55 A5 B9 99 59 AE 66 6A 68
Decoded words:  12 34 56 21 03 51 57
```

1. Read 182 bits from the 23-byte buffer, leaving two padding bits. Split the stream into seven consecutive 26-bit words. W1 starts with the symbol pairs `11 | 10 | 01 01 01 10 01 01 10 01 | 10 | 10 | 10`. These decode to sync, start guard, data `00010010`, first-word marker 1, parity 1 and end guard. W1 is therefore `12`. W2 starts at bit offset 26, inside the fourth storage byte.
2. Decode the remaining words with marker 0. W1–W3 give remote ID `0x123456`. W4 = `21` has mode bits `01` (manual ON), light level 2 and pilot bit 0 (IPI). W5 = `03` requests flame 3, fan 0, auxiliary off and front/split bit clear.
3. W6 = `51` and W7 = `57` are the expected checks for the example profile (C1/D1 = 1/2, C2/D2 = 3/4). The calculation is shown below.

### Decoding a raw extended frame

```text
PCM (260 bits): E5 65 9A B9 69 95 AE 66 69 5B 96 55 96 E5 55 A5 B9 59 95 6E A5 95 6B 95 55 56 E5 55 55 B9 56 A9 60
Decoded words:  12 34 56 21 03 14 C8 00 00 0F
```

1. Read 260 bits from the 33-byte buffer, leaving four padding bits. Decode ten consecutive 26-bit words using the same guards, marker and parity rules. W1–W5 give the same remote ID and manual fireplace settings as the legacy example.
2. W4 bit 2 is clear (Celsius). W6 = `14` gives a setpoint of 20 °C. W7 = `C8` and W8 = `00` give a room temperature of `0x00C8 / 10` = 20.0 °C.
3. W9 = `00` and W10 = `0F` are the odd- and even-word check bytes. W8 and W9 are both zero here: the first is temperature data and the second is a calculated check byte. Both occupy a full word on air.

### Generating the check bytes and parity

Byte and nibble values below are hexadecimal. In the legacy calculation, the [byte transform T](#frame-integrity) takes one command byte. In the extended calculation, it takes the XOR of the current lane accumulator and the next decoded word.

**Legacy.** For W4 = `21`, the nibbles are `h = 2`, `l = 1`. The transformed high nibble is `(2 XOR 4 XOR 2) AND F = 4`, and the low nibble is `2 XOR 1 = 3`. Thus `T(21) = 43`. Applying each command’s own profile constants gives the two transmitted bytes:

| Result | Command | Transform | Packed C/D | Final XOR |
| --- | --- | --- | --- | --- |
| W6 (Err1) | W4 = `21` | `43` | `12` | `43 XOR 12 = 51` |
| W7 (Err2) | W5 = `03` | `63` | `34` | `63 XOR 34 = 57` |

**Extended.** Start two independent accumulators at zero. Each cell shows the previous accumulator XOR the next word, followed by the result of applying T. Only the last row supplies transmitted check bytes.

| Step | Odd words → W9 | Even words → W10 |
| --- | --- | --- |
| 1 | W1: `T(00 XOR 12) = 73` | W2: `T(00 XOR 34) = D7` |
| 2 | W3: `T(73 XOR 56) = C7` | W4: `T(D7 XOR 21) = D9` |
| 3 | W5: `T(C7 XOR 03) = C8` | W6: `T(D9 XOR 14) = E1` |
| 4 | W7: `T(C8 XOR C8) = 00` | W8: `T(E1 XOR 00) = 0F` |

**Per-word parity.** After generating the check bytes, encode every word, including the checks, with its own parity bit. For W1 = `12`, the data contains two ones and the first-word marker adds one. Parity is 1, bringing the count to four. Legacy W6 = `51` contains three ones with marker 0, so its parity is also 1. Extended W10 = `0F` contains four ones with marker 0, so its parity is 0.

**Implementation pitfalls**

- Preserve transmission order. In legacy the command sequence is W4, W5, Err1, Err2. In extended the calculation starts with the ID bytes and includes all three temperature bytes exactly as received. Replacing observed values with the manual transmit template before validation changes the inputs.
- Process every extended lane input, including zero. In the final even-lane step above, XOR with zero leaves `E1` unchanged, but applying T still changes it to `0F`. Applying T only once after XORing all four words also gives the wrong algorithm.
- Keep the calculation boundaries separate. Frame checks cover decoded data bytes. Word parity covers eight data bits plus the marker. Sync, guards, parity, inter-copy gaps and storage padding are outside the frame checks. A receiver validates word structure and parity as well as both check bytes for the applicable format.

The reference implementations are the [state encoder](../custom_components/proflame2/protocol/encoder.py), [integrity functions](../custom_components/proflame2/protocol/ecc.py) and [waveform serializer](../custom_components/proflame2/rf/waveform.py).
