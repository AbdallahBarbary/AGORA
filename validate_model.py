"""Held-out hourly replay of the root-zone balance with shallow NOAA soil observations."""
import argparse
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean

from calibrate import DATA, FILES, MISSING
from crop import root_zone_step
from engine import Config
from environment import EnvironmentConfig, Weather


def observations(path):
    with path.open(encoding='ascii') as source:
        for line in source:
            fields = line.split()
            if len(fields) != 38:
                continue
            hour = int(fields[4][:2])
            date = datetime.strptime(fields[3], '%Y%m%d') + timedelta(hours=hour)
            values = [None if fields[i] in MISSING else float(fields[i]) for i in (9, 12, 13, 28, 29)]
            temperature, rain, radiation, soil_5, soil_10 = values
            soil = mean((soil_5, soil_10)) if soil_5 is not None and soil_10 is not None else None
            yield date, temperature, rain, radiation if fields[14] == '0' else None, soil


def validate(training, held_out, *, shallow_depth_m=.10, hours=24):
    training_soil = sorted(row[-1] for row in training if row[-1] is not None)
    solar = mean(row[3] for row in training if row[3] is not None)
    low, high = (training_soil[round((len(training_soil) - 1) * q)] for q in (.05, .95))
    storage = (high - low) * shallow_depth_m * 1000
    if storage <= 0 or solar <= 0 or hours < 1:
        raise ValueError('Need a positive horizon, solar reference, and soil storage range.')
    env = EnvironmentConfig()
    config = Config()
    weather = Weather(env, config.tick_minutes, seed=0)
    mm_per_point = config.litres_per_point / config.cell_area_m2
    midseason_mm_per_hour = env.base_drying_rate * mm_per_point * 60 / config.tick_minutes

    def windows(rows, length):
        # Disjoint forecast windows, initialized only from the first observation.
        for index in range(0, len(rows) - length, length):
            start, *window = rows[index:index + length + 1]
            if start[-1] is None or not low <= start[-1] <= high:
                continue
            if any(None in row[1:] or row[0] != start[0] + timedelta(hours=offset)
                   for offset, row in enumerate(window, 1)):
                continue
            forcing = []
            for _, temperature, rain, radiation, _ in window:
                factor = weather.drying_factor(temperature)
                solar_factor = env.night_demand_fraction + (1 - env.night_demand_fraction) * radiation / solar
                forcing.append((100 * rain / storage, 100 * factor * solar_factor / storage))
            yield start[-1], window[-1][-1], forcing

    def prediction(initial, forcing, mm_per_hour):
        level = 100 * (initial - low) / (high - low)
        for rain, factor in forcing:
            level, _, _ = root_zone_step(level, rain, mm_per_hour * factor, config.trigger, env.soil_evaporation_share)
        return low + level / 100 * (high - low)

    # Fit a shallow-station demand scale from reference-year rain-free dry-downs
    # instead of interpreting a midseason tomato demand as shallow desert ET.
    fit_windows = [(start, end, forcing) for start, end, forcing in windows(training, 24)
                   if all(not rain for rain, _ in forcing)]
    if not fit_windows:
        raise ValueError('No complete rain-free reference windows.')
    mm_per_hour = min(
        (midseason_mm_per_hour * step / 40 for step in range(41)),
        key=lambda rate: mean(abs(prediction(start, forcing, rate) - end)
                              for start, end, forcing in fit_windows),
    )
    errors = [
        (prediction(start, forcing, mm_per_hour) - end, start - end, all(not rain for rain, _ in forcing))
        for start, end, forcing in windows(held_out, hours)
    ]

    def metrics(rows):
        if not rows:
            return {'windows': 0}
        return dict(windows=len(rows), mae=mean(abs(row[0]) for row in rows),
                    bias=mean(row[0] for row in rows), persistence_mae=mean(abs(row[1]) for row in rows))

    return dict(hours=hours, soil_bounds=(low, high), storage_mm=storage, fitted_mm_per_day=24 * mm_per_hour,
                all=metrics(errors), rain_free=metrics([row for row in errors if row[2]]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--holdout', type=Path, default=DATA / 'CRNH0203-2023-AZ_Tucson_11_W.txt')
    parser.add_argument('--depth', type=float, default=.10, help='Effective shallow-layer depth in metres')
    args = parser.parse_args()
    if not FILES or not args.holdout.is_file():
        parser.error('Download the 2023 holdout and the 2024/2025 reference files described in data/README.md.')
    if any(path.resolve() == args.holdout.resolve() for path in FILES):
        parser.error('The holdout file must be separate from the reference files.')
    training = [row for path in FILES for row in observations(path)]
    held_out = list(observations(args.holdout))
    for hours in (24, 48):
        result = validate(training, held_out, shallow_depth_m=args.depth, hours=hours)
        print(f"{hours} h shallow-layer replay, {result['storage_mm']:.2f} mm storage; "
              f"{result['fitted_mm_per_day']:.2f} mm/day fitted reference demand")
        for label in ('all', 'rain_free'):
            group = result[label]
            if group['windows']:
                print(f"  {label}: {group['windows']} windows; model MAE {group['mae']:.4f}; "
                      f"persistence MAE {group['persistence_mae']:.4f}; model bias {group['bias']:+.4f} m³/m³")
            else:
                print(f'  {label}: no usable windows')


if __name__ == '__main__':
    main()
