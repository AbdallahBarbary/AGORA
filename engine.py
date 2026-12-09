"""Farm simulation. Moisture is "percent of available water": 0 = wilting point, 100 = field capacity.
Deterministic for a given seed. Not an agronomic recommendation."""
from dataclasses import dataclass, asdict
import random
from environment import EnvironmentConfig, Weather, smooth_field, drying_scales
from agents import AgentConfig, ZoneAgent, ManagerAgent, MANAGER
from assessment import cycle_report
from crop import relative_yield, root_zone_step
from bdi import BDIZoneAgent
from diagnostics import ContractNet, diagnose
from messaging import MessageBus
from planning import IrrigationPlanner
from pricing import project_tank

ZONES = ('North', 'East', 'West', 'South')
POLICIES = {'baseline': ZoneAgent, 'bdi': BDIZoneAgent, 'planning': BDIZoneAgent}
PRICING_MODES = ('current', 'forecast')
EVENTS = ('heatwave', 'drought', 'pump', 'water')
# Scenarios: ASSUMPTIONS (scenario settings). `supply` scales the daily water quota, `tank` is the
# starting fill as a share of capacity, `moisture` the starting range (% of available water) and
# `events` the scheduled (cycle, event, length in cycles). Every
# range starts just under the 60% line (55%; 50% in Water shortage), so a few plots need water in the first cycles.
SCENARIO = {
    'healthy':  dict(name='Healthy farm', supply=1.0, tank=1.0, moisture=(55, 100)),
    'one-zone': dict(name='One zone dries out', supply=1.5, tank=1.0, moisture=(55, 100),
                     zone_moisture={'North': (18, 36)}),
    'heatwave': dict(name='Heatwave week', supply=1.0, tank=1.0, moisture=(55, 100),
                     events=((48, 'heatwave', 192), (48, 'drought', 192))),  # hot and dry, days 2-5
    'shortage': dict(name='Water shortage', supply=.5, tank=.25, moisture=(50, 90)),   # half the quota, a drier start
    'shared-shortage': dict(name='Competing water needs', supply=1.0, tank=1.0, moisture=(44, 48),
                            zone_moisture={'North': (18, 25)}),
}
SCENARIOS = tuple(SCENARIO)
SCENARIO_NAMES = {k: v['name'] for k, v in SCENARIO.items()}
MOISTURE = {k: v['moisture'] for k, v in SCENARIO.items()}
MAX_ADVANCE = 480   # most cycles one request may advance (10 days)
ZONE_HISTORY = 337  # zone-average points kept for the dashboard chart (7 days + the start)
EVENT_LOG = 100     # dashboard events kept (heatwaves, droughts, refills, hand-watering)

@dataclass(frozen=True)
class Config:
    # Moisture is % of available water (AW): 0 = wilting point, 100 = field capacity.
    target: float = 100             # ASSUMPTION: irrigation refills a cell to field capacity
    trigger: float = 60             # REFERENCE: FAO-56 Table 22, tomato depletion fraction p = 0.40
                                    # (water can stress the crop once 40% of AW is used up)
    critical: float = 30            # ASSUMPTION: well past the stress line; served first in shortages
    # Water held by one cell (1 mm of water over 1 m2 = 1 L):
    cell_area_m2: float = 100       # ASSUMPTION: each of the 64 cells is 10 m x 10 m
    root_depth_m: float = .7        # REFERENCE: FAO-56 Table 22, tomato root depth (0.7-1.5 m; shallow end)
    available_water_mm_per_m: float = 160   # REFERENCE: UMN Extension, available water of loam. A stand-in
                                            # for FAO-56 Table 19 that still needs verifying
    sensor_noise: float = 9.375     # ASSUMPTION: METER TEROS 10 accuracy with soil-specific calibration,
                                    # +-0.015 m3/m3 (midpoint of METER's +-0.01-0.02 range; source: METER
                                    # TEROS 10 tech specs, metergroup.com/products/teros-10/teros-10-tech-specs/)
                                    # / 0.16 m3/m3 AW of loam = +-9.375 points, uniform. Worst case: METER's
                                    # generic-calibration +-0.03 m3/m3 = +-18.75 points.
    tick_minutes: int = 30          # ASSUMPTION: decision cycle length
    # Water supply: ASSUMPTION (the farm's daily water quota). A steady inflow into the tank about equal
    # to the farm's average daily water use: 64 plots x 0.09% of AW per cycle x 48 cycles x 112 L = 30,966 L.
    # A heatwave (+10 C, about 20% faster drying) raises use to about 37,000 L a day, above the quota.
    supply_litres_per_day: float = 31_000
    tank_capacity_litres: float = 30_000    # ASSUMPTION: about one day's quota, a buffer for bursts of refills
    delivery_litres_per_hour: float = 4_000   # ASSUMPTION: shared irrigation pump, separate from tank inflow
    emitter_mm_per_hour: float = 3.0          # ASSUMPTION: maximum application depth on one plot
    sensor_bias_share: float = .35           # fixed bias up to this share of the reading-noise magnitude
    soil_dropout_rate: float = .002          # chance a working sensor starts an outage per 30 minutes
    soil_dropout_minutes: int = 90

    @property
    def litres_per_point(self):
        return self.cell_area_m2 * self.root_depth_m * self.available_water_mm_per_m / 100

    @property
    def pump_budget(self):
        return self.delivery_litres_per_hour * self.tick_minutes / 60

    @property
    def plot_budget(self):
        return self.emitter_mm_per_hour * self.cell_area_m2 * self.tick_minutes / 60

