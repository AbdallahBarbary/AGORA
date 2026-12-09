"""Belief–desire–intention policy for the four zone agents."""
from dataclasses import dataclass

from agents import MANAGER, ZoneAgent
from diagnostics import MESSAGE_KIND, send_task

DEFER = 'Defer protective dose'


@dataclass(frozen=True)
class Intention:
    goal: str
    since: int
    target: float | None = None


class BDIZoneAgent(ZoneAgent):
    """Estimate each plot, keep a goal across steps, and reconsider it with new evidence."""

    def __init__(self, name, agent_config=None, forecaster=None):
        super().__init__(name, agent_config, forecaster)
        self.intentions = {}

    def assess_cell(self, cell, reading, config, *, cycle):
        previous_water = self.pending.get(cell)
        assessment = self.observe(cell, reading, config)
        forecast = assessment['forecast']

        # Minimize squared moisture deficit plus a linear cost of water. The optimum
        # changes smoothly with the price. The estimated room in the soil limits the dose.
        target = max(0.0, min(config.target, config.trigger - 50 * self.ac.cost_weight * self.price))
        points = max(0.0, min(target - forecast, config.target - assessment['level']))
        intention, transition, reason = self.deliberate(cell, cycle, forecast, target, points)
        amount = points * config.litres_per_point
        prior_litres = None if previous_water is None else previous_water * config.litres_per_point
        assessment.update(
            option='protect' if amount else 'wait', amount=amount, warming_up=False,
            rationale=reason,
            bdi=dict(
                belief=dict(estimated_moisture=assessment['level'], forecast_moisture=forecast,
                            readings=assessment['readings'], previous_allocation=prior_litres),
                desires=['Reduce forecast moisture stress', 'Conserve shared water'],
                intention=dict(goal=intention.goal, since=intention.since, review_at=cycle + 1,
                               target=intention.target, transition=transition, reason=reason),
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
        mine = [cell for cell in cells if cell['zone'] == self.name]
        previous = self.intentions.copy()
        assessments = [self.assess_cell(cell['id'], readings[cell['id']], config, cycle=cycle) for cell in mine]
        status = self.zone_status(mine, {a['cell']: a['level'] for a in assessments}, config)
        urgent = [a for a in assessments if a['priority'] == 'critical']
        drying = [a['cell'] for a in assessments if a['rate'] < 0]
        demand = sum(a['amount'] for a in urgent)
        report = dict(status, urgent_demand=demand, urgent_plots=[a['cell'] for a in urgent],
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
        if peers and outlook['urgent_demand'] >= outlook['tank']:
            for assessment in assessments:
                if assessment['priority'] == 'normal' and assessment['amount'] > 0:
                    cell = assessment['cell']
                    self.defer(assessment, previous.get(cell), cycle, peers, outlook)
        self.publish_recommendations(bus, cycle, mine, assessments, config)
        for assessment in assessments:
            intention = assessment['bdi']['intention']
            if intention['transition'] == 'retained':
                continue
            cell = assessment['cell']
            bus.send(cycle, self.name, MANAGER, 'intention', intention,
                     f"{cell}: {intention['goal']}. {intention['reason']}", topic=cell)
        return assessments

    def defer(self, assessment, previous, cycle, peers, outlook):
        """Keep a noncritical plot waiting for one cycle while urgent demand uses the tank."""
        state = assessment['bdi']
        state['proposed_intention'] = state['intention']
        state['proposed_litres'] = assessment['amount']
        state['shared_evidence'] = dict(
            zones=[r['zone'] for r in peers], urgent_plots=[p for r in peers for p in r['urgent_plots']],
            peer_demand=sum(r['urgent_demand'] for r in peers), tank=outlook['tank'],
        )
        zones = ', '.join(state['shared_evidence']['zones'])
        retained = previous is not None and previous.goal == DEFER
        intention = previous if retained else Intention(DEFER, cycle)
        reason = (f'{zones} reported urgent water needs. The combined urgent demand can use the available tank, '
                  'and this plot is forecast to stay outside the critical range through the next review.')
        state['intention'] = dict(goal=intention.goal, since=intention.since, review_at=cycle + 1,
                                  target=None, transition='retained' if retained else 'revised', reason=reason)
        self.intentions[assessment['cell']] = intention
        assessment.update(option='wait', amount=0.0, rationale=reason)
