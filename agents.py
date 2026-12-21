"""The agents. Zone agents forecast and recommend; the Manager is the only one that decides.
They communicate only through the message bus.

Moisture is % of available water (0 = wilting point, 100 = field capacity). Every number in
AgentConfig is labelled REFERENCE or ASSUMPTION. Water cost is measured as a share of the
cell's available water, so decisions don't depend on how many litres a point is.
"""
from dataclasses import asdict, dataclass
from forecast import TrendForecaster
from pricing import forecast_price, level_scarcity
from crop_profiles import proposal_needs
from math import ceil
from outcomes import OutcomeMonitor
from units import amount_text, volume_text
from negotiation import KIND as NEGOTIATION, opening_offer, respond, send as send_negotiation

MANAGER = 'Manager'
OPTIONS = {'wait': 'Wait', 'part': 'Part of the gap', 'full': 'Full gap', 'protect': 'Protective dose'}


@dataclass(frozen=True)
class AgentConfig:
    # --- Forecasting: ASSUMPTIONS ---
    forecast_minutes: int = 60      # how far ahead zone agents look
    forecast_window: int = 96       # readings per cell kept for the trend (2 days); long enough that
                                    # +-9.4 points of sensor noise doesn't dominate a 0.09/cycle trend
    min_trend_readings: int = 48    # 1 day; a slope from fewer readings is mostly noise (from 8 readings
                                    # it is off by ~1.7 points/cycle vs ~0.09 real drying), so use their average
    min_readings: int = 4           # readings before a zone recommends anything, unless already critical
    # --- Zone utility: weights from the project deck (ASSUMPTION); each term is scaled 0..1 ---
    benefit_weight: float = .5      # share of the cell's available water restored (only below the trigger)
    urgency_weight: float = .3      # stress avoided: how far below the trigger, counted double below critical
    cost_weight: float = .2         # share of the cell's available water used, times the scarcity price
    scarcity_price: float = 2.0     # ASSUMPTION: water's price rises from 1x (plentiful) to 3x (empty tank)
    part_fraction: float = .5       # ASSUMPTION: share of the gap in the "part of the gap" option
    # --- Manager's scarcity signal ---
    comfortable_tank: float = 30_000   # ASSUMPTION: litres; a full tank (Config.tank_capacity_litres) counts as plentiful
    delivery_horizon_cycles: int = 8   # ASSUMPTION: 4 h; the pump is fully scarce when the farm's deficit to the
                                       # stress line would take this long to deliver
    # --- Problem scope and urgency: ASSUMPTION (project design) ---
    stressed_share: float = .25     # a zone is stressed when MORE than this share of its cells (> 4 of 16)
                                    # is estimated below the trigger
    farm_wide_zones: int = 3        # this many stressed zones or more = farm-wide problem; 1-2 = local
    critical_stress_weight: float = 2   # in urgency, points below the critical level count double


