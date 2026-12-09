"""Estimate the scarcity of irrigation water before zones submit requests."""
from dataclasses import dataclass


@dataclass(frozen=True)
class TankProjection:
    minimum: float
    ending: float
    overflow: float
    unmet: float
    demand: float
    peak_demand: float


def project_tank(tank, capacity, inflow, demands):
    """Start after this cycle's observed inflow, then simulate inflow before demand."""
    minimum = tank
    overflow = unmet = total_demand = peak_demand = 0.0
    for offset, demand in enumerate(demands):
        if offset:
            tank += inflow
            overflow += max(0.0, tank - capacity)
            tank = min(capacity, tank)
        unmet += max(0.0, demand - tank)
        tank = max(0.0, tank - demand)
        minimum = min(minimum, tank)
        total_demand += demand
        peak_demand = max(peak_demand, demand)
    return TankProjection(minimum, tank, overflow, unmet, total_demand, peak_demand)


def level_scarcity(tank, comfortable_tank):
    return max(0.0, 1 - tank / comfortable_tank)


def forecast_price(tank, projection, comfortable_tank, scarcity_price):
    """Discount forecast surplus; give projected scarcity priority over early spill."""
    level_price = 1 + scarcity_price * level_scarcity(tank, comfortable_tank)
    if projection.unmet > 1e-8:
        return 1 + scarcity_price, 'shortfall'
    # Exclude a transient overflow that precedes a drop of more than one
    # cycle's peak demand in the tank. That is not a sustained surplus.
    if projection.overflow > 1e-8 and projection.ending + projection.peak_demand >= tank - 1e-8:
        return 0.0, 'overflow'
    projected_price = 1 + scarcity_price * level_scarcity(projection.minimum, comfortable_tank)
    return max(level_price, projected_price), 'projected-reserve'
