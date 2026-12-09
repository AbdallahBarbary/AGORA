"""Simulated environment: weather that acts on the farm, independent of the agents.
Moisture amounts are in points of available water (1 point = 1% of AW = 112 L per cell).

Each number in EnvironmentConfig is labelled with where it comes from:
  FITTED      estimated from real data (source named on the line; data described in data/README.md)
  REFERENCE   taken from a published reference
  ASSUMPTION  a modelling choice with no data behind it yet
"""
from dataclasses import dataclass
import math
import random


@dataclass(frozen=True)
class EnvironmentConfig:
    # --- Temperature: FITTED, NOAA USCRN hourly data, Tucson 11 W, 2024-2025 (reproduce: python calibrate.py) ---
    mean_temp: float = 22.6          # °C, daily average
    temp_amplitude: float = 5.6      # °C, half the day/night swing of the fitted sine (17.0–28.2 °C);
                                     # the real hour-by-hour average runs 16.7–28.6 °C
    peak_hour: float = 15.2          # hottest time of day, local standard time (USCRN hours are stamped
                                     # at their end, so each hourly average is centred half an hour earlier)
    # --- Drying ---
    base_drying_rate: float = .09    # REFERENCE: % of AW lost per cycle at mean_temp, farm average. FAO-56 tomato
                                     # water use ~5 mm/day / 112 mm total available water; consistent with USCRN dry-down
    drying_spread: float = .2        # ASSUMPTION: cell scales span about 1 ± this (0.8–1.2)
    drying_per_degree: float = .02   # FITTED: +2% drying per °C above mean_temp, -2% below. USCRN Tucson
                                     # day-to-day soil moisture loss on rain-free days. Noisy: calibrate.py's
                                     # main estimate is 1.6% (90% range 0.4–2.8%), other day filters give 1.6–3.2%
    min_drying_factor: float = .2    # ASSUMPTION: cells never stop drying completely
    # --- Rain: FITTED, NOAA USCRN hourly precipitation, Tucson 11 W, 2024-2025 (reproduce: python calibrate.py) ---
    # Uniform ranges chosen to keep the data's averages, so annual rain matches (~200% of AW a year).
    rain_chance: float = .0037       # chance a shower starts in a dry 30-minute cycle (~1 every 5.6 days)
    rain_ticks: tuple = (2, 6)       # shower length in cycles (1–3 h, mean 2 h as in the data);
                                     # data: typical 1–4 h (10th–90th percentile), full range 1–9 h
    rain_points: tuple = (.40, 1.12) # % of AW added to every cell per rainy cycle: from the median
                                     # intensity, mean 0.76; data: middle half 0.18–0.94, heaviest hours more
    rain_drying_factor: float = .3   # ASSUMPTION: evaporation multiplier while it rains (cloudy, humid air)
    # --- Starting moisture ---
    smoothing_passes: int = 3        # ASSUMPTION: more passes = larger patches of similar moisture
    # --- Events triggered from the dashboard: all ASSUMPTIONS ---
    heatwave_extra_temp: float = 10  # °C added on top of the daily cycle
    heatwave_ticks: int = 96         # 2 days
    drought_ticks: int = 144         # 3 days with no rain
    drought_drying_factor: float = 1.5  # dry air speeds up evaporation
    manual_water_litres: float = 1000   # hand-watering one cell (~9 points), from outside the shared tank
    refill_litres: float = 5000      # the dashboard's "Top up tank": litres added at once (up to the tank's capacity)
    pump_failure_ticks: int = 48     # "Pump failure": the supply into the tank stops for 1 day
    drying_per_humidity_point: float = .01  # ASSUMPTION for agent forecasts only: 1% more drying per RH point below typical
    latitude: float = 32.24                 # Tucson 11 W station location
    start_day_of_year: int = 145            # ASSUMPTION: late-spring start
    seasonal_swing_c: float = 8.0           # ASSUMPTION: amplitude around the annual temperature mean
    warmest_day: int = 200                  # ASSUMPTION: seasonal temperature peak
    night_demand_fraction: float = .08       # ASSUMPTION: residual non-solar share of daily demand
    crop_start_age_days: int = 55
    crop_stages: tuple = (25, 35, 40, 25)   # days in initial, development, mid, late stages
    crop_factors: tuple = (.60, 1.15, .80)  # initial, mid, late coefficients relative to midseason
    soil_evaporation_share: float = .15     # ASSUMPTION: share of potential ET not subject to crop stress
    yield_response: float = 1.05             # FAO-33 seasonal tomato yield response


