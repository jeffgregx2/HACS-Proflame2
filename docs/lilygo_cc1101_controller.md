# LilyGO T-Embed CC1101 Controller

The LilyGO T-Embed CC1101 is a Wi-Fi fireplace controller for Proflame2. It
runs ESPHome firmware and is intended to be installed near the fireplace.

Use this guide when you want a permanent controller that can control the
fireplace and keep Home Assistant updated when the original remote is used.

Each LilyGO controller supports one fireplace in this integration. Home
Assistant rejects assigning a second fireplace to the same LilyGO. Use a
separate LilyGO for each fireplace. Its RF band remains configured through
ESPHome YAML; there is no Home Assistant band selector for LilyGO.

## Capabilities

| Capability | Supported |
| --- | --- |
| Control the fireplace | Yes |
| Guided learning from the original remote | Yes |
| Active listening after setup | Yes |
| Home Assistant state updates from original remote | Yes |
| Additional controller software required | ESPHome Builder to configure |

## Pros And Cons

Pros:

- Can be placed near the fireplace over Wi-Fi.
- Supports active listening, so Home Assistant can track original remote changes.
- Has a built-in screen for local status.
- Good fit for a permanent installation.

Cons:

- Requires compatible LilyGO T-Embed CC1101 hardware.
- Requires ESPHome firmware setup.
- Requires USB power near the fireplace.
- Depends on Wi-Fi reliability.

## Placement

During guided learning, hold the original remote within about 3 feet of the
LilyGO controller.

For normal operation, start with the LilyGO within about 15 feet of the
fireplace. This is only a starting point. Your home layout, fireplace enclosure,
metal, Wi-Fi placement, and local interference can change the reliable range.

## Setup Overview

The LilyGO controller requires firmware compatible with the Proflame2
integration installed in Home Assistant.

ESPHome Builder creates and installs the software that runs on your LilyGO.
If you don't have it yet, [install ESPHome Builder](https://esphome.io/install/).
Home Assistant's ESPHome integration connects to the LilyGO after it is set up.

Setup has five main parts:

