# ha-motion-aggregator

A [PyScript](https://github.com/custom-components/pyscript) app for Home Assistant that aggregates multiple sensors — motion, contact, switches, media players — into a single `binary_sensor.*` occupancy output.

Inspired by Hubitat's [Rooms Manager](https://github.com/bangali/rooms-manager) concept: a room is "occupied" if any *primary* sensor is active, or if time hasn't yet expired from a *secondary* trigger (a door opening, the TV turning on, a pressure mat going off, etc.).

## Why

Raw motion sensors are too twitchy to drive lighting directly. Template binary sensors with `delay_off` work for one sensor, but fall apart when you want to combine categories of evidence:

- **Primary** sensors that, while active, hold the room occupied (motion, bed presence)
- **Secondary** motion that contributes *only* a grace period on deactivation
- **Contacts** (doors, cabinets) that extend occupancy briefly when opened or closed
- **Switches / media players** that hold the room occupied while something is on

This app does that aggregation in one place with absolute-expiration semantics, writes the output to a single `binary_sensor.*` with `device_class: occupancy`, and only calls `state.set()` when the aggregate state or an expiration actually changes — no per-minute event spam.

## Install

1. Install [PyScript](https://github.com/custom-components/pyscript) (HACS or manual).
2. Copy `apps/motion_aggregator/` into `/config/pyscript/apps/motion_aggregator/`.
3. Add your app config to `/config/pyscript/config.yaml` (or wherever you include it). See below.
4. Call `pyscript.reload` (service) or restart Home Assistant.

## Configuration

```yaml
apps:
  motion_aggregator:
    - name: Master Occupancy
      output: binary_sensor.master_occupancy
      primary:
        sensors:
          - binary_sensor.master_motion_occupancy
          - binary_sensor.master_bed_presence
        increment_mins: 5
        max_mins: 30
      switches:
        sensors:
          - media_player.master_tv_television
        on_increment_mins: 15
        off_increment_mins: 0
        max_mins: 30
      contacts:
        sensors:
          - binary_sensor.master_door_contact
        open_increment_mins: 5
        close_increment_mins: 0
        max_mins: 15

    - name: Kitchen Occupancy
      output: binary_sensor.kitchen_occupancy
      primary:
        sensors:
          - binary_sensor.kitchen_motion_occupancy
          - binary_sensor.kitchen_sink_motion_occupancy
        increment_mins: 5
        max_mins: 15
      contacts:
        sensors:
          - binary_sensor.fridge_door_contact
        open_increment_mins: 3
        close_increment_mins: 0
        max_mins: 15
```

### Sections

Every section is optional — omit any you don't need.

| Section | Triggers a bump on | Relevant options |
| --- | --- | --- |
| `primary` | `on → off` | `increment_mins`, `max_mins` |
| `secondary` | `on → off` | `increment_mins`, `max_mins` |
| `contacts` | `off → on` (open) **and** `on → off` (close) | `open_increment_mins`, `close_increment_mins`, `max_mins` |
| `switches` | `off → on` **and** `on → off` | `on_increment_mins`, `off_increment_mins`, `max_mins` |

### Semantics

- The aggregate is `on` while **any primary sensor is `on`** OR **any expiration timestamp is in the future**.
- On a trigger event, the section's expiration is bumped to `max(current, now + increment_mins)`, capped at `now + max_mins`.
- Expirations are **absolute timestamps**, not countdowns. Nothing ticks. The cron task only flips the state to `off` once expirations pass.
- `primary.increment_mins = 0` means "the room is only occupied while a primary sensor is actively on" — no grace period.

### Attributes

The output `binary_sensor.*` publishes:

| Attribute | Purpose |
| --- | --- |
| `primary_expires` / `secondary_expires` / `contact_expires` / `switch_expires` | ISO8601 timestamps; `null` if not set |
| `status` | Human-readable remaining time, e.g. `Primary ~5m Switch ~14m` |
| `device_class` | Always `occupancy` |

Dashboards can compute remaining time from the timestamps, no polling of the aggregator needed.

## Example use in an automation

The output binary sensor is indistinguishable from a regular occupancy sensor, so it drops straight into e.g. [Blackshome's sensor-light blueprint](https://community.home-assistant.io/t/sensor-light-switch-activated-by-motion-door-sensors/558791) as the motion input.

## License

MIT — see [LICENSE](LICENSE).
