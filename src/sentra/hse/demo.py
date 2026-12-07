"""SYNTHETIC demonstration data: 2 sites, 20 workers, their HSE logs and a wellness board.

The board is built by the real processing steps (`pipeline.baselines`, `pipeline.flags`, `board.payload`) from
generated daily values that use only fields our devices return: Fitbit (sleep, stages, resting HR, HRV,
sleeping HR, breathing rate, skin temperature, steps, wear) and WHOOP (sleep, stages, resting HR, HRV,
breathing rate, skin temperature, recovery, strain, SpO2; no steps or sleeping HR). Some days are missing, as
in real data. Wearable codes are d01–d20 so they can never be mistaken for real participants (p01 …). Nobody
here is real.
"""
from datetime import date, datetime, timedelta, timezone
import random

import numpy as np
import pandas as pd

from ..processing import board as board_module
from ..processing import pipeline

SITES = (('riverside', 'Riverside Plant'), ('harbor', 'Harbor Depot'))
DAYS = 45
# badge, name, trade, subcontractor, site, code, device, scenario, today's tasks [(type, risk)]
WORKERS = (
    ('RV-1001', 'Sam Haddad', 'Scaffolder', 'Atlas Scaffolding', 'riverside', 'd01', 'google_health', 'sleep_low_3', [('work_at_height', 'high')]),
    ('RV-1002', 'Rami Khoury', 'Welder', None, 'riverside', 'd02', 'google_health', 'recovery_low_2', [('hot_work', 'high'), ('confined_space', 'high')]),
    ('RV-1003', 'Joseph Nassar', 'Electrician', 'Volt Services', 'riverside', 'd03', 'google_health', 'decline_4_long_hours', [('general', 'low')]),
    ('RV-1004', 'Ali Mansour', 'Rigger', None, 'riverside', 'd04', 'google_health', 'decline_2_near_miss', [('lifting', 'medium')]),
    ('RV-1005', 'Karim Saad', 'Crane operator', 'LiftCo', 'riverside', 'd05', 'google_health', 'well_expired_cert', [('lifting', 'high')]),
    ('RV-1006', 'Fadi Azar', 'Pipefitter', None, 'riverside', 'd06', 'google_health', 'well_restricted', [('work_at_height', 'high')]),
    ('RV-1007', 'Lina Farah', 'Site engineer', None, 'riverside', 'd07', 'google_health', 'well_long_hours', [('general', 'low')]),
    ('RV-1008', 'Omar Ghanem', 'Labourer', 'BuildForce', 'riverside', 'd08', 'google_health', 'new_starter', [('excavation', 'high')]),
    ('RV-1009', 'Hadi Salem', 'Labourer', 'BuildForce', 'riverside', None, None, 'no_device', [('general', 'low')]),
    ('RV-1010', 'Tony Daher', 'Carpenter', None, 'riverside', 'd10', 'google_health', 'well', [('general', 'low')]),
    ('HD-2001', 'Nour Atallah', 'Forklift operator', None, 'harbor', 'd11', 'whoop', 'decline_2', [('general', 'medium')]),
    ('HD-2002', 'Elie Karam', 'Welder', 'Marine Fab', 'harbor', 'd12', 'whoop', 'well', [('hot_work', 'high')]),
    ('HD-2003', 'Bassam Issa', 'Rigger', None, 'harbor', 'd13', 'whoop', 'decline_3_incident', [('lifting', 'high')]),
    ('HD-2004', 'Ziad Hajj', 'Electrician', 'Volt Services', 'harbor', 'd14', 'whoop', 'well_expiring_cert', [('electrical', 'high')]),
    ('HD-2005', 'Maya Sleiman', 'HSE officer', None, 'harbor', 'd15', 'whoop', 'well', [('general', 'low')]),
    ('HD-2006', 'Georges Abi Nader', 'Crane operator', 'LiftCo', 'harbor', 'd16', 'whoop', 'well', [('lifting', 'high')]),
    ('HD-2007', 'Walid Chehab', 'Scaffolder', 'Atlas Scaffolding', 'harbor', 'd17', 'whoop', 'stopped_wearing', [('work_at_height', 'high')]),
    ('HD-2008', 'Rita Haddad', 'Storekeeper', None, 'harbor', 'd18', 'whoop', 'well', [('general', 'low')]),
    ('HD-2009', 'Samir Aoun', 'Labourer', 'BuildForce', 'harbor', 'd19', 'whoop', 'well', [('general', 'low')]),
    ('HD-2010', 'Jad Tannous', 'Pipefitter', 'Marine Fab', 'harbor', 'd20', 'whoop', 'well', [('confined_space', 'high')]),
)
# scenario -> (days of decline ending yesterday, kind)
DECLINE = {'sleep_low_3': (3, 'sleep'), 'recovery_low_2': (2, 'recovery'), 'decline_4_long_hours': (4, 'both'),
           'decline_2_near_miss': (2, 'sleep'), 'decline_2': (2, 'both'), 'decline_3_incident': (3, 'both')}

