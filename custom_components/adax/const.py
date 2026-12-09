"""Constants for the Adax integration."""

import datetime as dt
from typing import Final

ACCOUNT_ID: Final = "account_id"
CLOUD = "Cloud"
CONNECTION_TYPE = "connection_type"
DOMAIN: Final = "adax"
LOCAL = "Local"
WIFI_SSID = "wifi_ssid"
WIFI_PSWD = "wifi_pswd"

SCAN_INTERVAL = dt.timedelta(seconds=60)

# Cloud: reads are cheap and Adax doesn't limit them, so poll more often than
# the built-in integration, and send changes almost straight away.
CLOUD_SCAN_INTERVAL = dt.timedelta(seconds=30)
WRITE_DELAY = 1.0  # seconds to gather quick taps into one request
CONFIRM_WINDOW = 90.0  # seconds to trust a sent change over a stale poll
DEFAULT_TARGET = 20  # °C when turning on a heater with no known target
