"""
samsung-local-8888 — Samsung port 8888 HTTPS appliance MQTT bridge.
Currently supports: DM9900M FlexDry dual-drum dryer (Notus).
Polls both drums, caches last known state, publishes to Mosquitto,
handles writes via MQTT command topics, HA MQTT auto-discovery.

Polling tiers:
  - Sleeping (no response): back off to 60s, publish availability=offline
  - Idle (state=Ready): poll every 30s
  - Active (state=Run/Cooling): poll every 5s
  - Finished (state=Finish): poll every 5s until cleared, then idle
"""
import json
import logging
import os
import ssl
import time
import threading
import requests
import paho.mqtt.client as mqtt

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s %(message)s',
)
log = logging.getLogger('samsung-local-8888')

# ── Config from environment ──────────────────────────────────────────────────
DRYER_IP        = os.environ['DRYER_IP']
DRYER_PORT      = int(os.environ.get('DRYER_PORT', 8888))
BEARER_TOKEN    = os.environ['BEARER_TOKEN']
CERT_PATH       = os.environ['CERT_PATH']
MQTT_BROKER     = os.environ['MQTT_BROKER']
MQTT_PORT       = int(os.environ.get('MQTT_PORT', 1883))
MQTT_USER       = os.environ.get('MQTT_USER', '')
MQTT_PASS       = os.environ.get('MQTT_PASS', '')
HA_PREFIX       = os.environ.get('HA_DISCOVERY_PREFIX', 'homeassistant')
FRONT_TOPIC     = os.environ.get('FRONT_TOPIC', 'samsung_8888/notus_front')
TOP_TOPIC       = os.environ.get('TOP_TOPIC', 'samsung_8888/notus_top')
FRONT_NAME      = os.environ.get('FRONT_NAME', 'Notus Front')
TOP_NAME        = os.environ.get('TOP_NAME', 'Notus Top')

# ── Polling intervals (seconds) ──────────────────────────────────────────────
POLL_IDLE       = 30
POLL_ACTIVE     = 5
POLL_SLEEP      = 60

# ── HTTP session with Samsung cert ───────────────────────────────────────────
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
# Suppress Samsung nginx 1.2.7 malformed X-API-Version header warnings
import logging
logging.getLogger('urllib3.connection').setLevel(logging.ERROR)

# Samsung cert is SHA-1 signed — need SECLEVEL=0 to allow weak ciphers
import ssl
_ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
_ssl_ctx.check_hostname = False
_ssl_ctx.verify_mode = ssl.CERT_NONE
_ssl_ctx.set_ciphers('DEFAULT:@SECLEVEL=0')
_ssl_ctx.load_cert_chain(certfile=CERT_PATH)

from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context

class SamsungAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        ctx = create_urllib3_context(ciphers='DEFAULT:@SECLEVEL=0')
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        ctx.load_cert_chain(certfile=CERT_PATH)
        kwargs['ssl_context'] = ctx
        super().init_poolmanager(*args, **kwargs)

session = requests.Session()
session.verify = False
session.mount('https://', SamsungAdapter())

def dryer_get(path):
    url = f'https://{DRYER_IP}:{DRYER_PORT}{path}'
    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {BEARER_TOKEN}',
    }
    resp = session.get(url, headers=headers, verify=False, timeout=8)
    resp.raise_for_status()
    return resp.json()

def dryer_put(path, body):
    url = f'https://{DRYER_IP}:{DRYER_PORT}{path}'
    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {BEARER_TOKEN}',
    }
    resp = session.put(url, headers=headers, json=body, verify=False, timeout=8)
    return resp.status_code

# ── MQTT client ───────────────────────────────────────────────────────────────
mqttc = mqtt.Client(client_id='samsung-local-8888', protocol=mqtt.MQTTv5)
if MQTT_USER:
    mqttc.username_pw_set(MQTT_USER, MQTT_PASS)

def publish(topic, payload, retain=False):
    mqttc.publish(
        topic,
        json.dumps(payload) if isinstance(payload, dict) else payload,
        retain=retain,
        qos=1,
    )