# Synthetic follow-ups for the local demo only (the signed-in app reads the real ones): by demo wearable code.
FOLLOW_UPS = {'d02': {'status': 'ongoing', 'assignee': 'Site safety officer'},
              'd13': {'status': 'open', 'assignee': 'Harbor supervisor'}}

def daily_frame(as_of, seed=7):
    """Synthetic daily rows in the `pipeline.daily` shape, through the day before `as_of`."""
    rng = np.random.default_rng(seed)
    rows = []
    for badge, name, trade, sub, site, code, device, scenario, _ in WORKERS:
        if code is None:
            continue
        own = {'sleep': rng.normal(420, 25), 'rhr': rng.normal(58, 4), 'hrv': rng.normal(48, 8),
               'br': rng.normal(15, 1), 'temp': rng.normal(33.8, 0.3), 'steps': rng.normal(9500, 1500)}
        decline_days, kind = DECLINE.get(scenario, (0, None))
        first = DAYS if scenario != 'new_starter' else 5
        last_worn = 1 if scenario != 'stopped_wearing' else 6
        for back in range(first, last_worn - 1, -1):
            day = as_of - timedelta(days=back)
            if back > 4 and rng.random() < 0.06:
                continue  # not worn that night
            declining = back <= decline_days
            sleep = own['sleep'] + rng.normal(0, 22)
            rhr = own['rhr'] + rng.normal(0, 1.2)
            hrv = own['hrv'] + rng.normal(0, 2.5)
            if declining and kind in ('sleep', 'both'):
                sleep = own['sleep'] - rng.uniform(85, 120)
            if declining and kind in ('recovery', 'both'):
                rhr, hrv = own['rhr'] + rng.uniform(4.5, 6.5), own['hrv'] - rng.uniform(11, 15)
            row = {'subject_id': code, 'date': pd.Timestamp(day), 'sleep_min': round(sleep), 'rhr': round(rhr, 1),
                   'resting_heart_rate': round(rhr, 1), 'daily_hrv_rmssd': round(hrv, 1),
                   'daily_respiratory_rate': round(own['br'] + rng.normal(0, 0.3), 1),
                   'nightly_skin_temp_c': round(own['temp'] + rng.normal(0, 0.15), 2),
                   'daily_deep_sleep_min': round(sleep * rng.uniform(0.14, 0.2)),
                   'daily_rem_sleep_min': round(sleep * rng.uniform(0.18, 0.24)),
                   'sustained_hr_max_run': 0, 'longest_still_in_shift': 0, 'hr_mean': np.nan}
            if device == 'google_health':
                row.update(steps=round(own['steps'] + rng.normal(0, 1800)), wear_min=int(rng.integers(1150, 1380)),
                           sleep_hr=round(rhr + rng.normal(3, 0.8), 1))
            else:
                row.update(whoop_recovery_score=float(np.clip(round(50 + (hrv - own['hrv']) * 2.2 - (rhr - own['rhr']) * 3
                                                                 + rng.normal(15, 6)), 1, 99)),
                           whoop_strain=round(rng.uniform(8, 15), 1), daily_spo2=round(rng.normal(96.5, 0.8), 1))
            rows.append(row)
    df = pd.DataFrame(rows)
    df['valid_day'] = df['wear_min'].fillna(0) >= 600
    df['usable_day'] = True
    return df


def synthetic_board(as_of=None):
    as_of = as_of or date.today()
    daily = pipeline.flags(pipeline.baselines(daily_frame(as_of)))
    devices = {code: device for *_, code, device, _s, _t in WORKERS if code}
    built = datetime.now(timezone.utc).isoformat(timespec='seconds')
    out = board_module.payload(daily, devices, built_at=built, source_run='synthetic-demo')
    out['synthetic'] = True
    return out


