# Proflame2 manual power and flame state

In manual mode, power and flame are independent. Cmd1 bit 0 is power and Cmd2
bits 0–2 are flame. In the extended layout these are W4 and W5 respectively.

When Cmd1/W4 bit 1 is set, bit 0 selects ordinary thermostat mode (0) or SMART
(1). HA reports Power ON and shows the received flame level, including zero
while the burner is idle. In the reported thermostat test, pressing Power OFF
cleared both bits while retaining the selected manual flame level.
[Issue #43](https://github.com/jeffgregx2/HACS-Proflame2/issues/43)

While the latest accepted remote state shows Thermostat ON or SMART, HA
continues to report observations and blocks fireplace command transmission,
including Power ON/OFF. A subsequent accepted manual-mode packet restores
HA control.

## Confirmed legacy flame-zero behavior

The [Issue #33 captures](https://github.com/jeffgregx2/HACS-Proflame2/issues/33#issuecomment-6643963545),
reviewed on 2026-11-04, contain integrity-consistent seven-word manual frames
with **power ON and flame 0**. Flame 0 therefore does not universally imply
power OFF. Two sequences retain power ON/flame 0 while changing light 6 to 2,
once with fan 3 and once with fan 6. AUX (Cmd2 bit 3) and CPI (Cmd1 bit 7)
remain set. No additional mode bit is required by these sequences.

| Transition | Cmd1 | Cmd2 | Meaning |
| --- | --- | --- | --- |
| Before lowering flame | E1 | 39 | ON, flame 1, light 6, fan 3, AUX/CPI ON |
| Lower flame to zero | E1 | 38 | ON, flame 0; accessories unchanged |
| Adjust light | A1 | 38 | ON, flame 0, light 2; other fields unchanged |
| Higher-fan example | E1 | 68 | ON, flame 0, light 6, fan 6, AUX/CPI ON |
| Adjust light | A1 | 68 | ON, flame 0, light 2; other fields unchanged |

Original command/integrity pairs are recorded in the
[implementation design](issue_33_flame_off_design.md#resolved-packet-evidence).
Raw recordings and remote identity are not published here. Structural/parity,
identity, and original integrity validation remain required; semantic acceptance
of zero must not bypass them.

This confirms transmitted fields, not physical pilot operation, continuous fan
operation, or front-burner behavior. Some fireplaces instead shut down at flame
0 or ignore accessory controls in that state. No universal capability can be
inferred from brand, band, identity, or protocol variant.

## Integration policy

- Report an integrity-valid matching ON/zero observation accurately regardless
  of transmit permission, for both legacy and extended frames.
- Sending manual ON/zero requires **Allow flame OFF while power is ON**,
  disabled by default. Preserve zero through accessory edits and state replay;
  never silently substitute flame 1. Without permission, reject that command.
- Only an HA OFF-to-ON request without an explicit flame raises zero to level 1;
  it otherwise retains the selected level. This applies with either option
  setting. Explicit flame values and redundant ON requests bypass that rule.
  Power OFF, accessory edits, and received/restored states preserve flame exactly.
- When CPI support is enabled, a changed CPI/IPI selection sends through the
  normal command queue even with power OFF, for both legacy and extended
  protocols. Keep power OFF and retain flame/accessory settings; do not ignite
  the main burner. Other OFF-state feature edits remain retained without TX
  unless they coalesce with a pending CPI change. Existing debounce and
  controller arbitration still apply; redundant selections do not cause a send.
- Learning IDs and legacy C/D integrity constants are unaffected. The option
  belongs to fireplace configuration, not remote identity.

See the [extended protocol reference](issue_15_extended_protocol_design.md) for
ten-word integrity and temperature fields. The new Issue #33 sequence establishes
legacy behavior; it does not newly establish extended CPI semantics.
The separate [extended Pilot evidence](issue_15_extended_protocol_design.md#pilot-mode-ipi-and-cpi)
does establish W4 bit 7 as 0 = IPI and 1 = CPI. Receiving that mode selection
and exposing HA control of it are distinct implementation responsibilities.

Hardware validation on 2026-11-10 confirmed that YardStick sends a changed
CPI/IPI selection while power remains OFF, including any previously staged
light/fan settings. Native legacy remote captures also confirmed both pilot-mode
selections with power OFF and flame 6 retained. This confirms transmission
behavior; native-remote CPI tracking in HA was not explicitly reported.