# ── HA discovery ──────────────────────────────────────────────────────────────
def discovery_configs(device_id, topic, name, is_front):
    device = {
        'identifiers': [f'samsung_8888_notus_{device_id}'],
        'name': name,
        'manufacturer': 'Samsung Electronics',
        'model': 'DM9900M FlexDry',
        'via_device': 'samsung_local_8888',
    }
    avail = [{'topic': f'{topic}/availability'}]
    configs = []

    def sensor(uid, fname, val_tpl, unit=None, icon=None, dev_class=None, entity_cat=None):
        c = {
            'unique_id': f'samsung_8888_notus_{device_id}_{uid}',
            'name': fname,
            'state_topic': f'{topic}/state',
            'value_template': val_tpl,
            'availability': avail,
            'device': device,
        }
        if unit: c['unit_of_measurement'] = unit
        if icon: c['icon'] = icon
        if dev_class: c['device_class'] = dev_class
        if entity_cat: c['entity_category'] = entity_cat
        disc_topic = f'{HA_PREFIX}/sensor/samsung_8888_notus_{device_id}_{uid}/config'
        configs.append((disc_topic, c))

    def binary_sensor(uid, fname, val_tpl, dev_class=None, entity_cat=None):
        c = {
            'unique_id': f'samsung_8888_notus_{device_id}_{uid}',
            'name': fname,
            'state_topic': f'{topic}/state',
            'value_template': val_tpl,
            'payload_on': 'True',
            'payload_off': 'False',
            'availability': avail,
            'device': device,
        }
        if dev_class: c['device_class'] = dev_class
        if entity_cat: c['entity_category'] = entity_cat
        disc_topic = f'{HA_PREFIX}/binary_sensor/samsung_8888_notus_{device_id}_{uid}/config'
        configs.append((disc_topic, c))

    def button(uid, fname, cmd, icon=None):
        c = {
            'unique_id': f'samsung_8888_notus_{device_id}_{uid}',
            'name': fname,
            'command_topic': f'{topic}/cmd/{cmd}',
            'payload_press': 'PRESS',
            'availability': avail,
            'device': device,
        }
        if icon: c['icon'] = icon
        disc_topic = f'{HA_PREFIX}/button/samsung_8888_notus_{device_id}_{uid}/config'
        configs.append((disc_topic, c))

    def select_entity(uid, fname, cmd, options, val_tpl, icon=None):
        c = {
            'unique_id': f'samsung_8888_notus_{device_id}_{uid}',
            'name': fname,
            'state_topic': f'{topic}/state',
            'value_template': val_tpl,
            'command_topic': f'{topic}/cmd/{cmd}',
            'options': options,
            'availability': avail,
            'device': device,
        }
        if icon: c['icon'] = icon
        disc_topic = f'{HA_PREFIX}/select/samsung_8888_notus_{device_id}_{uid}/config'
        configs.append((disc_topic, c))

    def switch(uid, fname, val_tpl, icon=None):
        c = {
            'unique_id': f'samsung_8888_notus_{device_id}_{uid}',
            'name': fname,
            'state_topic': f'{topic}/state',
            'value_template': val_tpl,
            'command_topic': f'{topic}/cmd/switch_{uid}',
            'payload_on': 'On',
            'payload_off': 'Off',
            'state_on': 'True',
            'state_off': 'False',
            'availability': avail,
            'device': device,
        }
        if icon: c['icon'] = icon
        disc_topic = f'{HA_PREFIX}/switch/samsung_8888_notus_{device_id}_{uid}/config'
        configs.append((disc_topic, c))

    # ── Sensors (both drums) ──────────────────────────────────────────────────
    sensor('state',     f'{name} State',      "{{ value_json.state }}",              icon='mdi:tumble-dryer')
    sensor('progress',  f'{name} Progress',   "{{ value_json.progress }}",           icon='mdi:progress-clock')
    sensor('pct',       f'{name} Progress %', "{{ value_json.progressPercentage }}", unit='%')
    sensor('remaining', f'{name} Remaining',  "{{ value_json.remainingTime }}",      icon='mdi:timer-outline')
    sensor('status',    f'{name} Status',     "{{ value_json.bridge_status }}",      icon='mdi:information-outline', entity_cat='diagnostic')

    binary_sensor('reachable',    f'{name} Reachable',       "{{ value_json.reachable }}",            entity_cat='diagnostic')
    binary_sensor('remote_ctrl',  f'{name} Remote Control',  "{{ value_json.remoteControlEnabled }}", entity_cat='diagnostic')

    sensor('energy_kwh', f'{name} Energy Total', "{{ value_json.energy_total_kwh }}",
           unit='kWh', icon='mdi:lightning-bolt', dev_class='energy', entity_cat='diagnostic')
    sensor('power_w',    f'{name} Power',         "{{ value_json.power_w }}",
           unit='W', icon='mdi:lightning-bolt', dev_class='power')
    sensor('course',     f'{name} Course Code',   "{{ value_json.course_code }}",
           icon='mdi:washing-machine', entity_cat='diagnostic')

    # ── Sensors (both drums) ──────────────────────────────────────────────────
    sensor('kids_lock',  f'{name} Kids Lock',  "{{ value_json.kidsLock }}",       icon='mdi:lock',        entity_cat='diagnostic')
    sensor('diagnosis',  f'{name} Diagnosis',  "{{ value_json.diagnosisStart }}", icon='mdi:stethoscope', entity_cat='diagnostic')

    # ── Buttons (both drums) ──────────────────────────────────────────────────
    button('start', f'{name} Start', 'start', icon='mdi:play')
    button('stop',  f'{name} Stop',  'stop',  icon='mdi:stop')

    # ── Front drum only ───────────────────────────────────────────────────────
    if is_front:
        sensor('dry_level',  f'{name} Dry Level',         "{{ value_json.dryLevel }}",         icon='mdi:thermometer')
        sensor('dry_time',   f'{name} Dry Time',          "{{ value_json.dryTime }}",          icon='mdi:timer')
        sensor('water_temp', f'{name} Dry Temperature', "{{ value_json.waterTemperature }}", icon='mdi:thermometer')

        switch('wrinkle', f'{name} Wrinkle Prevent',
               "{{ value_json.wrinklePrevent == 'On' }}", icon='mdi:iron')

        select_entity('set_dry_level', f'{name} Set Dry Level', 'dry_level',
                      ['None', 'Damp', 'Less', 'Normal', 'More', 'Very'],
                      "{{ value_json.dryLevel }}", icon='mdi:thermometer')

        select_entity('set_dry_time', f'{name} Set Dry Time', 'dry_time',
                      ['00:00:00', '00:20:00', '00:30:00', '00:40:00', '00:50:00', '01:00:00'],
                      "{{ value_json.dryTime }}", icon='mdi:timer-plus')

        select_entity('set_water_temp', f'{name} Set Dry Temperature', 'water_temp',
                      ['None', 'ExtraLow', 'Low', 'MediumLow', 'Medium', 'High'],
                      "{{ value_json.waterTemperature }}", icon='mdi:thermometer')

    return configs

