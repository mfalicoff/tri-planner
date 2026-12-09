"""Add the race to the fake Garmin's activities as a watch records a triathlon: a multisport activity and its legs.
Persona QA loop run 3 (synthetic). QA_DIR as for seed.py."""

import json
import os

p = os.path.join(os.environ.get("QA_DIR", "/tmp/qaL3/f"), "garmin.json")
rows = json.load(open(p))
rows += [
    {
        "activityId": 900001,
        "activityName": "Cholla Basin 70.3",
        "activityType": {"typeKey": "multi_sport"},
        "startTimeGMT": "2027-06-13 12:00:00",
        "duration": 16980.0,
        "distance": 113000.0,
        "averageHR": 158,
        "calories": 3900,
    },
    {
        "activityId": 900002,
        "activityName": "Swim",
        "activityType": {"typeKey": "open_water_swimming"},
        "startTimeGMT": "2027-06-13 12:00:00",
        "duration": 1830.0,
        "distance": 1900.0,
        "averageHR": 150,
    },
    {
        "activityId": 900003,
        "activityName": "Bike",
        "activityType": {"typeKey": "road_biking"},
        "startTimeGMT": "2027-06-13 12:35:00",
        "duration": 9300.0,
        "distance": 90000.0,
        "averageHR": 156,
        "avgPower": 221,
    },
    {
        "activityId": 900004,
        "activityName": "Run",
        "activityType": {"typeKey": "running"},
        "startTimeGMT": "2027-06-13 15:13:00",
        "duration": 5580.0,
        "distance": 21100.0,
        "averageHR": 165,
    },
]
json.dump(rows, open(p, "w"))
print("race added")
