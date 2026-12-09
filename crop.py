"""Simplified root-zone water balance and relative yield response."""


def water_stress(moisture, trigger):
    """FAO-56-style Ks on the farm's plant-available-water scale."""
    return min(1.0, max(0.0, moisture) / trigger) if trigger > 0 else 1.0


def root_zone_step(moisture, rain, potential, trigger, soil_share):
    """Return moisture, retained rain, and actual ET, all in moisture points."""
    retained_rain = min(rain, 100.0 - moisture)
    wet = moisture + retained_rain
    # Stress limits transpiration. A separate share represents soil evaporation.
    actual = min(wet, potential * (soil_share + (1 - soil_share) * water_stress(wet, trigger)))
    return wet - actual, retained_rain, actual


def relative_yield(actual, potential, response):
    """FAO-33-style index over the simulated period, not a harvest or mass estimate."""
    return max(0.0, 1 - response * max(0.0, 1 - actual / potential)) if potential else None