# ── Drum bridge ───────────────────────────────────────────────────────────────
class DrumBridge:
    def __init__(self, device_id, topic, name, is_front):
        self.device_id = device_id
        self.topic     = topic
        self.name      = name
        self.is_front  = is_front
        self.cache     = {}
        self.reachable = False
        self.lock      = threading.Lock()

    def poll_interval(self):
        if not self.reachable:
            return POLL_SLEEP
        state = self.cache.get('state', 'Ready')
        if state in ('Run', 'Cooling', 'Finish'):
            return POLL_ACTIVE
        return POLL_IDLE

    def fetch(self):
        try:
            data   = dryer_get(f'/devices/{self.device_id}')
            device = data['Device']
            op     = device.get('Operation', {})
            washer = device.get('Washer', {})
            diag   = device.get('Diagnosis', {})
            cfg    = {}
            try:
                cfg = dryer_get(f'/devices/{self.device_id}/configuration').get('Configuration', {})
            except Exception:
                pass

            # Parse Mode options
            mode_opts = device.get('Mode', {}).get('options', [])
            energy_raw = next((o for o in mode_opts if o.startswith('EnergyKW_')), None)
            course_raw = next((o for o in mode_opts if o.startswith('Course_')), None)
            energy_kwh = round(int(energy_raw.split('_')[1]) / 10.0, 1) if energy_raw else None
            course_code = course_raw.split('_')[1] if course_raw else None

            # Calculate power from energy delta
            now = time.time()
            power_w = None
            with self.lock:
                prev_energy = self.cache.get('energy_total_kwh')
                prev_time   = self.cache.get('_last_energy_time')
            if prev_energy is not None and energy_kwh is not None and prev_time is not None:
                dt_h = (now - prev_time) / 3600.0
                if dt_h > 0:
                    delta_kwh = energy_kwh - prev_energy
                    power_w = round(delta_kwh / dt_h * 1000, 1) if delta_kwh >= 0 else 0

            state = {
                'state':                op.get('state', 'Ready'),
                'progress':             op.get('progress', 'None'),
                'progressPercentage':   op.get('progressPercentage', 0),
                'remainingTime':        op.get('remainingTime', '00:00:00'),
                'power':                op.get('power', 'Off'),
                'kidsLock':             op.get('kidsLock', 'Ready'),
                'dryLevel':             washer.get('dryLevel', 'Normal'),
                'dryTime':              washer.get('dryTime', '00:00:00'),
                'waterTemperature':     washer.get('waterTemperature', 'Medium'),
                'wrinklePrevent':       washer.get('wrinklePrevent', 'Off'),
                'diagnosisStart':       diag.get('diagnosisStart', 'Ready'),
                'remoteControlEnabled': str(cfg.get('remoteControlEnabled', False)),
                'energy_total_kwh':     energy_kwh,
                'power_w':              power_w,
                'course_code':          course_code,
                '_last_energy_time':    now,
                'reachable':            'True',
                'bridge_status':        'Online',
                'last_seen':            time.strftime('%Y-%m-%dT%H:%M:%S'),
            }
            with self.lock:
                self.cache = state
                self.reachable = True
            publish(f'{self.topic}/state', state, retain=True)
            publish(f'{self.topic}/availability', 'online', retain=True)
            log.info(f'{self.name}: state={state["state"]} progress={state["progress"]} remaining={state["remainingTime"]}')

        except Exception as e:
            log.warning(f'{self.name}: unreachable — {e}')
            with self.lock:
                self.reachable = False
                if self.cache:
                    stale = dict(self.cache)
                    stale['reachable']     = 'False'
                    stale['bridge_status'] = 'Sleeping — last seen ' + self.cache.get('last_seen', 'unknown')
                    publish(f'{self.topic}/state', stale, retain=True)
            publish(f'{self.topic}/availability', 'offline', retain=True)

    def handle_cmd(self, suffix, payload):
        log.info(f'{self.name}: cmd {suffix} = {payload}')
        try:
            if suffix == 'start':
                dryer_put(f'/devices/{self.device_id}/operation', {'Operation': {'state': 'Run'}})
            elif suffix == 'stop':
                dryer_put(f'/devices/{self.device_id}/operation', {'Operation': {'state': 'Ready'}})
            elif suffix == 'dry_level':
                dryer_put(f'/devices/{self.device_id}/washer', {'Washer': {'dryLevel': payload}})
            elif suffix == 'dry_time':
                dryer_put(f'/devices/{self.device_id}/washer', {'Washer': {'dryTime': payload}})
            elif suffix == 'water_temp':
                dryer_put(f'/devices/{self.device_id}/washer', {'Washer': {'waterTemperature': payload}})
            elif suffix == 'switch_wrinkle':
                dryer_put(f'/devices/{self.device_id}/washer', {'Washer': {'wrinklePrevent': payload}})
            time.sleep(1)
            self.fetch()
        except Exception as e:
            log.error(f'{self.name}: cmd failed — {e}')

    def run(self):
        while True:
            self.fetch()
            time.sleep(self.poll_interval())

