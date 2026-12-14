"""Crop-specific needs on shared loam; no economic preference between crops.

Root depths and depletion fractions: FAO-56 Table 22, shallow end of each range.
Stage lengths and single Kc curves: FAO-56 Tables 11 and 12.
Starting ages and the severe-stress rule are simulation choices.
"""
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import lru_cache
from math import acos, cos, pi, radians, sin, sqrt, tan

# Complete local days, mean daily Tmin and Tmax (C), Jan-Dec. NOAA Tucson 11 W.
# Regenerate with station_climate.py. Keep this small table usable offline.
TUCSON = (
    (31, 2.623, 17.671), (37, 7.641, 23.943), (62, 7.882, 22.745),
    (60, 10.798, 27.595), (61, 15.515, 32.839), (60, 22.020, 38.883),
    (62, 24.505, 38.952), (62, 24.468, 38.416), (60, 22.535, 36.280),
    (62, 16.079, 32.190), (60, 8.877, 23.897), (61, 7.536, 23.030),
)


def radiation(day, latitude):
    """FAO-56 equations 21, 23-25. MJ per square metre per day."""
    phi = radians(latitude)
    angle = 2 * pi * day / 365
    distance = 1 + .033 * cos(angle)
    declination = .409 * sin(angle - 1.39)
    sunset = acos(max(-1, min(1, -tan(phi) * tan(declination))))
    arc = sunset * sin(phi) * sin(declination) + cos(phi) * cos(declination) * sin(sunset)
    return max(0, 1440 / pi * .0820 * distance * arc)


@lru_cache(maxsize=1024)
def reference_et(day, latitude, heat=0):
    """FAO-56 eq. 52 (Hargreaves), monthly temperature inputs, mm/day."""
    month = (date(2025, 1, 1) + timedelta(days=day - 1)).month
    _, low, high = TUCSON[month - 1]
    mean_temp = (low + high) / 2 + heat
    return max(0, .0023 * (mean_temp + 17.8) * sqrt(high - low) * .408 * radiation(day, latitude))



@dataclass(frozen=True)
class CropProfile:
    name: str
    root_depth_m: float
    depletion: float
    start_age: float
    stages: tuple
    factors: tuple

    def config(self, shared):
        trigger = round(100 * (1 - self.depletion), 6)
        return replace(shared, root_depth_m=self.root_depth_m, trigger=trigger,
                       critical=trigger / 2)

    def growth(self, tick, tick_minutes):
        age = self.start_age + tick * tick_minutes / 1440
        initial, development, middle, late = self.stages
        start, peak, end = self.factors
        if age < initial:
            stage, coefficient = 'Initial', start
        elif age < initial + development:
            stage = 'Development'
            coefficient = start + (peak - start) * (age - initial) / development
        elif age < initial + development + middle:
            stage, coefficient = 'Mid-season', peak
        else:
            stage = 'Late season'
            coefficient = peak + (end - peak) * min(1, (age - initial - development - middle) / late)
        return dict(stage=stage, age_days=age, kc=coefficient, demand_factor=coefficient / 1.15)


PROFILES = {
    'North': CropProfile('Tomato', .7, .40, 55, (30, 40, 40, 25), (.60, 1.15, .80)),
    'East': CropProfile('Lettuce', .3, .30, 25, (25, 35, 30, 10), (.70, 1.00, .95)),
    'West': CropProfile('Pepper', .5, .30, 55, (30, 40, 110, 30), (.60, 1.05, .90)),
    'South': CropProfile('Wheat', 1.0, .55, 80, (20, 50, 60, 30), (.30, 1.15, .40)),
}


def proposal_needs(assessment, config):
    """Comparable risk from local estimates only, never simulator ground truth.

Protection covers the one-hour forecast plus one decision-cycle drying buffer.
Deadlines are estimates under the current trend; None means no falling trend.
"""
    level, forecast = assessment['level'], assessment['forecast']
    loss = max(0.0, -assessment['rate'])
    deadline = (0.0 if level <= config.trigger else
                (level - config.trigger) / loss if loss > 1e-8 else None)
    protective = max(0.0, config.trigger + loss - forecast) * config.litres_per_point
    return dict(trigger=config.trigger, critical=config.critical,
                litres_per_point=config.litres_per_point,
                minimum_dose=min(assessment['amount'], protective),
                stress=max(0.0, (config.trigger - min(level, forecast)) / config.trigger),
                deadline_cycles=deadline,
                confidence='low' if assessment['reading'] is None else
                ('developing' if assessment['readings'] < 4 else 'established'))
