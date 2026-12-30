# Installation

## Via the Marketplace or HACS (recommended)

HACS is built into Home Assistant 2026.11 and newer as the **Marketplace**. If
you installed this integration through HACS, the upgrade to 2026.11 keeps it and
its settings. Connect GitHub in the Marketplace to continue to get updates.

[![Open your Home Assistant instance and open this repository in the Marketplace or HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=alawresz&repository=climate_orchestrator&category=integration)

The button opens the Marketplace on Home Assistant 2026.11 or newer, and HACS on
older versions.

### Marketplace (Home Assistant 2026.11 or newer)

1. Click the button above, or go to **Settings → Marketplace → Add from link**
   and enter `https://github.com/alawresz/climate_orchestrator`. The Marketplace
   needs a GitHub connection to add this repository.
2. Install **Climate Orchestrator**. The first install does not need a restart.
3. **Settings → Devices & Services → Add Integration → "Climate Orchestrator"**.

### HACS (Home Assistant 2026.10 or older)

1. Click the button above, or add the repository manually in HACS →
   **⋮ → Custom repositories**:
   `https://github.com/alawresz/climate_orchestrator`, category **Integration**.
2. Search for **Climate Orchestrator** in HACS, download it, then **fully
   restart** Home Assistant.
3. **Settings → Devices & Services → Add Integration → "Climate Orchestrator"**.

## Manual

1. Copy `custom_components/climate_orchestrator/` into your Home Assistant
   configuration's `custom_components/` directory:

    ```
    <config>/custom_components/climate_orchestrator/
    ```

2. **Fully restart** Home Assistant (a new integration is only discovered on
   startup; "reload" is not enough). On first start HA installs `scipy`.

3. **Settings → Devices & Services → Add Integration → "Climate Orchestrator"**, then
   select your TRVs, ACs, and (optionally) an outdoor sensor, a weather entity,
   and your own whole-home average temperature/humidity sensors — see
   [First setup](first-setup.md) for a walkthrough of every field.

## Changing the configuration later

You can change the selected devices — and every other setup field, including
the advanced TRV name hints — later via the integration's **Configure**
(options) dialog. Each field is explained in
[First setup](first-setup.md).

## Upgrading

Install the new version from **Settings → Updates**, then restart Home
Assistant. To test prereleases, select **Include pre-releases** in the menu of
the integration in the Marketplace, or enable *Show beta versions* in HACS. All
tunables and learned state (MPC models, adaptive values) persist across
restarts, so an upgrade resumes where it left off.

## Removal

1. Go to **Settings → Devices & services → Climate Orchestrator**, open the
   entry's menu (⋮) and choose **Delete**. The integration's persisted learned
   state (MPC models, adaptive values) is cleaned up automatically.
2. Remove the integration from the Marketplace or HACS (or delete
   `custom_components/climate_orchestrator/` for a manual install) and restart
   Home Assistant.
3. Your TRVs and ACs simply stop being orchestrated — they keep their last
   commanded mode and setpoint and return to manual control. The valve limits and
   the calibration of each TRV go back to
   [the values from before](../guides/hardware.md#driving-the-radiators-trv-calibration-modes).
   Make sure that the TRVs are online when you delete the entry. If one is offline,
   the log names the numbers to set by hand.

Next: [First setup](first-setup.md)