def seed(store, as_of=None, seed_value=11):
    """Write the synthetic sites, workers and logs into an empty store."""
    as_of = as_of or date.today()
    rng = random.Random(seed_value)
    for site_id, name in SITES:
        store.add_site(site_id, name)
    store.save('workers', [{'badge_id': b, 'name': n, 'trade': t, 'subcontractor': s, 'site': site, 'wearable_code': c}
                           for b, n, t, s, site, c, *_ in WORKERS])
    shifts, tasks, trainings, incidents, fitness = [], [], [], [], []
    history_types = ('general', 'work_at_height', 'lifting', 'hot_work')
    for index, (badge, name, trade, sub, site, code, device, scenario, today) in enumerate(WORKERS):
        fitness.append({'badge_id': badge, 'date': (as_of - timedelta(days=90)).isoformat(), 'status': 'fit'})
        trainings.append({'badge_id': badge, 'training_type': 'site_induction',
                          'expiry': (as_of + timedelta(days=300 + index)).isoformat()})
        for back in range(28, -1, -1):
            day = as_of - timedelta(days=back)
            if scenario == 'decline_4_long_hours' and back <= 8:
                shifts.append({'badge_id': badge, 'date': day.isoformat(), 'start': '06:30', 'end': '15:30', 'overtime_hours': 1})
            elif scenario == 'well_long_hours' and back <= 5:
                shifts.append({'badge_id': badge, 'date': day.isoformat(), 'start': '06:30', 'end': '16:00', 'overtime_hours': 1.5})
            elif back % 7 in (0, 1, 2, 3, 4):  # five on, two off, with today a working day
                shifts.append({'badge_id': badge, 'date': day.isoformat(), 'start': '07:00', 'end': '16:00', 'overtime_hours': 0})
                if back and back % 3 == index % 3:
                    kind = rng.choice(history_types)
                    tasks.append({'badge_id': badge, 'date': day.isoformat(), 'task_type': kind,
                                  'risk_level': 'low' if kind == 'general' else 'high', 'permit_ref': None})
        for number, (kind, risk) in enumerate(today):
            tasks.append({'badge_id': badge, 'date': as_of.isoformat(), 'task_type': kind, 'risk_level': risk,
                          'permit_ref': f'PTW-{as_of:%m%d}-{index:02d}{number}' if risk == 'high' else None})
        for kind in {k for k, _ in today} | ({'work_at_height', 'lifting', 'hot_work'} & {t['task_type'] for t in tasks if t['badge_id'] == badge}):
            if kind == 'general':
                continue
            expiry = as_of + timedelta(days=180 + 7 * index)
            if scenario == 'well_expired_cert' and kind == 'lifting':
                expiry = as_of - timedelta(days=5)
            if scenario == 'recovery_low_2' and kind == 'confined_space':
                expiry = as_of + timedelta(days=9)
            if scenario == 'well_expiring_cert' and kind == 'electrical':
                expiry = as_of + timedelta(days=12)
            trainings.append({'badge_id': badge, 'training_type': kind, 'expiry': expiry.isoformat()})
        if scenario == 'well_restricted':
            fitness.append({'badge_id': badge, 'date': (as_of - timedelta(days=2)).isoformat(), 'status': 'restricted'})
    incidents += [
        {'badge_id': 'RV-1004', 'date': (as_of - timedelta(days=3)).isoformat(), 'incident_type': 'near_miss',
         'severity': 'medium', 'description': 'Suspended load swung close to a colleague during a lift'},
        {'badge_id': 'HD-2003', 'date': (as_of - timedelta(days=6)).isoformat(), 'incident_type': 'incident',
         'severity': 'low', 'description': 'Minor hand injury when guiding a load; treated on site'},
        {'badge_id': 'RV-1010', 'date': (as_of - timedelta(days=20)).isoformat(), 'incident_type': 'near_miss',
         'severity': 'low', 'description': 'Unsecured plank found on scaffold deck'},
    ]
    for kind, rows in (('shifts', shifts), ('tasks', tasks), ('trainings', trainings), ('incidents', incidents),
                       ('fitness', fitness)):
        store.save(kind, rows)