class SimulatedSensor:
    def __init__(self, seed):
        self.rng = random.Random(f'{seed}-sensor-faults')
        self.bias = {}
        self.offline = {}

    def read(self, cells, rng, config):
        """Bias persists across cycles. An offline probe returns no reading."""
        bounds = config.sensor_noise * config.sensor_bias_share
        outage_cycles = max(1, round(config.soil_dropout_minutes / config.tick_minutes))
        onset = 1 - (1 - config.soil_dropout_rate) ** (config.tick_minutes / 30)
        readings = {}
        for cell in cells:
            name = cell['id']
            if name not in self.bias:
                self.bias[name] = self.rng.uniform(-bounds, bounds)
            left = self.offline.get(name, 0)
            if not left and self.rng.random() < onset:
                left = outage_cycles
            if left:
                self.offline[name] = left - 1
            noise = rng.uniform(-config.sensor_noise, config.sensor_noise)
            readings[name] = None if left else cell['moisture'] + self.bias[name] + noise
        return readings

class SimulatedIrrigation:
    def apply(self, cells, allocations, config, *, tank=None):
        if allocations.keys() - {cell['id'] for cell in cells}:
            raise ValueError('Irrigation schedule contains an unknown plot')
        limit = config.pump_budget if tank is None else min(config.pump_budget, tank)
        used = sum(allocations.values())
        if used > limit + 1e-8 or any(
                not 0 <= dose <= config.plot_budget + 1e-8 for dose in allocations.values()):
            raise ValueError('Irrigation schedule exceeds delivery capacity')
        drainage = 0.0
        for cell in cells:
            water = cell['moisture'] + allocations.get(cell['id'], 0) / config.litres_per_point
            drainage += max(0.0, water - 100) * config.litres_per_point
            cell['moisture'] = min(100, water)
        return used, drainage


class SimulatedAirSensor:
    """Provide each zone with its own bounded measurement of shared farm weather."""

    temperature_error = 0.5  # degrees Celsius
    humidity_error = 3.0     # relative humidity percentage points

    def __init__(self, seed):
        self.rng = random.Random(f'{seed}-air-sensors')

    def read(self, conditions, expected_temperature, expected_humidity):
        temperature = conditions['temperature'] + self.rng.uniform(-self.temperature_error, self.temperature_error)
        humidity = conditions['humidity'] + self.rng.uniform(-self.humidity_error, self.humidity_error)
        return dict(temperature=temperature, humidity=max(0.0, min(100.0, humidity)),
                    expected_temperature=expected_temperature, expected_humidity=expected_humidity,
                    temperature_error=self.temperature_error, humidity_error=self.humidity_error)