def smooth_field(rng, rows, cols, passes):
    """Random values in 0..1 where neighbouring cells are similar.

    Starts from independent noise, then repeatedly replaces each cell with the
    average of itself and its 4 neighbours, and finally stretches the result
    back to the full 0..1 range."""
    grid = [[rng.random() for _ in range(cols)] for _ in range(rows)]
    for _ in range(passes):
        grid = [[_neighbourhood_mean(grid, r, c) for c in range(cols)] for r in range(rows)]
    flat = [v for row in grid for v in row]
    low, high = min(flat), max(flat)
    return [[(v - low) / (high - low) if high > low else .5 for v in row] for row in grid]


def drying_scales(rng, rows, cols, env):
    """Per-cell multipliers on the farm's base drying rate, in slow- and fast-drying patches.

    Uses the same smoothing as the starting moisture, maps it to 1 ± drying_spread, then
    shifts it so the farm average is exactly 1. That keeps base_drying_rate meaning
    "the farm's average rate", which is what a fit to real data will estimate."""
    field = smooth_field(rng, rows, cols, env.smoothing_passes)
    scales = [[1 + env.drying_spread * (2 * v - 1) for v in row] for row in field]
    mean = sum(map(sum, scales)) / (rows * cols)
    return [[s - mean + 1 for s in row] for row in scales]


def _neighbourhood_mean(grid, r, c):
    """Mean of a cell and its up/down/left/right neighbours that exist."""
    spots = [(r, c), (r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)]
    values = [grid[i][j] for i, j in spots if 0 <= i < len(grid) and 0 <= j < len(grid[0])]
    return sum(values) / len(values)


