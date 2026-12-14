"""Compare feasible irrigation schedules and revise the unexecuted part each cycle."""

HORIZON_MINUTES = 240
EPSILON = 1e-8


def projected_moisture(level, dose, rate, litres_per_point):
    return max(0.0, min(100.0, level + dose / litres_per_point + rate))


class IrrigationPlanner:
    def __init__(self):
        self.pending = []
        self.expected_inflow = None

    def plan(self, requests, cycle, tank, inflow, config, allocate):
        slots = max(1, round(HORIZON_MINUTES / config.tick_minutes))
        plots = {request['cell']: request for request in requests}
        candidates = [
            ('Protect early', self.build(requests, slots, tank, inflow, config, allocate, look_ahead=False)),
            ('Prioritize forecast risk', self.build(requests, slots, tank, inflow, config, allocate, look_ahead=True)),
        ]
        previous = (self.pending + [{}] * slots)[:slots]
        reason = 'First schedule for this run.'
        status = 'created'
        if self.expected_inflow is not None:
            reason = 'Updated using the latest plot forecasts and available water.'
            status = 'updated'
            if self.feasible(previous, plots, tank, inflow, config):
                candidates.insert(0, ('Continue previous schedule', previous))
            else:
                status = 'repaired'
                reason = ('Observed inflow fell. The remaining schedule no longer fits the updated water budget or requests.'
                          if inflow < self.expected_inflow else
                          'The remaining schedule no longer fits the latest water budget or plot requests.')

        ranked = [(name, schedule, self.score(schedule, plots, config)) for name, schedule in candidates]
        name, schedule, _ = min(ranked, key=lambda candidate: candidate[2])
        if name == 'Continue previous schedule':
            status, reason = 'retained', 'The remaining schedule is feasible and still best fits the latest forecasts.'
        self.pending = schedule[1:]
        self.expected_inflow = inflow

        remaining = tank
        steps = []
        for offset, doses in enumerate(schedule):
            remaining = min(config.tank_capacity_litres, remaining + inflow) if offset else remaining
            by_zone = {}
            for cell, litres in doses.items():
                zone = plots[cell]['zone']
                by_zone[zone] = by_zone.get(zone, 0.0) + litres
            total = sum(doses.values())
            remaining = max(0.0, remaining - total)
            steps.append(dict(cycle=cycle + offset, litres=total, zones=by_zone, tank_after=remaining))
        summary = dict(status=status, reason=reason, strategy=name, inflow_per_cycle=inflow, steps=steps)
        if status == 'repaired':
            summary['previous_pending_litres'] = sum(sum(doses.values()) for doses in previous)
        return schedule[0], summary

    @staticmethod
    def build(requests, slots, tank, inflow, config, allocate, *, look_ahead):
        """Allocate only remaining requested water, capped by each cycle's projected tank."""
        pending = [dict(request) for request in requests]
        schedule = []
        levels = {request['cell']: request['level'] for request in requests}
        for offset in range(slots):
            available = min(config.tank_capacity_litres, tank + inflow) if offset else tank
            wanted = []
            for request in pending:
                if offset:
                    request.pop('current_cap', None)
                priority, amount = request['priority'], request['amount']
                if look_ahead and priority == 'normal':
                    projected = levels[request['cell']] + request['rate'] * (slots - offset)
                    if projected < request.get('critical', config.critical):
                        priority = 'critical'
                    else:
                        amount /= slots - offset
                proposal = dict(request, priority=priority, amount=amount)
                if 'minimum_dose' in request:
                    level = levels[request['cell']]
                    forecast = max(0.0, level + request['rate'] * 2)
                    loss = max(0.0, -request['rate'])
                    trigger = request['trigger']
                    proposal.update(level=level, forecast=forecast,
                                    priority='critical' if min(level, forecast) < request['critical'] else priority,
                                    minimum_dose=min(amount, max(0, trigger + loss - forecast) * request['litres_per_point']),
                                    stress=max(0, (trigger - min(level, forecast)) / trigger),
                                    deadline_cycles=0 if level <= trigger else ((level - trigger) / loss if loss > 1e-8 else None))
                wanted.append(proposal)
            doses = {cell: litres for cell, litres in allocate(wanted, available, config).items() if litres > EPSILON}
            tank = max(0.0, available - sum(doses.values()))
            for request in pending:
                cell = request['cell']
                dose = doses.get(cell, 0.0)
                request['amount'] = max(0.0, request['amount'] - dose)
                levels[cell] = projected_moisture(levels[cell], dose, request['rate'], request.get('litres_per_point', config.litres_per_point))
            schedule.append(doses)
        return schedule

    @staticmethod
    def feasible(schedule, plots, tank, inflow, config):
        remaining = {cell: request['amount'] for cell, request in plots.items()}
        for offset, doses in enumerate(schedule):
            if offset:
                tank = min(config.tank_capacity_litres, tank + inflow)
            if sum(doses.values()) > min(tank, config.pump_budget) + EPSILON:
                return False
            for cell, litres in doses.items():
                if cell not in remaining or litres > min(remaining[cell], config.plot_budget) + EPSILON:
                    return False
                if offset == 0 and litres > plots[cell].get('current_cap', config.plot_budget) + EPSILON:
                    return False
                remaining[cell] -= litres
            tank -= sum(doses.values())
        return True

    @staticmethod
    def score(schedule, plots, config):
        """Rank schedules by projected critical stress, dry stress, then litres used."""
        moisture = {cell: request['level'] for cell, request in plots.items()}
        critical = dry = water = 0.0
        for doses in schedule:
            water += sum(doses.values())
            for cell, request in plots.items():
                moisture[cell] = projected_moisture(moisture[cell], doses.get(cell, 0.0),
                                                    request['rate'], request.get('litres_per_point', config.litres_per_point))
                critical += (max(0.0, request.get('critical', config.critical) - moisture[cell]) / request.get('critical', config.critical)) ** 2
                dry += (max(0.0, request.get('trigger', config.trigger) - moisture[cell]) / request.get('trigger', config.trigger)) ** 2
        return critical, dry, water
