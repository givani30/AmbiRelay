# AmbiRelay

AmbiRelay is a Home Assistant custom integration that carries a Philips TV's Ambilight colors to selected RGB lights around the room. It reads the TV feed from Home Assistant's paired Philips TV (`philips_js`) integration.

![Room Sync controls](docs/images/room-sync.png)

![Room layout controls](docs/images/room-layout.png)

Screenshots use a sample Home Assistant state and illustrative light names.

## Features

- Follow the TV with Movie, Game, Chill, or custom response presets.
- Place lights around the room and choose spatial or TV-edge color sources.
- Preview a five-second lighting sequence and restore the lights' previous state.
- Choose Standard, ZHA Fast, or experimental ZHA Streaming transport.
- Inspect live transport diagnostics and download integration diagnostics.

## Requirements

- Home Assistant with the Philips TV (`philips_js`), `http`, and `light` integrations.
- A configured Philips TV and RGB-capable lights.

## Installation

### Manual

1. Copy `custom_components/ambilight_room_sync` into `<HA_CONFIG>/custom_components/`.
2. Restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration** and select **AmbiRelay**.
4. Choose the paired Philips TV and the lights to control.
5. Add `/ambilight-room-sync/card.js` as a JavaScript module in Dashboard Resources.
6. Import [`docs/dashboard.json`](docs/dashboard.json) in a dashboard's raw configuration editor, or add its card to an existing dashboard.

The dashboard entities and card URL retain their established IDs for existing installations. Sync starts off after a Home Assistant restart.

### HACS

This repository includes HACS integration metadata. Add it in HACS as a **Custom repository** with category **Integration**, install AmbiRelay, then follow steps 2–6 above.

## Use

Turn **Room sync** on to follow the TV. Select a preset and adjust its response controls as needed. **Spatial (use room layout)** blends the room average with nearby TV edges; set lamp positions and individual color-source overrides in **Room layout**. Use **Try for 5 seconds** to preview a repeatable lighting sequence.

Use **Configure** to change selected lights and whether sync can turn on lights that were initially off. Select a group or its individual lights, rather than both, to avoid overlapping control.

See [`services.yaml`](custom_components/ambilight_room_sync/services.yaml) for the available services. The README and [dashboard configuration](docs/dashboard.json) are the public usage references; local deployment notes are maintained outside this repository.

## License

[MIT](LICENSE)
