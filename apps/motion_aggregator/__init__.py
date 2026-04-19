"""
Motion Aggregator PyScript App (timestamp-based)

Aggregates multiple sensors (motion, contact, switch) into a single
binary_sensor.* output. Uses absolute expiration timestamps instead of
ticking counters, so state.set() is only called when state or an
expiration actually changes — not every minute.

Config in /config/pyscript/config.yaml:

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

Semantics:
  - Aggregate is ON while any primary sensor is active OR any expiration
    timestamp is in the future.
  - When a primary sensor goes on→off, primary_expires is set to
    max(current, now + increment_mins), capped at now + max_mins.
  - Contacts/switches extend their own expiration on open/close events.
  - Expirations are absolute timestamps, not countdowns. While a sensor
    is active the aggregate is ON via the active check, so expirations
    don't need to "pause" — they just naturally get refreshed when the
    sensor eventually goes inactive.
  - Attributes (primary_expires, secondary_expires, …) are ISO8601 strings.
    Dashboards compute "minutes remaining" as (expires - now).
"""

import traceback
from datetime import datetime, timedelta, timezone

APP_NAME = __name__.split('.')[-1]
registered_triggers = []
app_instances = []


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat() if dt else None


class MotionAggregator:
    def __init__(self, config):
        self.name = config.get('name')
        self.output = config.get('output')

        if not self.name:
            raise ValueError("motion_aggregator: 'name' is required")
        if not self.output:
            raise ValueError(f"motion_aggregator[{self.name}]: 'output' is required")
        if not self.output.startswith('binary_sensor.'):
            raise ValueError(
                f"motion_aggregator[{self.name}]: 'output' must be a binary_sensor.*"
            )

        # Absolute expiration timestamps (datetime or None)
        self.primary_expires = None
        self.secondary_expires = None
        self.contact_expires = None
        self.switch_expires = None

        # Dedup: last published state value and fingerprint of expirations
        self._last_state = None
        self._last_fp = None

        self.primary = self._parse_motion(config.get('primary') or {})
        self.secondary = self._parse_motion(config.get('secondary') or {})
        self.contacts = self._parse_contact(config.get('contacts') or {})
        self.switches = self._parse_switch(config.get('switches') or {})

        log.info(f"motion_aggregator[{self.name}]: init -> {self.output}")
        self._register_triggers()
        self._publish(force=True)

    @staticmethod
    def _parse_motion(section):
        return {
            'sensors': list(section.get('sensors') or []),
            'increment_mins': int(section.get('increment_mins', 0)),
            'max_mins': int(section.get('max_mins', 30)),
        }

    @staticmethod
    def _parse_contact(section):
        return {
            'sensors': list(section.get('sensors') or []),
            'open_increment_mins': int(section.get('open_increment_mins', 0)),
            'close_increment_mins': int(section.get('close_increment_mins', 0)),
            'max_mins': int(section.get('max_mins', 30)),
        }

    @staticmethod
    def _parse_switch(section):
        return {
            'sensors': list(section.get('sensors') or []),
            'on_increment_mins': int(section.get('on_increment_mins', 0)),
            'off_increment_mins': int(section.get('off_increment_mins', 0)),
            'max_mins': int(section.get('max_mins', 30)),
        }

    def _log(self, msg):
        log.info(f"motion_aggregator[{self.name}]: {msg}")

    @staticmethod
    def _extend(current, incr_mins, max_mins):
        """Return new expiration: at least now+incr_mins, never earlier than
        current, capped at now+max_mins (if max_mins>0)."""
        now = _now()
        proposed = now + timedelta(minutes=incr_mins)
        if current and current > proposed:
            proposed = current
        if max_mins > 0:
            cap = now + timedelta(minutes=max_mins)
            if proposed > cap:
                proposed = cap
        return proposed

    def _register_triggers(self):
        # Primary — any state change may affect aggregate (via active-check)
        for sensor_id in self.primary['sensors']:
            @state_trigger(sensor_id)
            def _primary(value=None, old_value=None, var_name=None, **kwargs):
                incr = self.primary['increment_mins']
                if value == 'off' and old_value == 'on' and incr > 0:
                    new_exp = self._extend(self.primary_expires, incr, self.primary['max_mins'])
                    self.primary_expires = new_exp
                    self._log(f"primary {var_name} off, primary_expires={_iso(new_exp)}")
                # Active/inactive transitions affect _compute_state via _any_active
                self._publish()
            registered_triggers.append(_primary)

        # Secondary — only publishes when increment adds time
        for sensor_id in self.secondary['sensors']:
            @state_trigger(sensor_id)
            def _secondary(value=None, old_value=None, var_name=None, **kwargs):
                incr = self.secondary['increment_mins']
                if value == 'off' and old_value == 'on' and incr > 0:
                    new_exp = self._extend(self.secondary_expires, incr, self.secondary['max_mins'])
                    self.secondary_expires = new_exp
                    self._log(f"secondary {var_name} off, secondary_expires={_iso(new_exp)}")
                    self._publish()
            registered_triggers.append(_secondary)

        # Contacts — on=open, off=closed
        for sensor_id in self.contacts['sensors']:
            @state_trigger(sensor_id)
            def _contact(value=None, old_value=None, var_name=None, **kwargs):
                incr = 0
                label = None
                if value == 'on' and old_value == 'off':
                    incr = self.contacts['open_increment_mins']
                    label = 'opened'
                elif value == 'off' and old_value == 'on':
                    incr = self.contacts['close_increment_mins']
                    label = 'closed'
                if incr > 0:
                    new_exp = self._extend(self.contact_expires, incr, self.contacts['max_mins'])
                    self.contact_expires = new_exp
                    self._log(f"contact {var_name} {label}, contact_expires={_iso(new_exp)}")
                    self._publish()
            registered_triggers.append(_contact)

        # Switches
        for sensor_id in self.switches['sensors']:
            @state_trigger(sensor_id)
            def _switch(value=None, old_value=None, var_name=None, **kwargs):
                incr = 0
                if value == 'on' and old_value == 'off':
                    incr = self.switches['on_increment_mins']
                elif value == 'off' and old_value == 'on':
                    incr = self.switches['off_increment_mins']
                if incr > 0:
                    new_exp = self._extend(self.switch_expires, incr, self.switches['max_mins'])
                    self.switch_expires = new_exp
                    self._log(f"switch {var_name} {value}, switch_expires={_iso(new_exp)}")
                    self._publish()
            registered_triggers.append(_switch)

    def _any_active(self, sensors):
        for s in sensors:
            if state.get(s) == 'on':
                return True
        return False

    def _expire_stale(self):
        """Clear any expiration that's in the past."""
        now = _now()
        if self.primary_expires and self.primary_expires <= now:
            self.primary_expires = None
        if self.secondary_expires and self.secondary_expires <= now:
            self.secondary_expires = None
        if self.contact_expires and self.contact_expires <= now:
            self.contact_expires = None
        if self.switch_expires and self.switch_expires <= now:
            self.switch_expires = None

    def _compute_state(self):
        # ON if any primary sensor is currently active
        if self._any_active(self.primary['sensors']):
            return 'on'
        # ON if any expiration is in the future (stale ones already cleared)
        if (self.primary_expires or self.secondary_expires or
                self.contact_expires or self.switch_expires):
            return 'on'
        return 'off'

    def _fingerprint(self):
        return (
            _iso(self.primary_expires),
            _iso(self.secondary_expires),
            _iso(self.contact_expires),
            _iso(self.switch_expires),
        )

    def _status_string(self):
        now = _now()
        parts = []
        for label, exp in (
            ('Primary', self.primary_expires),
            ('Secondary', self.secondary_expires),
            ('Contact', self.contact_expires),
            ('Switch', self.switch_expires),
        ):
            if exp and exp > now:
                mins = int((exp - now).total_seconds() / 60 + 0.5)
                parts.append(f"{label} ~{mins}m")
        return ' '.join(parts)

    def _publish(self, force=False):
        """Write state.set() only if state value OR any expiration changed."""
        self._expire_stale()
        new_state = self._compute_state()
        new_fp = self._fingerprint()
        if not force and new_state == self._last_state and new_fp == self._last_fp:
            return  # Nothing changed — skip to avoid event spam
        self._last_state = new_state
        self._last_fp = new_fp

        attrs = {
            'friendly_name': self.name,
            'device_class': 'occupancy',
            'status': self._status_string() or 'Inactive',
            'primary_expires': new_fp[0],
            'secondary_expires': new_fp[1],
            'contact_expires': new_fp[2],
            'switch_expires': new_fp[3],
        }
        state.set(self.output, new_state, new_attributes=attrs)

    def tick(self):
        """Called once per minute — detects expiration -> state flip."""
        self._publish()


@time_trigger("startup")
def load_apps():
    log.info(f"{APP_NAME}: startup")
    if "apps" not in pyscript.config or APP_NAME not in pyscript.config["apps"]:
        log.info(f"{APP_NAME}: no config found")
        return

    for cfg in pyscript.config["apps"][APP_NAME]:
        try:
            app_instances.append(MotionAggregator(cfg))
        except Exception as e:
            log.error(
                f"{APP_NAME}: failed to load {cfg.get('name', '?')}: {e}\n"
                f"{traceback.format_exc()}"
            )

    log.info(f"{APP_NAME}: loaded {len(app_instances)} instance(s)")


@time_trigger("cron(* * * * *)")
def tick_all():
    for instance in app_instances:
        try:
            instance.tick()
        except Exception as e:
            log.error(f"{APP_NAME}: tick error for {instance.name}: {e}")
