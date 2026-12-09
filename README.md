# Adax (responsive)

A drop-in replacement for Home Assistant's built-in [Adax](https://www.home-assistant.io/integrations/adax) integration that makes cloud-connected heaters respond quickly.

## Why

The built-in integration uses a library that allows itself one request to the Adax cloud every 30 seconds. The regular poll uses that slot, so changing a heater could wait up to 30 seconds, and a new target temperature didn't show until the next poll a minute later. Adax's API doesn't enforce that limit.

## What's different

On the cloud connection:

- Changes show in Home Assistant straight away and reach Adax within about a second.
- Quick changes (tapping + three times) are sent as one request.
- A poll that still shows the old value right after a change doesn't undo it on screen.
- If Adax rejects a change, the action fails and the heater shows what Adax reports.
- Rooms are polled every 30 seconds instead of 60.
- Changing the target temperature doesn't switch a heater that's off on.
- Turning a heater on goes back to its last target instead of 5 °C (Adax reports 0 while off).
- If Adax stops accepting the API password, Home Assistant asks for a new one.

The local (Bluetooth-configured) connection and the sensors are unchanged from Home Assistant 2026.12.

It uses the same domain (`adax`), so it takes over existing Adax config entries: entity IDs, devices and history stay as they are.

## Install

1. In HACS, add this repository as a custom repository (type: Integration) and download it.
2. Restart Home Assistant.

To go back to the built-in integration, remove it in HACS and restart.

## Requirements

Home Assistant 2026.10 or newer.

## Development

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy custom_components
```

## Licence

Based on Home Assistant's Adax integration, © Home Assistant contributors, Apache License 2.0. Changes are described above. This project is under the same licence; see [LICENSE](LICENSE).
