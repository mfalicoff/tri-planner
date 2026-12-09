"""What the stubbed intervals.icu calendar was sent (``$QA_DIR/icu.jsonl``) and what it holds now.
Rolling QA loop run 3, persona F."""

import json
import urllib.request

for line in open("/tmp/qaL3/f/icu.jsonl"):
    r = json.loads(line)
    b = r["body"] if isinstance(r["body"], dict) else {}
    print(r["verb"], r["path"].split("events")[-1][:30], b.get("start_date_local", ""), b.get("name", ""))
ev = json.load(urllib.request.urlopen("http://127.0.0.1:8494/api/v1/athlete/0/events"))
print("calendar now:", len(ev))
for e in sorted(ev, key=lambda e: e.get("start_date_local", "")):
    print("  ", e["id"], e.get("start_date_local"), e.get("name"))
