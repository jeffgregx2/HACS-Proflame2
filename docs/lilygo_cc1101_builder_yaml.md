# Example ESPHome Builder YAML for LilyGO

This is what ESPHome Builder 2026.8.2 generated after selecting **ESP32-S3
DevKitC-1 (Espressif)** and naming the device **Living-Room-Fireplace**. The
credential values below are placeholders. Start with the YAML Builder creates
for your device so you keep its name and credentials.

```yaml
# Board: ESP32-S3 DevKitC-1 (Espressif)
# Definition: definitions/boards/esp32-s3-devkitc-1/manifest.yaml

esphome:
  name: living-room-fireplace
  friendly_name: Living-Room-Fireplace

esp32:
  variant: esp32s3
  flash_size: 8MB
  framework:
    type: esp-idf

logger:

api:
  encryption:
    key: "<your generated API encryption key>"

ota:
  - platform: esphome

wifi:
  ssid: !secret wifi_ssid
  password: !secret wifi_password
  ap:
    ssid: Living-Room-Fir Fallback Hotspot
    password: "<your generated fallback hotspot password>"

captive_portal:
```

Keep the board, flash size, and framework settings that ESPHome Builder
generated. If Builder leaves out `flash_size`, leave it out. See
[ESP32 board and flash settings](esphome_firmware_build.md#esp32-board-and-flash-settings)
for more details.

The helper adds the Proflame2 packages, which supply the radio, SPI bus and
display settings. Use the starter YAML above as your baseline and follow the
Secrets and OTA steps below. Wait until the LilyGO YAML Helper has generated
the final configuration and you have successfully flashed the LilyGO before
adding any other configuration.

## Move credentials into ESPHome Secrets

Do this **before copying the device YAML into the helper or sharing it**.
Never post your credentials online. When you paste your device YAML into a
GitHub issue or forum post, `!secret` references show only the names of the
secrets. Share only the device YAML after checking it for any remaining
credential values. Keep `secrets.yaml` private.

1. In the ESPHome Builder dashboard, open **Secrets**. This edits ESPHome's
   `secrets.yaml`.
2. If the Wi-Fi network name (SSID) and password are already defined in `secrets.yaml`,
   use those key names in the LilyGO's `wifi` configuration. Otherwise, add
   the network name and password as shown below. Copy the API key and fallback
   hotspot password from this LilyGO's YAML into its own entries.

   ```yaml
   wifi_ssid: "<your Wi-Fi network name>"
   wifi_password: "<your Wi-Fi password>"
   living_room_fireplace_api_key: "<your generated API encryption key>"
   living_room_fireplace_fallback_password: "<your generated fallback hotspot password>"
   ```

3. Save **Secrets**. Open **Edit** on the LilyGO and replace the matching
   sections with references like the ones below. If you reused Wi-Fi entries
   with different names, use those names after `!secret`. Write each
   `!secret` reference without quotes.

   ```yaml
   api:
     encryption:
       key: !secret living_room_fireplace_api_key

   wifi:
     ssid: !secret wifi_ssid
     password: !secret wifi_password
     ap:
       ssid: Living-Room-Fir Fallback Hotspot
       password: !secret living_room_fireplace_fallback_password
   ```

4. Save the device YAML.

## Secure OTA updates before the first install

The starter OTA block does not require a password or encryption. We strongly
advise setting up OTA protection before the first USB install to prevent
unauthorized firmware updates. Follow the section for your ESPHome Builder
version and save the device YAML before continuing to the helper.

### ESPHome Builder 2026.9.0 or later

Modify the OTA block as follows to enable encrypted firmware updates:

```yaml
ota:
  - platform: esphome
    encryption:
```

A separate OTA password is unnecessary. Continue to
[Use the LilyGO YAML helper](#use-the-lilygo-yaml-helper).

### ESPHome Builder earlier than 2026.9.0

Generate an OTA password locally using the command for your operating system.
Both commands produce 32 random hexadecimal characters.

**macOS or Linux** (with OpenSSL installed)

```sh
openssl rand -hex 16
```

**Windows** (in PowerShell)

```powershell
$bytes = New-Object 'byte[]' 16
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $rng.GetBytes($bytes)
    [System.BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
} finally {
    $rng.Dispose()
}
```

1. Add the password to **Secrets** and save it:

   ```yaml
   living_room_fireplace_ota_password: "<your OTA password>"
   ```

2. In the device YAML, add the password reference to the existing OTA entry and
   save the file:

   ```yaml
   ota:
     - platform: esphome
       password: !secret living_room_fireplace_ota_password
   ```

## Use the LilyGO YAML helper

Check that every `!secret` reference in the device YAML has a matching entry
in **Secrets**. A missing entry will stop ESPHome from building the firmware.
Once all entries are in place, copy the complete device YAML and follow the
[Update the ESPHome YAML](lilygo_cc1101_controller.md#update-the-esphome-yaml)
instructions.
