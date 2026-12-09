"""Profile Health's HRV page for each range on a copy of the instance database (persona H, loop run 5): MAZ-451."""

import cProfile
import pstats
import time
from datetime import date

from tri_planner import health
from tri_planner.store import Store

s = Store("/tmp/qaL5/prof.db")
P = health.Period
for per in list(P):
    t = time.time()
    health.metric_page(s, "hrv", per, date(2027, 2, 22))
    print(per, round(time.time() - t, 2))
pr = cProfile.Profile()
pr.enable()
health.metric_page(s, "hrv", list(P)[2], date(2027, 2, 22))
pr.disable()
pstats.Stats(pr).sort_stats("cumulative").print_stats(14)