1. Install the [Proflame2 Home Assistant integration](../README.md#installation).
2. [Create The ESPHome Device](#create-the-esphome-device) to generate the
   device YAML configuration file.
3. [Update the ESPHome YAML](#update-the-esphome-yaml) using the LilyGO YAML helper.
4. [Build and install the firmware](#build-and-deploy) on the LilyGO. The first install normally uses
   USB; later updates should use Over-The-Air (OTA) updates via Wi-Fi.
5. [Add the LilyGO to Home Assistant](#add-the-esphome-device-to-home-assistant),
   then [add your fireplace](#add-the-fireplace-in-home-assistant) and learn the
   original remote.

### Home Assistant and ESPHome Builder versions

For new LilyGO firmware builds, use these version combinations:

| Home Assistant version | ESPHome Builder version | Guidance |
| --- | --- | --- |
| **2025.8 - 2025.12** | **2026.6.x** | **Builder must remain on 2026.6.x.** Firmware built with Builder 2026.7 or newer will not be discovered correctly by these HA versions. |
| **2026.1 or newer** | **2026.6.0 or newer** | Upgrade HA first before installing firmware built with Builder 2026.7 or newer. |

Our upgrade tests used **ESPHome Builder 2026.6.0**. Older Builder versions
cannot build the current LilyGO firmware configuration.

Existing v0.7.1 LilyGO firmware is compatible with the v0.7.2 Proflame2
integration and does not require an upgrade.

## Create The ESPHome Device

Using ESPHome Builder, add a new device so ESPHome creates the device YAML
configuration file for your Home Assistant installation.

The steps below use ESPHome Builder **2026.8.2**. Earlier versions may show the
name and board prompts in a different order.

1. In Home Assistant, open ESPHome Builder.
2. Select **Create Device**, then **Create new project**.
3. Under **Select your board**, choose **ESP32-S3**.
4. Plug the LilyGO into the computer running your browser using a USB data
   cable. Select **Connect your board** and choose the USB port for your LilyGO.
   On macOS, use **Google Chrome** for this step. The USB port picker does not
   work in Safari on macOS.
   If it appears only briefly, reconnect the cable with the port picker open.
5. When prompted to pick your specific board, search for and select
   **ESP32-S3 DevKitC-1 (Espressif)**.
6. Under **Name your device**, use a name that identifies the room, such as
   `Living-Room-Fireplace`, then select **Finish setup**.
7. When the device has been created, select `EDIT` to open the YAML
   configuration file. See the [example Builder YAML and Secrets instructions](lilygo_cc1101_builder_yaml.md)
   for what it should look like and how to move credentials into Secrets
   before using the helper or sharing your YAML.

Builder derives the configuration YAML filename and network hostname from
the `esphome.name` stored in the YAML file.

ESPHome's guide for creating devices in Home Assistant is here:
https://esphome.io/guides/getting_started_hassio/

## Update The ESPHome YAML

After ESPHome creates the base device, use the LilyGO YAML helper to update the
device YAML configuration file:

1. In ESPHome Builder, open the YAML editor for the device you created in the
   prior step.
2. Complete the [ESPHome Secrets and OTA setup](lilygo_cc1101_builder_yaml.md#move-credentials-into-esphome-secrets)
   and check that every `!secret` reference has a value. Then select all of the
   device YAML and copy it.
3. Open the
   [LilyGO YAML helper](https://jeffgregx2.github.io/HACS-Proflame2/tools/lilygo-yaml-helper.html).
4. Paste the copied YAML into the left text box in the helper.
5. Select `Add LilyGO Proflame2 support`.
6. Copy the generated YAML from the right text box.
7. Return to the ESPHome Builder YAML editor.
8. Select all of the existing YAML text - you will replace the entire
   configuration with the updated YAML from the helper.
9. Paste the changed YAML from the helper.
10. Save the YAML in ESPHome Builder.

The helper preserves your `api`, `ota`, `wifi`, `logger`, and device identity
settings. It ensures the configuration uses ESP-IDF and adds the Proflame2
package references and a restart switch.

If the helper reports missing `api`, `ota`, or `wifi` sections, verify that you
have the complete device YAML from ESPHome Builder and paste it into the
helper again.

If you are upgrading an existing LilyGO configuration that uses Arduino, see
the [ESP-IDF migration instructions](lilygo_cc1101_manual_yaml.md#esp-idf-migration).

If you prefer to edit the YAML yourself, use the
[manual YAML overlay](../esphome/examples/lilygo_cc1101_overlay.yaml) and
follow the [manual setup instructions](lilygo_cc1101_manual_yaml.md).

## Radio Band

The default LilyGO radio band is 315 MHz. If the label on the original remote
states 433.92 MHz, add this setting to the top-level `substitutions:` block in
the device YAML before building the firmware:

```yaml
substitutions:
  proflame2_rf_band: "433"
```

If `substitutions:` already exists, add or update the setting inside that block;
do not create a second block. Rebuild and install the firmware for the change
to take effect. To return to the default band, use `"315"` or remove the setting,
then rebuild and install again.

A LilyGO can use only one radio band at a
time, so fireplaces on different bands need separate LilyGO controllers.

## Build And Deploy

After updating the YAML:

1. For the first install, connect the LilyGO by USB to the computer running the
   browser with ESPHome Builder open.
2. In ESPHome Builder, select `Install` for the LilyGO device.
3. For the first install, choose `Plugged into this computer` and follow the
   browser USB prompts.
4. Confirm the ESPHome device appears online in ESPHome Builder.

After the firmware is installed and the LilyGO is online, you should not need
USB for normal firmware updates. For future updates, select `Install` and then
choose `On the network` or `Wireless` to build and deploy using Over-The-Air
(OTA) updates via Wi-Fi.

## Add The ESPHome Device To Home Assistant

Once the LilyGO is online in ESPHome Builder, open **Settings → Devices &
services** in Home Assistant. If the LilyGO appears under **Discovered**,
select **Add** and follow the prompts. If it is already listed under the
ESPHome integration, continue to the fireplace setup.

If Home Assistant did not discover the LilyGO automatically:

1. Open the **ESPHome** integration and select **Add device**. If ESPHome
   is not in your list yet, select **Add Integration** and search for **ESPHome**.
2. For **Host**, enter the `esphome.name` from your device YAML with `.local`
   added. For the `living-room-fireplace` name shown in the
   [example YAML](lilygo_cc1101_builder_yaml.md), enter
   `living-room-fireplace.local`. If that address does not work, use the
   LilyGO's IP address instead.
3. Leave the port unchanged and select **Submit**.

If Home Assistant asks for an encryption key, enter the LilyGO's **API
encryption key** from ESPHome Builder's **Secrets**. In the example, that
entry is `living_room_fireplace_api_key`. Confirm the LilyGO is connected
in Home Assistant before adding the fireplace.

## Add The Fireplace In Home Assistant

After the ESPHome device is available in Home Assistant:

1. Open Settings -> Devices & services -> Proflame 2 Fireplace.
2. Select `Add entry`.
3. Select `Learn from remote (Recommended)`.
4. Enter the fireplace name. This is the name visible in Home Assistant.
5. Enter a **Display short name**, such as `LIVING`, for the LilyGO screen.
6. Select `LilyGO T-Embed CC1101` as the `Controller Type`. This tells the
   Proflame2 integration what kind of controller you are using.
7. Select `Submit`.
8. Select the matching ESPHome device when prompted. This is the device name you
   created earlier in ESPHome, such as `Living-Room-Fireplace`.
9. Start guided learning.
10. Hold the original remote within about 3 feet of the LilyGO controller.
11. Follow the prompts and press the requested buttons on the original remote.
12. Select the fireplace features your installation supports and select **Submit**.
13. Review [Optional settings](add_fireplace_profile.md#optional-settings) and
    select **Submit** to save the fireplace. Then [check that it works](#check-that-it-works).

If you are having trouble learning your remote, you can optionally try the
[rtl_433 Learning ID helper](Using_rtl_433_for_learning.md) for more options.

## Reliable Transmission

Keep the default transmission settings for normal use. If the fireplace
sometimes misses commands from Home Assistant, first try moving the LilyGO
closer to it. If commands are still missed, try **Delayed Retransmission**
in the LilyGO's ESPHome device controls in Home Assistant. It sends the
command again after about two seconds. LilyGO firmware v0.7.2 and earlier did
not save this setting across restarts.

## Using The Original Remote

Wait for a Home Assistant command to finish before using the original remote.
The LilyGO cannot hear the remote while it is sending a command. If
**Delayed Retransmission** is enabled, the same applies when the LilyGO sends
the command again.

Home Assistant and the LilyGO display show the last settings sent or heard.
The fireplace does not report whether it acted on the command, so check the
fireplace itself if something looks wrong.

## Active Listening

Active listening lets the LilyGO controller update Home Assistant when the
original remote changes the fireplace. It is enabled by default for LilyGO.

Important behavior:

- Only the learned fireplace is reported to Home Assistant.
- Transmitting fireplace commands from Home Assistant takes priority over listening.
- You can disable active listening from the Proflame2 options or LilyGO device
  controls if needed.

<a id="validation"></a>

## Check That It Works

1. Use Home Assistant to turn the fireplace on and off. Check that the
   fireplace responds, then try the other controls you enabled.
2. Make a change with the original remote. Check that the fireplace responds
   and that Home Assistant shows the change.
3. Repeat both checks with the LilyGO in the spot where you plan to leave it.

If Proflame2 says that required diagnostic sensors are disabled, open
**Settings → Devices & services → ESPHome**, select the LilyGO, and enable
the sensors named in the message. Wait for the LilyGO to reconnect. You can
then retry the controls without relearning the remote or updating the firmware.

## Advanced Details

Technical implementation notes are in
[LilyGO CC1101 controller developer notes](lilygo_cc1101_controller_dev.md).

Advanced ESPHome source/build details are in
[ESPHome firmware build guide](esphome_firmware_build.md).