class Weather:
    """Produces the conditions for each 30-minute interval. Uses its own random
    stream so weather draws never shift the sensor noise sequence."""

    def __init__(self, env, tick_minutes, seed):
        self.env = env
        self.tick_minutes = tick_minutes
        self.rng = random.Random(f'{seed}-weather')
        self.rain_left = 0      # cycles left in the current shower
        self.rain_rate = 0.0    # points per cycle of the current shower
        self.heatwave_left = 0  # cycles left in a triggered heatwave
        self.drought_left = 0   # cycles left in a triggered drought

    def hour(self, tick):
        """Hour of day (0–24) at the start of `tick`; tick 0 is midnight."""
        return (tick * self.tick_minutes / 60) % 24

    def typical_temperature(self, tick):
        """Expected day/night cycle used as a reference for sensor observations."""
        e = self.env
        seasonal = e.seasonal_swing_c * math.cos(2 * math.pi * (self.day_of_year(tick) - e.warmest_day) / 365)
        return e.mean_temp + seasonal + e.temp_amplitude * math.cos(2 * math.pi * (self.hour(tick) - e.peak_hour) / 24)

    def day_of_year(self, tick):
        return (self.env.start_day_of_year - 1 + tick * self.tick_minutes // 1440) % 365 + 1

    def daylight_hours(self, day):
        declination = .409 * math.sin(2 * math.pi * day / 365 - 1.39)
        angle = -math.tan(math.radians(self.env.latitude)) * math.tan(declination)
        return 24 * math.acos(max(-1.0, min(1.0, angle))) / math.pi

    def solar_factor(self, tick):
        """Normalize a daylight curve to a daily mean of one with a night floor."""
        daylight = self.daylight_hours(self.day_of_year(tick))
        if daylight <= 0:
            return 1.0
        hour = self.hour(tick + .5)
        since_sunrise = hour - (12 - daylight / 2)
        daylight_curve = math.sin(math.pi * since_sunrise / daylight) if 0 < since_sunrise < daylight else 0.0
        floor = self.env.night_demand_fraction
        return floor + (1 - floor) * 12 * math.pi / daylight * daylight_curve

    def crop_factor(self, tick):
        """Interpolate the configured crop-stage curve, normalized to midseason."""
        initial, development, middle, late = self.env.crop_stages
        start, peak, end = self.env.crop_factors
        age = self.env.crop_start_age_days + tick * self.tick_minutes / 1440
        if age < initial:
            coefficient = start
        elif age < initial + development:
            coefficient = start + (peak - start) * (age - initial) / development
        else:
            late_progress = min(1.0, max(0.0, age - initial - development - middle) / late)
            coefficient = peak + (end - peak) * late_progress
        return coefficient / peak

    def temperature(self, tick):
        """Smooth day/night cycle with any active heat event."""
        e = self.env
        extra = e.heatwave_extra_temp if self.heatwave_left else 0
        return self.typical_temperature(tick) + extra

    def typical_humidity(self, tick):
        """Synthetic relative humidity reference, in percent, for the time of day."""
        return 50 - 1.5 * (self.typical_temperature(tick) - self.env.mean_temp)

    def drying_factor(self, temperature):
        """Multiplier on each cell's base drying rate; hotter air dries faster."""
        e = self.env
        return max(e.min_drying_factor, 1 + e.drying_per_degree * (temperature - e.mean_temp))

    def rain(self):
        """Start a shower at random, or continue the current one. Returns points added this cycle."""
        e = self.env
        if self.drought_left:
            self.rain_left = 0
            return 0.0
        if not self.rain_left and self.rng.random() < e.rain_chance:
            self.rain_left = self.rng.randint(*e.rain_ticks)
            self.rain_rate = self.rng.uniform(*e.rain_points)
        if not self.rain_left:
            return 0.0
        self.rain_left -= 1
        return self.rain_rate

    def advance(self, tick):
        """Conditions for the interval starting at `tick`. Call once per cycle."""
        temperature = self.temperature(tick)
        rain = self.rain()
        # Synthetic weather observation for the diagnostic exercise. Soil drying
        # continues to use the existing temperature, rain, and drought model.
        humidity = self.typical_humidity(tick) - 1.5 * (temperature - self.typical_temperature(tick))
        humidity += 20 if rain else 0
        humidity -= 10 if self.drought_left else 0
        factor = self.drying_factor(temperature) * (self.env.rain_drying_factor if rain else 1)
        if self.drought_left:
            factor *= self.env.drought_drying_factor
        self.heatwave_left = max(0, self.heatwave_left - 1)
        self.drought_left = max(0, self.drought_left - 1)
        solar, crop = self.solar_factor(tick), self.crop_factor(tick)
        return dict(temperature=temperature, humidity=max(0.0, min(100.0, humidity)),
                    drying_factor=factor, solar_factor=solar, crop_factor=crop,
                    potential_factor=factor * solar * crop, rain=rain)

    def start_heatwave(self, ticks=None):
        """Raise temperatures for `ticks` cycles, heatwave_ticks by default (restarts if already active)."""
        self.heatwave_left = self.env.heatwave_ticks if ticks is None else ticks

    def start_drought(self, ticks=None):
        """Stop all rain and dry the air for `ticks` cycles, drought_ticks by default (restarts if already active)."""
        self.drought_left = self.env.drought_ticks if ticks is None else ticks
        self.rain_left = 0

    def now(self, tick):
        """Conditions shown on the dashboard for the current clock time."""
        temperature = self.temperature(tick)
        factor = self.drying_factor(temperature) * (self.env.drought_drying_factor if self.drought_left else 1)
        return dict(temperature=temperature, drying_factor=factor, day_of_year=self.day_of_year(tick),
                    solar_factor=self.solar_factor(tick), crop_factor=self.crop_factor(tick),
                    raining=self.rain_left > 0, rain_rate=self.rain_rate if self.rain_left else 0.0,
                    heatwave_left=self.heatwave_left, drought_left=self.drought_left)