# ── MQTT callbacks ────────────────────────────────────────────────────────────
bridges = {}

def on_connect(client, userdata, flags, rc, props=None):
    log.info(f'MQTT connected → {MQTT_BROKER}:{MQTT_PORT}')
    for topic in bridges:
        client.subscribe(f'{topic}/cmd/#', qos=1)
        log.info(f'  subscribed {topic}/cmd/#')
    for bridge in bridges.values():
        cfgs = discovery_configs(bridge.device_id, bridge.topic, bridge.name, bridge.is_front)
        for disc_topic, payload in cfgs:
            publish(disc_topic, payload, retain=True)

def on_message(client, userdata, msg):
    topic   = msg.topic
    payload = msg.payload.decode('utf-8').strip()
    for t, bridge in bridges.items():
        prefix = f'{t}/cmd/'
        if topic.startswith(prefix):
            bridge.handle_cmd(topic[len(prefix):], payload)
            return

mqttc.on_connect = on_connect
mqttc.on_message = on_message

# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    front = DrumBridge(0, FRONT_TOPIC, FRONT_NAME, is_front=True)
    top   = DrumBridge(1, TOP_TOPIC,   TOP_NAME,   is_front=False)

    bridges[FRONT_TOPIC] = front
    bridges[TOP_TOPIC]   = top

    mqttc.will_set(f'{FRONT_TOPIC}/availability', 'offline', retain=True, qos=1)
    mqttc.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
    mqttc.loop_start()

    time.sleep(2)

    threading.Thread(target=front.run, daemon=True, name='notus-front').start()
    threading.Thread(target=top.run,   daemon=True, name='notus-top').start()

    log.info('samsung-local-8888 bridge running')
    while True:
        time.sleep(60)

if __name__ == '__main__':
    main()