class ZoneAgent:
    """Watches one zone: forecasts each cell, scores its options, recommends to the Manager."""

    def __init__(self, name, agent_config=None, forecaster=None, *, crop_name='Tomato'):
        self.name = name
        self.unit = 'L'          # volume unit in messages; the pot agents use mL
        self.crop_name = crop_name
        self.ac = agent_config or AgentConfig()
        self.forecaster = forecaster or TrendForecaster(self.ac.min_trend_readings)   # any Forecaster
        self.memory = {}         # cell id -> [(reading, irrigation points since previous reading)]
        self.predictions = {}    # cell id -> estimated level and trend before new observations
        self.pending = {}        # cell id -> approved points not yet seen in a reading
        self.price = 1.0         # water price multiplier from the Manager's latest broadcast
        self.outcome_monitor = OutcomeMonitor()
        self.latest_assessments = {}

    def act(self, bus, cycle, cells, readings, config):
        """One cycle: read the inbox, assess every cell, send recommendations and a zone status.
        Returns the assessments so the dashboard can show each cell's forecast and scores."""
        self.read_inbox(bus, config)
        mine, assessments = self.assess_zone(cycle, cells, readings, config)
        self.publish_recommendations(bus, cycle, mine, assessments, config)
        return assessments

    def assess_zone(self, cycle, cells, readings, config, **context):
        mine = [cell for cell in cells if cell['zone'] == self.name]
        assessments = [self.assess_cell(cell['id'], readings[cell['id']], config, cycle=cycle, **context)
                       for cell in mine]
        for assessment in assessments:
            outcome = self.outcome_monitor.results.get(assessment['cell'])
            if outcome:
                assessment['outcome'] = dict(outcome, checked_at=cycle)
                if outcome['investigation'] and assessment['amount'] > 0:
                    assessment['original_amount'] = assessment['amount']
                    assessment['amount'] = min(assessment['amount'], config.plot_budget * .25)
                    assessment['response_check'] = True
                    reason = 'Repeated irrigation-response shortfalls: use a small test dose and inspect the emitter, probe, and drying conditions.'
                    assessment['rationale'] += ' ' + reason
                    if 'bdi' in assessment:
                        assessment['bdi']['intention']['reason'] += ' ' + reason
            assessment.update(crop=self.crop_name, **proposal_needs(assessment, config))
        self.latest_assessments = {a['cell']: a for a in assessments}
        return mine, assessments

    def publish_recommendations(self, bus, cycle, mine, assessments, config):
        recommendations = [a for a in assessments if a['option'] != 'wait']
        for r in recommendations:
            bus.send(cycle, self.name, MANAGER, 'recommendation', r,
                     f"{r['cell']} ({self.crop_name}): {OPTIONS[r['option']].lower()}, {volume_text(r['amount'], self.unit)} ({r['priority']}). "
                     f"Forecast {r['forecast']:.1f}% in 1 h; stress line {config.trigger:g}%. "
                     f"Protective need {volume_text(r.get('minimum_dose', 0), self.unit)}.", topic=r['cell'], signature=r['option'])
        levels = {a['cell']: a['level'] for a in assessments}
        status = self.zone_status(mine, levels, config, len(recommendations))
        bus.send(cycle, self.name, MANAGER, 'zone-status', status,
                 f"{status['cells']} cells checked, {status['dry']} estimated below {config.trigger:g}%"
                 f"{' (stressed)' if status['stressed'] else ''}. {len(recommendations)} recommendations.")
        checks = [a['outcome'] for a in assessments if a.get('outcome', {}).get('status') in ('suspect', 'investigate', 'recovered')]
        if checks:
            bus.send(cycle, self.name, MANAGER, 'irrigation-outcome', dict(zone=self.name, checks=checks),
                     f"{self.name}: {len(checks)} irrigation response checks need review. "
                     'Moisture evidence alone does not identify a cause.', signature=tuple((c['cell'], c['status']) for c in checks))

    def respond_to_offer(self, bus, cycle, config):
        for message in bus.receive(self.name, NEGOTIATION):
            body = message['body']
            if body['phase'] != 'offer':
                continue
            requests = [self.latest_assessments[cell] for cell in body['offers'] if cell in self.latest_assessments]
            replies = respond(requests, body['offers'], config, body['peer_shortfall'], unit=self.unit)
            for reply in replies:
                reply['review_at'] = cycle + 1
                self.latest_assessments[reply['cell']]['negotiation'] = reply
            counts = {action: sum(r['action'] == action for r in replies) for action in ('accept', 'counter', 'defer')}
            send_negotiation(bus, cycle, self.name, MANAGER, body['conversation'], 'response',
                             f"{self.name}: accept {counts['accept']}, counter {counts['counter']}, defer {counts['defer']} plot offers. "
                             'Deferred requests return next cycle; future water is not reserved.', replies=replies)

    def read_inbox(self, bus, config):
        """Take in the Manager's tank broadcast and last cycle's decisions."""
        for m in bus.receive(self.name):
            if m['kind'] == 'tank-status':
                self.price = m['body']['price']
            elif m['kind'] == 'decision':
                self.pending[m['body']['cell']] = m['body']['allocated'] / config.litres_per_point

    def observe(self, cell, reading, config):
        """Update the reading history and return the current and projected moisture."""
        history = self.memory.setdefault(cell, [])
        irrigation_since_reading = self.pending.pop(cell, 0.0)
        prior_rate = self.predictions.get(cell, (0.0, 0.0))[1]
        self.outcome_monitor.check(cell, reading, irrigation_since_reading, prior_rate, config.sensor_noise)
        if reading is None:
            level, rate = self.predictions.get(cell, (config.trigger, 0.0))
            substitute = max(0.0, min(100.0, level + rate + irrigation_since_reading))
        else:
            substitute = reading
        history.append((substitute, irrigation_since_reading))
        del history[:-self.ac.forecast_window]
        readings, irrigation = [r for r, _ in history], [w for _, w in history[1:]]
        horizon = max(1, round(self.ac.forecast_minutes / config.tick_minutes))
        level = self.forecaster.predict(readings, irrigation, 0)
        forecast = self.forecaster.predict(readings, irrigation, horizon)
        self.predictions[cell] = level, (forecast - level) / horizon
        return dict(cell=cell, zone=self.name, reading=reading, level=level, forecast=forecast,
                    rate=(forecast - level) / horizon, readings=len(history),
                    priority='critical' if min(level, forecast) < config.critical else 'normal')

    def assess_cell(self, cell, reading, config, *, cycle=None):
        """Pick the best-scoring option under the baseline policy."""
        assessment = self.observe(cell, reading, config)
        forecast = assessment['forecast']
        warming_up = assessment['readings'] < self.ac.min_readings and assessment['priority'] != 'critical'
        gap = max(0.0, config.target - forecast) * config.litres_per_point   # litres to reach target
        litres = {'wait': 0.0, 'part': gap * self.ac.part_fraction, 'full': gap} if gap and not warming_up else {'wait': 0.0}
        options = {k: dict(litres=v, utility=self.utility(forecast, v, config)) for k, v in litres.items()}
        choice = max(options, key=lambda k: options[k]['utility'])   # ties keep the earlier, cheaper option
        assessment.update(option=choice, amount=options[choice]['litres'],
                          utility=options[choice]['utility'], options=options, warming_up=warming_up)
        assessment['rationale'] = self.rationale(assessment)
        return assessment

    def utility(self, forecast, litres, config):
        """Score of adding `litres` now, relative to waiting (0 = wait):
        0.5 x benefit + 0.3 x urgency - 0.2 x cost, each term scaled 0..1."""
        if not litres:
            return 0.0
        points = litres / config.litres_per_point
        after = min(100.0, forecast + points)
        # Benefit: share of the available water restored. Above the trigger the crop isn't
        # stressed (FAO-56 readily available water), so topping up there earns nothing.
        benefit = (min(after, config.target) - forecast) / 100 if forecast < config.trigger else 0.0
        urgency = self.stress(forecast, config) - self.stress(after, config)   # stress avoided
        cost = points / 100 * self.price               # share of available water used, priced by scarcity
        return self.ac.benefit_weight * benefit + self.ac.urgency_weight * urgency - self.ac.cost_weight * cost

    def stress(self, moisture, config):
        """0 at or above the trigger, rising to 1 at the wilting point; points below critical count
        `critical_stress_weight` times (double by default)."""
        extra = self.ac.critical_stress_weight - 1
        below = max(0.0, config.trigger - moisture) + extra * max(0.0, config.critical - moisture)
        return min(1.0, below / (config.trigger + extra * config.critical))

    def rationale(self, a):
        """One readable sentence explaining the chosen option."""
        head = f"Estimate {a['level']:.1f}%, forecast {a['forecast']:.1f}% in 1 h ({a['rate']:+.2f} per cycle)"
        others = ', '.join(f"{OPTIONS[k].lower()} {v['utility']:.2f}" for k, v in a['options'].items() if k != a['option'])
        if a['warming_up']:
            return f"{head}; only {a['readings']} readings so far, waiting for {self.ac.min_readings} before acting."
        if not others:
            return f'{head}; at or above target, no water needed.'
        if a['option'] == 'wait':
            return f'{head}; waiting scores best (0.00 vs {others}).'
        critical = '; critical' if a['priority'] == 'critical' else ''
        return f"{head}{critical}. {OPTIONS[a['option']]} scores {a['utility']:.2f} vs {others}."

    def zone_status(self, cells, levels, config, recommendations=0):
        """Stressed flag: more than a quarter of the zone's cells are estimated below the trigger."""
        dry = sum(levels[c['id']] < config.trigger for c in cells)
        return dict(zone=self.name, crop=self.crop_name, trigger=config.trigger, cells=len(cells), dry=dry, stressed=dry > len(cells) * self.ac.stressed_share,
                    recommendations=recommendations)