class Farm:
    def __init__(self, scenario='healthy', seed=42, config=None, env=None, agent_config=None, *,
                 policy='baseline', pricing=None):
        if scenario not in SCENARIOS: raise ValueError('Unknown scenario')
        if policy not in POLICIES: raise ValueError('Unknown agent policy')
        if pricing is not None and pricing not in PRICING_MODES: raise ValueError('Unknown pricing mode')
        self.policy = policy
        self.pricing = (pricing or 'current') if policy == 'planning' else 'current'
        self.water_price = None
        self.planner = IrrigationPlanner() if policy == 'planning' else None
        self.diagnostics = ContractNet() if policy != 'baseline' else None
        self.seed = seed
        self.config=config or Config(); self.rng=random.Random(seed)
        self.env=env or EnvironmentConfig(); self.weather=Weather(self.env,self.config.tick_minutes,seed); self.conditions=None
        self.scenario=scenario; self.plan=SCENARIO[scenario]; self.tick=0; self.used=0; self.logs=[]; self.last=[]; self.assessment=None
        self.capacity=self.config.tank_capacity_litres
        self.supply_per_cycle=self.config.supply_litres_per_day*self.plan['supply']*self.config.tick_minutes/(24*60)
        self.tank=self.capacity*self.plan['tank']
        self.initial_water=self.tank; self.added=0; self.manual=0; self.events=[]
        self.supplied=0.0; self.spilled=0.0; self.pump_off_left=0   # litres in from the supply, litres that overflowed
        self.evaporated=0.0; self.rain_kept=0.0   # litres, whole farm, since the start (soil water balance)
        self.irrigation_drainage = 0.0
        self.zone_history=[]   # [tick, average moisture per zone in ZONES order], for the dashboard chart
        self.sensor=SimulatedSensor(seed); self.actuator=SimulatedIrrigation()
        self.crop_water = {}
        self.air_sensor = SimulatedAirSensor(seed)
        self.agent_config=agent_config or AgentConfig()
        zone_agent = POLICIES[policy]
        agent_options = {} if policy == 'baseline' else {'environment': self.env}
        self.agents = [zone_agent(zone, self.agent_config, **agent_options) for zone in ZONES]
        self.manager = ManagerAgent(self.agent_config)
        self.bus=MessageBus(); self.assessments={}
        for name in (MANAGER,*ZONES): self.bus.register(name)
        self.cells=[]; counts={z:0 for z in ZONES}
        field=smooth_field(self.rng,8,8,self.env.smoothing_passes)  # neighbours start with similar moisture
        scales=drying_scales(self.rng,8,8,self.env)                # ...and dry at similar speeds
        zone_moisture = self.plan.get('zone_moisture', {})
        for row in range(8):
            for col in range(8):
                zone=ZONES[(row//4)*2+col//4]; counts[zone]+=1
                low,high=zone_moisture.get(zone, self.plan['moisture'])
                moisture=low+field[row][col]*(high-low)
                self.cells.append(dict(id=f'{zone[0]}-{counts[zone]:02}',zone=zone,row=row,col=col,moisture=moisture,drying_scale=scales[row][col],history=[moisture]))
                self.crop_water[self.cells[-1]['id']] = [0.0, 0.0]
        self.readings=self.sensor.read(self.cells,self.rng,self.config)
        self.record_zones()

    def step(self, *, snapshot=True):
        for at,kind,ticks in self.plan.get('events',()):    # the scenario's scheduled events
            if self.tick==at: self.trigger(kind,ticks=ticks)
        observed_inflow = self.inflow()             # the supply arrives before the Manager plans
        conditions=self.weather.advance(self.tick)  # weather for the coming 30 minutes
        self.readings=self.sensor.read(self.cells,self.rng,self.config)
        cycle=self.tick+1
        # Agents talk only through the bus: Manager broadcasts the tank, zones recommend, Manager decides and replies.
        projection = self.project_water(conditions, observed_inflow) if self.pricing == 'forecast' else None
        self.water_price = self.manager.announce(self.bus, cycle, self.tank, projection=projection)
        if self.policy != 'baseline':
            temperature = self.weather.typical_temperature(self.tick)
            humidity = self.weather.typical_humidity(self.tick)
            drafts = [agent.report_evidence(self.bus, cycle, self.cells, self.readings, self.config,
                                            air=dict(self.air_sensor.read(conditions, temperature, humidity),
                                                     demand_factor=conditions['solar_factor'] * conditions['crop_factor']))
                      for agent in self.agents]
            outlook = self.manager.collect_outlook(
                self.bus, self.tank, observed_inflow, self.supply_per_cycle,
                deliverable=min(self.tank, self.config.pump_budget))
            if self.diagnostics is not None:
                self.investigate(cycle, drafts, outlook)
                outlook['findings'] = diagnose(outlook)
            self.manager.share_outlook(self.bus, cycle, outlook)
            assessments = [a for agent, draft in zip(self.agents, drafts)
                           for a in agent.finalize_proposals(self.bus, cycle, draft, self.config)]
        else:
            outlook = None
            assessments = [a for agent in self.agents
                           for a in agent.act(self.bus, cycle, self.cells, self.readings, self.config)]
        self.assessments = {a['cell']: a for a in assessments}
        review=self.manager.review(self.bus,cycle,self.tank, planner=self.planner,
                                   inflow=observed_inflow, config=self.config)
        self.assessment=review['assessment']   # farm report: problem scope plus shortage reasoning
        if outlook is not None:
            self.assessment['shared_outlook'] = outlook
        before = {cell['id']: cell['moisture'] for cell in self.cells}
        tank_available = self.tank
        used, drainage = self.actuator.apply(self.cells, review['allocations'], self.config, tank=self.tank)
        self.irrigation_drainage += drainage
        self.tank=max(0,self.tank-used); self.used+=used; self.tick=cycle
        self.last=[dict(d,tick=cycle) for d in review['decisions']]
        lpp=self.config.litres_per_point
        for c in self.cells:
            potential = self.drying_rate(c) * conditions['potential_factor']
            c['moisture'], retained, actual = root_zone_step(
                c['moisture'], conditions['rain'], potential, self.config.trigger, self.env.soil_evaporation_share)
            self.evaporated += actual * lpp
            self.rain_kept += retained * lpp
            water = self.crop_water[c['id']]
            water[0] += actual * lpp
            water[1] += potential * lpp
            c['history'].append(c['moisture']); c['history']=c['history'][-60:]
        self.assessment['cycle_report'] = cycle_report(
            self.cells, before, self.assessments, self.last, self.config,
            tank_available=tank_available, tank_remaining=self.tank, irrigation_drainage=drainage,
        )
        self.logs=(self.last+self.logs)[:500]; self.conditions=conditions; self.record_zones()
        if snapshot:
            return self.state()

    def project_water(self, conditions, observed_inflow):
        """Estimate day-ahead demand without using future simulated events or sensor readings."""
        slots = max(1, round(24 * 60 / self.config.tick_minutes))
        heat = conditions['temperature'] - self.weather.typical_temperature(self.tick)
        rain_factor = self.env.rain_drying_factor if conditions['rain'] else 1.0
        reference = self.weather.drying_factor(conditions['temperature']) * rain_factor
        weather_factor = conditions['drying_factor'] / reference if reference > 0 else 1.0
        base = len(self.cells) * self.config.litres_per_point * self.env.base_drying_rate
        scheduled = [sum(doses.values()) for doses in self.planner.pending]
        demands = []
        for offset in range(slots):
            temperature = self.weather.typical_temperature(self.tick + offset) + heat
            replacement = (base * weather_factor * self.weather.drying_factor(temperature) *
                           self.weather.solar_factor(self.tick + offset) * self.weather.crop_factor(self.tick + offset))
            planned = scheduled[offset] if offset < len(scheduled) else 0.0
            # Both estimates account for soil water use, so don't add them together.
            demands.append(max(replacement, planned))
        return project_tank(self.tank, self.capacity, observed_inflow, demands)

    def investigate(self, cycle, drafts, outlook):
        """Run the diagnostic message round before broadcasting the farm outlook."""
        task = self.diagnostics.announce(self.bus, cycle, outlook)
        if task is not None:
            bids = [agent.bid_on_investigation(self.bus, cycle, draft, self.config)
                    for agent, draft in zip(self.agents, drafts)]
            winner = self.diagnostics.award(self.bus, cycle, task)
            for agent, evidence in zip(self.agents, bids):
                agent.report_investigation(self.bus, cycle, evidence)
            self.diagnostics.collect_result(self.bus, cycle, task, winner)
        if self.diagnostics.result is not None:
            outlook['investigation'] = self.diagnostics.result

    def drying_rate(self, cell):
        """Points a cell loses per cycle at mean temperature: farm base rate × the cell's scale.
        The weather's drying factor then adjusts this for heat, rain and drought."""
        return self.env.base_drying_rate*cell['drying_scale']

    def inflow(self):
        """One cycle of the steady supply into the tank, unless the pump has failed. Water beyond
        the tank's capacity overflows and is lost."""
        if self.pump_off_left:
            self.pump_off_left -= 1
            return 0.0
        room=self.capacity-self.tank; got=min(room,self.supply_per_cycle)
        self.tank+=got; self.supplied+=got; self.spilled+=self.supply_per_cycle-got
        return self.supply_per_cycle

    def refill(self, amount=None):
        """Top up the shared tank by hand, up to its capacity; defaults to the dashboard's size."""
        amount=self.env.refill_litres if amount is None else amount
        if not 0 < amount <= 1_000_000: raise ValueError('Refill must be between 0 and 1,000,000 L')
        got=min(amount,self.capacity-self.tank)
        self.tank+=got; self.added+=got
        self.log_event('refill',f'Topped up the tank by {got:,.0f} L' + ('' if got==amount else f' (it was nearly full; {amount-got:,.0f} L did not fit)'))

    def record_zones(self):
        """Append each zone's average true moisture at the current tick (for the zone chart)."""
        avg=lambda z:sum(c['moisture'] for c in self.cells if c['zone']==z)/sum(c['zone']==z for c in self.cells)
        self.zone_history=(self.zone_history+[[self.tick]+[avg(z) for z in ZONES]])[-ZONE_HISTORY:]

    def log_event(self, kind, text, cell=None, until=None):
        """Record a dashboard event; `until` is the tick a timed event (heatwave, drought) ends."""
        self.events=([dict(tick=self.tick,kind=kind,cell=cell,text=text,until=until)]+self.events)[:EVENT_LOG]

    def trigger(self, kind, cell=None, ticks=None):
        """Apply a dashboard event immediately. Cell events need a cell id; `ticks` overrides a
        heatwave's or drought's length (used by scheduled scenario events)."""
        if kind not in EVENTS: raise ValueError('Unknown event')
        e=self.env
        until=None
        if kind=='heatwave':
            n=e.heatwave_ticks if ticks is None else ticks
            self.weather.start_heatwave(n); until=self.tick+n
            text=f'Heatwave: +{e.heatwave_extra_temp:g} °C for {n*self.config.tick_minutes/60:g} h'
        elif kind=='pump':
            self.pump_off_left=e.pump_failure_ticks; until=self.tick+e.pump_failure_ticks
            text=f'Pump failure: no supply into the tank for {e.pump_failure_ticks*self.config.tick_minutes/60:g} h'
        elif kind=='drought':
            n=e.drought_ticks if ticks is None else ticks
            self.weather.start_drought(n); until=self.tick+n
            text=f'Drought: no rain for {n*self.config.tick_minutes/60:g} h'
        else:
            c=next((c for c in self.cells if c['id']==cell),None)
            if c is None: raise ValueError('Unknown cell')
            c['moisture']=min(100,c['moisture']+e.manual_water_litres/self.config.litres_per_point)
            self.manual+=e.manual_water_litres; text=f'{cell} hand-watered (+{e.manual_water_litres:,.0f} L, outside the tank)'
        self.log_event(kind,text,cell,until)

    def advance(self, cycles=1):
        """Run several cycles in a row (for fast playback and 'skip a day'); same result as
        calling step() that many times."""
        if isinstance(cycles,bool) or not isinstance(cycles,int) or not 1<=cycles<=MAX_ADVANCE:
            raise ValueError(f'Cycles must be a whole number from 1 to {MAX_ADVANCE}')
        for _ in range(cycles): self.step(snapshot=False)
        return self.state()

    def state(self):
        yields = [relative_yield(actual, potential, self.env.yield_response)
                  for actual, potential in self.crop_water.values() if potential > 0]
        return dict(tick=self.tick,scenario=self.scenario,scenarios=SCENARIO_NAMES,policy=self.policy,
            pricing=self.pricing,water_price=self.water_price,tank=self.tank,used=self.used,added=self.added,manual=self.manual,events=self.events,
            capacity=self.capacity,supply_per_day=self.supply_per_cycle*(24*60)/self.config.tick_minutes,supplied=self.supplied,spilled=self.spilled,pump_off_left=self.pump_off_left,
            evaporated=self.evaporated,rain_kept=self.rain_kept,irrigation_drainage=self.irrigation_drainage,
            yield_index=sum(yields) / len(yields) if yields else None,
            zone_names=ZONES,zone_history=self.zone_history,
            seed=self.seed, simulation_model='flow-limited',
            config=dict(asdict(self.config), litres_per_point=self.config.litres_per_point),
            agent_config=asdict(self.agent_config),
            cells=[dict(c,reading=self.readings[c['id']],plan=self.assessments.get(c['id'])) for c in self.cells],
            messages=[{k:m[k] for k in ('id','first_cycle','cycle','repeats','sender','recipient','kind','text')} for m in self.bus.feed[:150]],
            environment=asdict(self.env),weather=self.weather.now(self.tick),last_conditions=self.conditions,
            requests=self.last,logs=self.logs,assessment=self.assessment,zones=[dict(name=z,
                stressed=bool(self.assessment) and z in self.assessment['stressed'],
                critical=sum(c['moisture']<self.config.critical for c in self.cells if c['zone']==z),
                requested=sum(r['amount'] for r in self.last if r['zone']==z),
                allocated=sum(r['allocated'] for r in self.last if r['zone']==z)) for z in ZONES])
