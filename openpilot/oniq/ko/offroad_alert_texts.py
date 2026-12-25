"""Roadmap 0.2: the offroad alert texts (selfdrived/alerts_offroad.json) and the fixed extras put in their "%1", for the catalog.

set_offroad_alert stores the JSON's English text in the alert's param with an "extra" value; the comma four offroad
alerts screen translates both when it reads them (mici/layouts/offroad_alerts.py). update_translations.py reads this
file, so regenerating the catalog keeps these entries. tests/test_ko_catalog.py fails when the JSON or a fixed extra
gains, loses or rewords a text. Extras built from values (a temperature, a USB speed, hours left) stay as they are.
"""
from openpilot.system.ui.lib.multilang import tr_noop

# every "text" in alerts_offroad.json, except one that is only "%1" (its extra is the whole text)
OFFROAD_ALERT_TEXTS = (
  tr_noop("Device overheated. The system is cooling down before starting. Current internal component temperature: %1."),
  tr_noop("Update check needed. Connect to the internet to check for updates. If you don't connect, openpilot won't engage in %1."),
  tr_noop("Connect to the internet. openpilot won't automatically start until it connects to the internet to check for updates."),
  tr_noop("Update failed. Ensure the software is correctly installed. Uninstall and re-install if this error persists, "  # noqa: ISC002
          "or reflash the device at flash.comma.ai."),
  tr_noop("Chestnut detected! Switch to the nightly-chestnut branch to use chestnut-class models."),
  tr_noop("Chestnut model error. Restart the car to retry."),
  tr_noop("Chestnut not detected. Check USB and 12V connections, then restart the car."),
  tr_noop("Chestnut overheated. Ensure good airflow."),
  tr_noop("Chestnut update failed. Check the USB cable."),
  tr_noop("Chestnut USB link is slow. Check the USB cable. The current speed is %1."),
  tr_noop("Device not registered. This device failed to register with comma.ai, so it won't connect or upload to comma.ai "  # noqa: ISC002
          "servers and receives no support. If you purchased it at comma.ai/shop, open a ticket at comma.ai/support."),
  tr_noop("Uploads ignored. Uploads are being ignored due to a potential safety policy violation. Contact comma.ai/support "  # noqa: ISC002
          "if you believe this was made in error."),
  tr_noop("Car not recognized. openpilot was unable to identify your car. It's either unsupported or its ECUs are not recognized. "  # noqa: ISC002
          "Please submit a pull request to add the firmware versions to the proper vehicle. Need help? Join discord.comma.ai."),
  tr_noop("Device mount changed. openpilot detected a change in the device's mounting position. Ensure the device is fully "  # noqa: ISC002
          "seated in the mount and the mount is firmly secured to the windshield."),
  tr_noop("Poor driver visibility. Ensure the device has a clear view of the driver, which can be checked in the device settings. "  # noqa: ISC002
          "Extreme lighting conditions or unconventional mounting positions may also trigger this alert."),
  tr_noop("Drives are not uploaded to comma.ai. For comma connect, turn on 'upload to comma.ai' in the settings."),
  tr_noop("Owner settings not read. Driver monitoring is on. Run the installer on your computer again."),
  tr_noop("Excessive %1 actuation. This was detected on your last drive. Please contact comma.ai/support and share your "  # noqa: ISC002
          "device's Dongle ID for troubleshooting."),
  tr_noop("Finish setup. Pair your device with comma connect to view recent drives and bookmarked routes."),
)

# fixed extras: selfdrived's ExcessiveActuationType values, and the texts chestnut/status.py puts in Offroad_ChestnutPcieUnavailable
EXCESSIVE_ACTUATION_EXTRAS = (
  tr_noop("lateral"),
  tr_noop("longitudinal"),
)
CHESTNUT_PCIE_EXTRAS = (
  tr_noop("Chestnut power restored. Restart the car to retry."),
  tr_noop("Chestnut power disconnected. Check the 12V connection, then restart the car."),
  tr_noop("Chestnut power lost. Check the 12V connection, then restart the car."),
  tr_noop("Chestnut GPU unavailable. Check the GPU is securely seated, then restart the car."),
)
OFFROAD_ALERT_EXTRAS = EXCESSIVE_ACTUATION_EXTRAS + CHESTNUT_PCIE_EXTRAS