class ManagerAgent:
    """The only decision-maker: announces the tank, reviews recommendations, replies with reasons."""

    def __init__(self, agent_config=None):
        self.ac = agent_config or AgentConfig()
        self.unit = 'L'           # volume unit in messages; the pot agents use mL
        self.track_waits = True   # False when the caller keeps its own waiting record (the pots)
        self.wait_cycles = {}
        self.stress_history = {}
        self.delivery_scarcity = 0.0   # from the zones' last evidence reports; stays 0 for the baseline policy

    def announce(self, bus, cycle, tank, *, projection=None):
        """Broadcast the tank level and the water price multiplier zones should weigh this cycle.
        Water is scarce when the tank is low or when the zones' combined deficit exceeds what the
        pump can deliver soon, whichever is greater."""
        scarcity = level_scarcity(tank, self.ac.comfortable_tank)
        price = 1 + self.ac.scarcity_price * scarcity
        signal = dict(tank=tank, scarcity=scarcity, price=price, reason='current-level',
                      delivery_scarcity=self.delivery_scarcity)
        if projection is not None:
            price, reason = forecast_price(tank, projection, self.ac.comfortable_tank, self.ac.scarcity_price)
            signal.update(price=price, reason=reason, projection=asdict(projection))
        delivery_price = 1 + self.ac.scarcity_price * self.delivery_scarcity
        if self.delivery_scarcity > 1e-8 and delivery_price > price + 1e-8:
            price = delivery_price
            signal.update(price=price, scarcity=max(scarcity, self.delivery_scarcity), reason='delivery-limit')
        descriptions = {
            'current-level': 'Price uses the current tank level.',
            'shortfall': 'The next 24 hours are projected to have unmet demand.',
            'overflow': 'Overflow is projected with no sustained drop in reserves.',
            'projected-reserve': 'Price takes the lowest projected tank balance into account.',
            'delivery-limit': 'The zones need more water than the pump can deliver in the next few hours.',
        }
        bus.send(cycle, MANAGER, 'all', 'tank-status', signal,
                 f"Tank {volume_text(tank, self.unit)}. Water price ×{price:.2f}. {descriptions[signal['reason']]}")
        return signal

    def collect_outlook(self, bus, tank, observed_inflow, scheduled_inflow, *, deliverable):
        """Combine the current zone reports before receiving final proposals."""
        reports = [m['body'] for m in bus.receive(MANAGER) if m['kind'] == 'zone-evidence']
        deficit = sum(r.get('deficit', 0.0) for r in reports)
        capacity = deliverable * self.ac.delivery_horizon_cycles
        # Used in the next announcement: the price is set before this cycle's reports arrive.
        self.delivery_scarcity = min(1.0, deficit / capacity) if capacity > 1e-8 else (1.0 if deficit else 0.0)
        scope = self.assess(reports)
        affected = scope['stressed']
        drying_zones = [r['zone'] for r in reports if r['drying_plots']]
        short_inflow = observed_inflow < scheduled_inflow - 1e-8
        if affected:
            message = f"{scope['message']} The reports identify where soil is dry. Its cause is undetermined."
        else:
            message = 'No zone meets the farm’s stress criterion.'
        if drying_zones:
            message += f" Downward moisture trends reported in {', '.join(drying_zones)}."
        if short_inflow:
            message += (f' Tank supply is below schedule: {volume_text(observed_inflow, self.unit)} received '
                        f'of {volume_text(scheduled_inflow, self.unit)} expected this cycle.')
        return dict(
            scope=scope['level'], affected_zones=affected, message=message, reports=reports,
            tank=tank, deliverable=deliverable, urgent_demand=sum(r['urgent_demand'] for r in reports),
            urgent_deliverable=sum(r['urgent_deliverable'] for r in reports),
            observed_inflow=observed_inflow, scheduled_inflow=scheduled_inflow,
        )

    def share_outlook(self, bus, cycle, outlook):
        findings = outlook.get('findings', [])
        message = outlook['message']
        if findings:
            message += ' Findings: ' + '; '.join(finding['label'] for finding in findings) + '.'
        bus.send(cycle, MANAGER, 'all', 'shared-outlook', outlook, message)

    def review(self, bus, cycle, tank, *, planner=None, inflow=0.0, config=None, negotiate=None):
        """Read this cycle's recommendations and zone statuses, decide each one, reply to each zone."""
        recommendations, statuses = self.read_proposals(bus)
        negotiation = None
        if negotiate is not None and recommendations:
            negotiation = self.negotiate(bus, cycle, recommendations, tank, config, negotiate)
        return self.conclude(bus, cycle, tank, recommendations, statuses, negotiation,
                             planner=planner, inflow=inflow, config=config)

    def read_proposals(self, bus):
        """This cycle's requests, with how long each has waited, and the zone statuses."""
        inbox = bus.receive(MANAGER)
        recommendations = [m['body'] for m in inbox if m['kind'] == 'recommendation']
        for request in recommendations:
            request['deferred_cycles'] = self.wait_cycles.get(request['cell'], 0)
            request['accumulated_stress'] = self.stress_history.get(request['cell'], 0.0)
        return recommendations, [m['body'] for m in inbox if m['kind'] == 'zone-status']

    def conclude(self, bus, cycle, tank, recommendations, statuses, negotiation, *, planner=None, inflow=0.0, config=None):
        """Allocate, decide every request and reply to each zone."""
        summary = None
        if planner is None:
            allocations = self.allocate(recommendations, tank, config)
        else:
            allocations, summary = planner.plan(recommendations, cycle, tank, inflow, config, self.allocate)
            bus.send(cycle, MANAGER, 'all', 'irrigation-plan', summary,
                     f"{summary['status'].capitalize()} plan: {summary['reason']}",
                     signature=(summary['status'], summary['strategy'], summary['reason']))
        decisions = [self.decide(r, allocations.get(r['cell'], 0.0), tank) for r in recommendations]
        if summary is not None:
            for decision in decisions:
                if decision['status'] == 'approved':
                    decision['reason'] = 'Approved in full for the current step of the schedule.'
                elif decision['status'] == 'adjusted':
                    decision['reason'] = 'The schedule authorizes a smaller dose this step.'
                else:
                    decision['reason'] = 'The schedule authorizes no water for this plot this step.'
        if config is not None:
            pump_limited = tank > config.pump_budget and sum(allocations.values()) >= config.pump_budget - 1e-8
            for decision in decisions:
                if decision['status'] != 'approved':
                    decision['pending'] = max(0.0, decision['amount'] - decision['allocated'])
                    if decision['allocated'] >= config.plot_budget - 1e-8:
                        decision['reason'] = 'This plot reached its delivery limit for the cycle.'
                    elif pump_limited:
                        decision['reason'] = 'The shared pump reached its delivery limit for the cycle.'
        for d in decisions:
            cell = d['cell']
            if self.track_waits:
                self.wait_cycles[cell] = self.wait_cycles.get(cell, 0) + 1 if d['allocated'] < min(d['amount'], d.get('minimum_dose', d['amount'])) - 1e-8 else 0
            self.stress_history[cell] = self.stress_history.get(cell, 0.0) + d.get('stress', 0.0)
            if 'minimum_dose' in d:
                d['reason'] = self.explain(d, tank, config)
            if d.get('negotiation_action'):
                d['reason'] += f" Negotiation response: {d['negotiation_action']}; reconsider unmet needs next cycle."
            bus.send(cycle, MANAGER, d['zone'], 'decision', d,
                     f"{d['cell']}: {d['status']} {amount_text(d['allocated'], self.unit)} of {volume_text(d['amount'], self.unit)}. {d['reason']}",
                     topic=d['cell'], signature=(d['status'], d['priority'], bool(d.get('minimum_dose'))) if 'minimum_dose' in d else (d['status'], d['reason']))   # repeats fold in the feed
        assessment = dict(self.assess(statuses), shortage=self.explain_shortage(
            recommendations, {d['cell']: d['allocated'] for d in decisions}, tank, config))
        if any('minimum_dose' in r for r in recommendations):
            assessment['allocation_policy'] = ('Protect severe stress first; then approaching crop stress by deadline and benefit per litre. '
                                               'Previous deferrals break close ties. Optional refills use remaining capacity. No crop has a fixed rank.')
        if negotiation is not None:
            for row in negotiation['plots']:
                row['allocated'] = allocations.get(row['cell'], 0.0)
                row['change'] = row['allocated'] - row['offered']
                row['minimum_met'] = row['allocated'] + 1e-8 >= row['minimum']
            for zone in dict.fromkeys(r['zone'] for r in recommendations):   # agent order, repeatable
                rows = [r for r in negotiation['plots'] if r['zone'] == zone]
                send_negotiation(bus, cycle, MANAGER, zone, negotiation['conversation'], 'confirm',
                                 f"Confirmed {volume_text(sum(r['allocated'] for r in rows), self.unit)} for {zone} this cycle. "
                                 'This replaces the provisional offer; unmet needs are reconsidered next cycle.', plots=rows)
            assessment['negotiation'] = negotiation
        if summary is not None:
            assessment['irrigation_plan'] = summary
        return dict(decisions=decisions, allocations=allocations, assessment=assessment)

    def explain(self, d, tank, config):
        """Why a crop request got the water it did."""
        deadline = d['deadline_cycles']
        timing = 'already at its stress line' if deadline == 0 else ('no falling trend' if deadline is None else f'estimated stress in {deadline * config.tick_minutes / 60:.1f} h')
        rule = ('Severe crop stress: protective water first.' if d['priority'] == 'critical' else
                'Protective need ranked by deadline and stress reduction per litre.' if d['minimum_dose'] > 0 else
                'Optional refill after protective needs.')
        return (f"{d['crop']}: {timing}; protection {volume_text(d['minimum_dose'], self.unit)}. {rule} "
                f"Authorized {volume_text(d['allocated'], self.unit)}. " +
                ('The tank is empty.' if tank <= 1e-8 else
                 'Plot delivery limit reached.' if config and d['allocated'] >= config.plot_budget - 1e-8 else
                 'Available delivery went to higher-ranked needs.' if d['allocated'] < d['amount'] - 1e-8 else 'Request covered.'))

    def opening_offers(self, requests, tank, config):
        return opening_offer(requests, tank, config)

    def negotiate(self, bus, cycle, requests, tank, config, ask_zones):
        conversation = self.send_offers(bus, cycle, requests, tank, config)
        ask_zones()
        return self.read_responses(bus, cycle, conversation, requests, config)

    def send_offers(self, bus, cycle, requests, tank, config):
        offers = self.opening_offers(requests, tank, config)
        conversation = f'water-{cycle}'
        deficits = {r['cell']: max(0.0, min(r['minimum_dose'], r['amount'], config.plot_budget) - offers[r['cell']]) for r in requests}
        for zone in dict.fromkeys(r['zone'] for r in requests):
            mine = [r for r in requests if r['zone'] == zone]
            peer_shortfall = sum(deficits[r['cell']] for r in requests if r['zone'] != zone)
            send_negotiation(bus, cycle, MANAGER, zone, conversation, 'offer',
                             f"Provisional offer to {zone}: {volume_text(sum(offers[r['cell']] for r in mine), self.unit)}. "
                             'Accept, counter with a protective need, or defer an optional refill.',
                             offers={r['cell']: offers[r['cell']] for r in mine}, peer_shortfall=peer_shortfall)
        return conversation

    def read_responses(self, bus, cycle, conversation, requests, config):
        by_cell = {r['cell']: r for r in requests}
        rows = []
        for message in bus.receive(MANAGER, NEGOTIATION):
            if message['body']['conversation'] != conversation or message['body']['phase'] != 'response':
                continue
            for reply in message['body']['replies']:
                request = by_cell.get(reply['cell'])
                if request is None or request['zone'] != message['sender']:
                    continue
                request['current_cap'] = max(0.0, min(reply['current_cap'], request['amount'], config.plot_budget))
                request['negotiation_action'] = reply['action']
                rows.append(dict(reply, zone=request['zone'], crop=request['crop'], desired=request['amount']))
        return dict(conversation=conversation, cycle=cycle, plots=rows,
                    rule='One offer and response round. Confirmations alone authorize watering; next-cycle review is not a reservation.')

    def decide(self, rec, allocated, tank):
        """Label one recommendation approved, adjusted or rejected, with the Manager's reason."""
        normal = rec['priority'] == 'normal'
        if abs(allocated - rec['amount']) < 1e-8:
            status, reason = 'approved', f"Approved: enough water for every {rec['priority']} recommendation."
        elif allocated > 1e-8:
            status = 'adjusted'
            reason = ('Adjusted: critical needs served first; normal recommendations share what is left in proportion.'
                      if normal else 'Adjusted: critical recommendations share the available water in proportion.')
        else:
            status = 'rejected'
            reason = 'Rejected: the tank is empty.' if tank <= 1e-8 else 'Rejected: critical needs used all available water.'
        return dict(rec, allocated=allocated, status=status, reason=reason)

    def assess(self, reports):
        """farm_wide_zones or more stressed zones (3-4 by default): farm-wide; fewer: local; none: normal."""
        stressed=[r['zone'] for r in reports if r['stressed']]
        if len(stressed) >= self.ac.farm_wide_zones:
            level='farm-wide'
            message=(f'Farm-wide: all {len(reports)} zones stressed.' if len(stressed)==len(reports)
                     else f'Farm-wide: {len(stressed)} of {len(reports)} zones stressed ({", ".join(stressed)}).')
        elif stressed:
            level='local'; message=f'Local problem: {", ".join(stressed)}.'
        else:
            level='normal'; message='Normal: no zones stressed.'
        return dict(level=level, stressed=stressed, message=message)

    def allocate(self, requests, tank, config=None):
        if requests and all('minimum_dose' in r for r in requests):
            return self.allocate_crop_needs(requests, tank, config)
        allocations = {r['cell']: 0.0 for r in requests}
        remaining = min(tank, config.pump_budget) if config else tank
        plot_limit = config.plot_budget if config else float('inf')
        for priority in ('critical', 'normal'):
            group = [r for r in requests if r['priority']==priority]
            total = sum(min(plot_limit, r['amount']) for r in group)
            ratio = min(1, remaining/total) if total else 0
            for r in group: allocations[r['cell']] = min(plot_limit, r['amount'])*ratio
            remaining = max(0, remaining-total*ratio)
        return allocations

    def allocate_crop_needs(self, requests, tank, config):
        """Water health needs first, within both pump and emitter limits.

        Severe needs share capacity by normalized stress and achievable relief
        per litre, with capped shares redistributed. Other protection is ordered
        by deadline, marginal relief of squared normalized stress, then waiting.
        This is a transparent heuristic, not a globally optimal yield model.
        """
        allocations = {r['cell']: 0.0 for r in requests}
        remaining = max(0.0, min(tank, config.pump_budget) if config else tank)
        limit = config.plot_budget if config else float('inf')
        cap = {r['cell']: min(limit, r.get('current_cap', limit), max(0.0, r['amount'])) for r in requests}
        protection = {r['cell']: min(cap[r['cell']], max(0.0, r['minimum_dose'])) for r in requests}

        severe = [r for r in requests if r['priority'] == 'critical' and protection[r['cell']] > 1e-8]
        while severe and remaining > 1e-8:
            weights = {r['cell']: max(1e-9, r['stress']) / (r['trigger'] * r['litres_per_point']) for r in severe}
            total = sum(weights.values())
            spent = 0.0
            for r in severe:
                cell = r['cell']
                dose = min(protection[cell] - allocations[cell], remaining * weights[cell] / total)
                allocations[cell] += dose
                spent += dose
            remaining = max(0.0, remaining - spent)
            severe = [r for r in severe if allocations[r['cell']] < protection[r['cell']] - 1e-8]

        def rank(r):
            deadline = r['deadline_cycles']
            deadline = ceil(deadline) if deadline is not None else float('inf')
            benefit = max(r['stress'], 1e-6) / (r['trigger'] * r['litres_per_point'])
            # Rounded benefit only groups nearly equal requests for fairness.
            return (deadline, -round(benefit, 5), -r.get('deferred_cycles', 0),
                    -r.get('accumulated_stress', 0), r['cell'])

        ordered = sorted(requests, key=rank)
        for targets in (protection, cap):
            for r in ordered:
                cell = r['cell']
                dose = min(remaining, max(0.0, targets[cell] - allocations[cell]))
                allocations[cell] += dose
                remaining = max(0.0, remaining - dose)
        return allocations

    def explain_shortage(self, requests, allocations, available, config=None):
        """Explain a cycle's allocation when the tank can't cover every request; None if it can.
        Reads the finished allocation only; it never changes who gets water."""
        requested = sum(r['amount'] for r in requests)
        deliverable = min(available, config.pump_budget) if config else available
        plot_limited = config is not None and any(r['amount'] > config.plot_budget + 1e-8 for r in requests)
        if requested <= deliverable + 1e-8 and not plot_limited:
            return None
        zones = lambda rs: list(dict.fromkeys(r['zone'] for r in rs))  # unique, in agent order
        critical = [r for r in requests if r['priority']=='critical']
        normal = [r for r in requests if r['priority']=='normal']
        got = lambda r: allocations[r['cell']]
        critical_total = sum(r['amount'] for r in critical)
        coverage = sum(map(got, critical))/critical_total if critical_total else 1.0
        prioritised = zones(critical)
        reduced = zones(r for r in normal if 1e-8 < got(r) < r['amount']-1e-8)    # got some water
        delayed = zones(r for r in normal if got(r) <= 1e-8)                      # got none this cycle
        u = self.unit
        parts = [f'{volume_text(requested, u)} requested, {volume_text(available, u)} in the tank, up to {volume_text(deliverable, u)} deliverable this cycle.']
        if plot_limited: parts.append(f'Per-plot delivery is limited to {volume_text(config.plot_budget, u)} this cycle.')
        if prioritised: parts.append(f'Prioritised for critical cells: {", ".join(prioritised)}.')
        if coverage < 1-1e-8: parts.append(f'Critical requests only {coverage:.0%} covered.')
        if reduced: parts.append(f'Normal requests reduced: {", ".join(reduced)}.')
        if delayed: parts.append(f'Normal requests delayed: {", ".join(delayed)}.')
        return dict(requested=requested, available=available, deliverable=deliverable, critical_coverage=coverage,
                    prioritised=prioritised, reduced=reduced, delayed=delayed, message=' '.join(parts))
