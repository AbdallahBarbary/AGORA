"""Rebuild the monthly Tucson temperature inputs with python station_climate.py."""
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean


def monthly_extremes():
    days = defaultdict(dict)
    for year in (2024, 2025):
        path = Path(__file__).parent / 'data' / 'uscrn' / f'CRNH0203-{year}-AZ_Tucson_11_W.txt'
        for line in path.read_text(encoding='ascii').splitlines():
            fields = line.split()
            # NOAA hourly02: LST date/time stamps the END of the observation.
            end = datetime.strptime(fields[3] + fields[4], '%Y%m%d%H%M')
            start = end - timedelta(hours=1)
            high, low = float(fields[10]), float(fields[11])
            if start.year in (2024, 2025) and -60 <= low <= high <= 60:
                days[start.date()][start.hour] = (low, high)
    months = defaultdict(list)
    for day, hours in days.items():
        if len(hours) == 24:
            months[day.month].append((min(v[0] for v in hours.values()), max(v[1] for v in hours.values())))
    return tuple((len(months[m]), round(mean(low for low, high in months[m]), 3),
                  round(mean(high for low, high in months[m]), 3)) for m in range(1, 13))


if __name__ == '__main__':
    print(monthly_extremes())
