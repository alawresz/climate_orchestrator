# Installation

## Via the Marketplace (recommended)

You need Home Assistant 2026.11 or newer, which has HACS built in as the **Marketplace**. If
you installed this integration through HACS, the upgrade to 2026.11 keeps it and
its settings. Connect GitHub in the Marketplace to continue to get updates.

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=alawresz&repository=climate_orchestrator&category=integration)

1. Click the button above, or go to **Settings → Marketplace → Add from link**
   and enter `https://github.com/alawresz/climate_orchestrator`. The Marketplace
   needs a GitHub connection to add this repository.
2. Install **Climate Orchestrator**. The first install does not need a restart.
3. **Settings → Devices & Services → Add Integration → "Climate Orchestrator"**.

## Manual

1. Copy `custom_components/climate_orchestrator/` into your Home Assistant
   configuration's `custom_components/` directory:

    ```
    <config>/custom_components/climate_orchestrator/
    ```

2. **Fully restart** Home Assistant (a new integration is only discovered on
   startup, so a reload is not enough). At the first start, Home Assistant installs
   `scipy`.

3. **Settings → Devices & Services → Add Integration → "Climate Orchestrator"**. For
   each field in the form, see [First setup](first-setup.md).

## Changing the configuration later

Open **Configure** on the integration to change the selected devices or any other
setup field. See [First setup](first-setup.md).

## Upgrading

Install the new version from **Settings → Updates**, then restart Home
Assistant. To test prereleases, select **Include pre-releases** in the menu of
the integration in the Marketplace. An upgrade keeps your settings and the learned state
(MPC models and adaptive values).

## Removal

1. Go to **Settings → Devices & services → Climate Orchestrator**, open the
   entry's menu (⋮) and choose **Delete**. This also deletes the learned state.
2. Remove the integration from the Marketplace (or delete
   `custom_components/climate_orchestrator/` for a manual install) and restart
   Home Assistant.
3. Your TRVs and ACs keep their last mode and setpoint, and you control them by hand
   again. The valve limits and
   the calibration of each TRV go back to
   [the values from before](../guides/hardware.md#driving-the-radiators-trv-calibration-modes).
   Make sure that the TRVs are online when you delete the entry. If one is offline,
   the log names the numbers to set by hand.
