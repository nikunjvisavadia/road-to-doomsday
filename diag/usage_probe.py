"""Diagnostic only: how many Workers AI "neurons" the Cloudflare account used, by hour and model.
Reads usage figures; generates nothing."""
import json
import os
from datetime import datetime, timedelta, timezone

import requests

CF = os.environ.get('CF_TOKEN', ''); ACC = os.environ.get('CF_ACCOUNT', '')
H = {'Authorization': 'Bearer ' + CF}
URL = 'https://api.cloudflare.com/client/v4/graphql'


def red(s):
    s = str(s)
    for v in (CF, ACC):
        if v:
            s = s.replace(v, '[REDACTED]')
    return s


def gql(query, variables):
    try:
        r = requests.post(URL, headers=H, json={'query': query, 'variables': variables}, timeout=40)
        return r.status_code, r.json()
    except Exception as e:
        return 0, {'exception': type(e).__name__}


now = datetime.now(timezone.utc)
print('now', now.isoformat(), flush=True)
code, tok = 0, {}
try:
    r = requests.get(f'https://api.cloudflare.com/client/v4/accounts/{ACC}/tokens/verify', headers=H, timeout=30)
    print('token verify HTTP', r.status_code, red(r.text)[:300])
except Exception as e:
    print('token verify failed', type(e).__name__)

# 1. Which fields does the usage dataset have?
code, j = gql('{ __type(name: "AccountAiInferenceAdaptiveGroups") { fields { name type { name fields { name } } } } }', {})
print('schema HTTP', code)
fields = {}
for f in ((j.get('data') or {}).get('__type') or {}).get('fields') or []:
    fields[f['name']] = [x['name'] for x in (f['type'].get('fields') or [])]
    print('  ', f['name'], fields[f['name']])
if not fields:
    print('  schema answer:', red(json.dumps(j))[:600])

dims = [d for d in ('datetimeHour', 'modelId') if d in fields.get('dimensions', ['datetimeHour', 'modelId'])] or ['datetimeHour', 'modelId']
sums = [s for s in fields.get('sum', ['totalNeurons']) if 'euron' in s] or ['totalNeurons']
query = ('query($acc: string!, $start: Time!, $end: Time!) { viewer { accounts(filter: {accountTag: $acc}) { '
         'aiInferenceAdaptiveGroups(limit: 2000, filter: {datetime_geq: $start, datetime_leq: $end}, orderBy: [datetimeHour_ASC]) { '
         f'count sum {{ {" ".join(sums)} }} dimensions {{ {" ".join(dims)} }} }} }} }} }}')
code, j = gql(query, {'acc': ACC, 'start': (now - timedelta(days=3)).strftime('%Y-%m-%dT%H:%M:%SZ'), 'end': now.strftime('%Y-%m-%dT%H:%M:%SZ')})
print('usage HTTP', code)
if j.get('errors'):
    print('  errors:', red(json.dumps(j['errors']))[:900])
rows = []
try:
    rows = j['data']['viewer']['accounts'][0]['aiInferenceAdaptiveGroups']
except Exception:
    pass
print('rows:', len(rows))
by_day = {}
for row in rows:
    d = row['dimensions']
    n = sum(float(row['sum'].get(s) or 0) for s in sums)
    hour = str(d.get('datetimeHour'))
    print(f"  {hour}  {str(d.get('modelId')):48s} requests={row['count']:<5} neurons={n:.1f}")
    by_day[hour[:10]] = by_day.get(hour[:10], 0) + n
for day, n in sorted(by_day.items()):
    print(f'TOTAL {day}: {n:.0f} neurons')
