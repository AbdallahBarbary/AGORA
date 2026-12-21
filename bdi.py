"""Belief–desire–intention policy for the four zone agents."""
from dataclasses import dataclass

from agents import MANAGER, ZoneAgent
from diagnostics import MESSAGE_KIND, send_task
from crop import water_stress
from environment import EnvironmentConfig
from forecast import AirDryingModel

DEFER = 'Defer protective dose'


@dataclass(frozen=True)
class Intention:
    goal: str
    since: int
    target: float | None = None


class BDIZoneAgent(ZoneAgent):
    """Estimate each plot, keep a goal across steps, and reconsider it with new evidence."""

    def __init__(self, name, agent_config=None, forecaster=None, *, environment=None, crop_name='Tomato'):
        super().__init__(name, agent_config, forecaster, crop_name=crop_name)
        self.intentions = {}
        self.air_model = AirDryingModel(environment or EnvironmentConfig(), self.ac.forecast_window)

    def assess_cell(self, cell, reading, config, *, cycle, weather=None):
        previous_water = self.pending.get(cell)
        assessment = self.observe(cell, reading, config)
        belief_weather = None
        if weather is not None:
            horizon = max(1, round(self.ac.forecast_minutes / config.tick_minutes))
            soil_forecast = assessment['forecast']
            loss_key = 'extra_loss_per_cycle' if assessment['readings'] >= self.ac.min_trend_readings else 'loss_per_cycle'
            soil_share = 0.0 if weather.get('single_kc') else self.air_model.env.soil_evaporation_share
            stress = soil_share + (1 - soil_share) * water_stress(assessment['level'], config.trigger)
            adjusted = max(0.0, min(100.0, soil_forecast - horizon * weather[loss_key] * stress))
            assessment.update(forecast=adjusted, rate=(adjusted - assessment['level']) / horizon,
                              priority='critical' if min(assessment['level'], adjusted) < config.critical else 'normal')
            self.predictions[cell] = assessment['level'], assessment['rate']
            belief_weather = dict(weather, soil_only_forecast=soil_forecast)
        forecast = assessment['forecast']

        # Refill band: water only when the forecast falls below the stress line, then refill
        # to a depth set by the water price: field capacity when water is plentiful (or would
        # overflow), down to the stress line when it is scarce. The estimated room in the soil
        # limits the dose.
        scarcity = min(1.0, max(0.0, (self.price - 1) / self.ac.scarcity_price))
        target = config.trigger + (config.target - config.trigger) * (1 - scarcity)
        # Keep an unfinished refill going until its goal is reached, even above the trigger:
        # the emitter adds only ~1.3 points a cycle, so a refill takes many cycles.
        previous = self.intentions.get(cell)
        refilling = (previous is not None and previous.goal == 'Protect soil moisture'
                     and forecast < min(previous.target, target))
        points = (max(0.0, min(target - forecast, config.target - assessment['level']))
                  if forecast < config.trigger or refilling else 0.0)
        intention, transition, reason = self.deliberate(cell, cycle, forecast, target, points)
        amount = points * config.litres_per_point
        prior_litres = None if previous_water is None else previous_water * config.litres_per_point
        assessment.update(
            option='protect' if amount else 'wait', amount=amount, warming_up=False,
            rationale=f'{self.crop_name}: stress line {config.trigger:g}%. {reason}',
            bdi=dict(
                belief=dict(estimated_moisture=assessment['level'], forecast_moisture=forecast,
                            readings=assessment['readings'], previous_allocation=prior_litres, weather=belief_weather),
                desires=['Reduce forecast moisture stress', 'Conserve shared water'],
                intention=dict(goal=intention.goal, since=intention.since, review_at=cycle + 1,
                               target=intention.target, transition=transition,
                               reason=f'{self.crop_name}: stress line {config.trigger:g}%. {reason}'),
            ),
        )
        return assessment

    def deliberate(self, cell, cycle, forecast, target, points):
        previous = self.intentions.get(cell)
        if previous and previous.goal == 'Protect soil moisture':
            if forecast >= previous.target:
                transition = 'revised' if points else 'completed'
                reason = f'The forecast reached the previous protection goal of {previous.target:.1f}%.'
                if points:
                    reason += f'The current water cost supports a new goal of {target:.1f}%.'
            elif points:
                return previous, 'retained', 'The plot still needs protection after the latest observation.'
            else:
                transition = 'revised'
                reason = 'The latest estimate and water cost favor monitoring this cycle.'
        elif previous and previous.goal == 'Monitor plot' and not points:
            return previous, 'retained', 'The latest forecast still favors monitoring.'
        else:
            transition = 'revised' if previous and previous.goal == DEFER else 'adopted'
            reason = ('The forecast favors a protective dose.' if points
                      else 'The forecast favors monitoring at the current water cost.')

        intention = Intention('Protect soil moisture', cycle, target) if points else Intention('Monitor plot', cycle)
        self.intentions[cell] = intention
        return intention, transition, reason

    def report_evidence(self, bus, cycle, cells, readings, config, *, air):
        self.read_inbox(bus, config)
        previous = self.intentions.copy()
        weather = self.air_model.observe(air)
        mine, assessments = self.assess_zone(cycle, cells, readings, config, weather=weather)
        status = self.zone_status(mine, {a['cell']: a['level'] for a in assessments}, config)
        urgent = [a for a in assessments if a['priority'] == 'critical']
        drying = [a['cell'] for a in assessments if a['rate'] < 0]
        demand = sum(a['amount'] for a in urgent)
        # Litres needed to lift every plot estimated below the stress line back to it. It does
        # not depend on the price, so the Manager can use it to set the price without feedback.
        deficit = sum(max(0.0, config.trigger - a['level']) for a in assessments) * config.litres_per_point
        report = dict(status, urgent_demand=demand, urgent_plots=[a['cell'] for a in urgent], deficit=deficit,
                      irrigation_checks=[a['outcome'] for a in assessments if a.get('outcome', {}).get('investigation')],
                      urgent_deliverable=sum(min(a['amount'], config.plot_budget) for a in urgent),
                      drying_plots=drying, air=air)
        bus.send(cycle, self.name, MANAGER, 'zone-evidence', report,
                 f"{status['dry']} plots estimated dry, {len(drying)} trending down. "
                 f"Critical plots request {demand:,.0f} L. Air: {air['temperature']:.1f} °C, {air['humidity']:.0f}% RH.")
        return mine, previous, assessments

    def bid_on_investigation(self, bus, cycle, draft, config):
        """Bid from local beliefs only. Count dry plots sharing an edge in this zone."""
        call = next(message['body'] for message in bus.receive(self.name)
                    if message['kind'] == MESSAGE_KIND and message['body']['performative'] == 'cfp')
        task = {'id': call['conversation']}
        cells, _, assessments = draft
        dry_ids = {a['cell'] for a in assessments if a['level'] < config.trigger}
        dry = {(cell['row'], cell['col']): cell['id'] for cell in cells if cell['id'] in dry_ids}
        if self.name not in call['zones'] or not dry:
            send_task(bus, cycle, self.name, MANAGER, task, 'refuse',
                      'I do not have local evidence for one of the affected zones.')
            return None
        pairs = [(cell, dry[neighbor]) for (row, col), cell in dry.items()
                 for neighbor in ((row + 1, col), (row, col + 1)) if neighbor in dry]
        evidence = dict(dry_plots=len(dry), adjacent_dry_pairs=len(pairs),
                        plot_ids=sorted({cell for pair in pairs for cell in pair} or dry_ids))
        critical = sum(a['level'] < config.critical for a in assessments)
        send_task(bus, cycle, self.name, MANAGER, task, 'propose',
                  f'{len(dry)} dry plots, {critical} critical, and {len(pairs)} neighboring dry pairs.',
                  dry_plots=len(dry), adjacent_dry_pairs=len(pairs), critical_plots=critical)
        return evidence

    def report_investigation(self, bus, cycle, evidence):
        for message in bus.receive(self.name):
            body = message['body']
            if body.get('performative') == 'accept-proposal' and evidence is not None:
                count = evidence['adjacent_dry_pairs']
                finding = (f'{count} pairs of neighboring plots are estimated dry' if count else
                           'dry readings are isolated in this zone')
                finding = f'{self.name}: {finding}. This does not establish the cause.'
                send_task(bus, cycle, self.name, MANAGER, {'id': body['conversation']}, 'inform',
                          finding, finding=finding, **evidence)

    def finalize_proposals(self, bus, cycle, draft, config):
        mine, previous, assessments = draft
        outlook = next(m['body'] for m in bus.receive(self.name) if m['kind'] == 'shared-outlook')
        peers = [r for r in outlook['reports'] if r['zone'] != self.name and r['urgent_demand'] > 0]
        if peers and outlook['urgent_deliverable'] >= outlook['deliverable']:
            for assessment in assessments:
                if assessment['priority'] == 'normal' and assessment['amount'] > 0:
                    cell = assessment['cell']
                    self.defer(assessment, previous.get(cell), cycle, peers, outlook)
        self.publish_recommendations(bus, cycle, mine, assessments, config)
        self.publish_intentions(bus, cycle, assessments)
        return assessments

    def publish_intentions(self, bus, cycle, assessments):
        for assessment in assessments:
            intention = assessment['bdi']['intention']
            if intention['transition'] == 'retained':
                continue
            cell = assessment['cell']
            bus.send(cycle, self.name, MANAGER, 'intention', intention,
                     f"{cell}: {intention['goal']}. {intention['reason']}", topic=cell)

    def defer(self, assessment, previous, cycle, peers, outlook):
        """Keep a noncritical plot waiting for one cycle while urgent demand uses the tank."""
        state = assessment['bdi']
        state['proposed_intention'] = state['intention']
        state['proposed_litres'] = assessment['amount']
        state['shared_evidence'] = dict(
            zones=[r['zone'] for r in peers], urgent_plots=[p for r in peers for p in r['urgent_plots']],
            peer_demand=sum(r['urgent_demand'] for r in peers), tank=outlook['tank'],
            deliverable=outlook['deliverable'],
        )
        zones = ', '.join(state['shared_evidence']['zones'])
        retained = previous is not None and previous.goal == DEFER
        intention = previous if retained else Intention(DEFER, cycle)
        reason = (f'{zones} reported urgent water needs. They can use this cycle’s delivery capacity, '
                  'and this plot is forecast to stay outside the critical range through the next review.')
        state['intention'] = dict(goal=intention.goal, since=intention.since, review_at=cycle + 1,
                                  target=None, transition='retained' if retained else 'revised', reason=reason)
        self.intentions[assessment['cell']] = intention
        assessment.update(option='wait', amount=0.0, rationale=reason)
