"""Contract Net protocol for assigning a local soil investigation."""

from agents import MANAGER

MESSAGE_KIND = 'diagnostic-task'


def diagnose(outlook):
    """Summarize independent observations without treating a plausible cause as proven."""
    findings = []
    for report in outlook['reports']:
        checks = report.get('irrigation_checks', [])
        if checks:
            findings.append(dict(kind='irrigation-response', label=f"{report['zone']}: irrigation response needs investigation",
                                 status='undetermined',
                                 evidence=[f"{c['cell']}: {c['failed_windows']} failed observation windows." for c in checks],
                                 interpretation='Repeated shortfalls exceed the noise allowance. Inspect delivery and the probe, and review drying conditions. Small test doses replace larger requests while the check remains open.'))
    observed, scheduled = outlook['observed_inflow'], outlook['scheduled_inflow']
    if observed < scheduled - 1e-8:
        findings.append(dict(
            kind='supply-shortfall', label='Tank inflow below schedule', status='observed',
            evidence=[f'Tank meter: {observed:,.0f} L received vs {scheduled:,.0f} L scheduled.'],
            interpretation='Supply is lower than expected. The meter alone cannot identify the fault.',
        ))

    hot_dry = []
    for report in outlook['reports']:
        air = report['air']
        # Check against the reference for this time of day after allowing for
        # the known limits of each simulated sensor.
        warmer = air['temperature'] - air['temperature_error'] > air['expected_temperature']
        drier = air['humidity'] + air['humidity_error'] < air['expected_humidity']
        if warmer and drier:
            hot_dry.append(report)
    if len(hot_dry) >= 2:
        findings.append(dict(
            kind='hot-dry-air', label='Hotter, drier air across zones', status='supported',
            evidence=[
                f"{r['zone']}: {r['air']['temperature']:.1f} °C and {r['air']['humidity']:.0f}% RH; "
                f"reference {r['air']['expected_temperature']:.1f} °C and {r['air']['expected_humidity']:.0f}% RH."
                for r in hot_dry
            ],
            interpretation='Multiple zones measured hotter, drier air. It may contribute to soil drying.',
        ))

    if outlook['affected_zones'] and not any(finding['kind'] == 'hot-dry-air' for finding in findings):
        findings.append(dict(
            kind='dry-soil-unknown', label='Dry soil · cause undetermined', status='undetermined',
            evidence=[f"{r['zone']}: {r['dry']} of {r['cells']} plots estimated dry."
                      for r in outlook['reports'] if r['zone'] in outlook['affected_zones']],
            interpretation='Soil readings show where moisture is low. They do not explain why.',
        ))
    return findings


def send_task(bus, cycle, sender, recipient, task, performative, text, **details):
    """Give every message in the investigation the same conversation ID."""
    bus.send(cycle, sender, recipient, MESSAGE_KIND,
             dict(conversation=task['id'], performative=performative, **details),
             f"{task['id']} · {performative}: {text}", topic=task['id'])


class ContractNet:
    """Solicit bids once per change in the zones reporting spatial stress."""

    def __init__(self):
        self.incident = ()
        self.result = None

    def announce(self, bus, cycle, outlook):
        affected = tuple(report['zone'] for report in outlook['reports']
                         if report['stressed'] or report['urgent_plots'])
        if affected == self.incident:
            return None
        self.incident = affected
        self.result = None
        if not affected:
            return None
        task = dict(id=f'dry-soil-{cycle}', zones=affected)
        send_task(bus, cycle, MANAGER, 'all', task, 'cfp',
                  f"Inspect local soil in {', '.join(affected)} for a cluster of dry plots.",
                  zones=affected)
        return task

    def award(self, bus, cycle, task):
        bids = [message for message in bus.receive(MANAGER)
                if message['kind'] == MESSAGE_KIND and message['body'].get('conversation') == task['id']
                and message['body'].get('performative') == 'propose']
        if not bids:
            self.result = dict(task=task['id'], cycle=cycle, status='unassigned',
                               message='No zone could provide evidence for this investigation.')
            return None
        winner = min(bids, key=lambda bid: (
            -bid['body']['adjacent_dry_pairs'], -bid['body']['critical_plots'],
            -bid['body']['dry_plots'], bid['sender']))
        for bid in bids:
            accepted = bid is winner
            action = 'accept-proposal' if accepted else 'reject-proposal'
            text = ('Inspect and report the strongest local cluster.' if accepted
                    else 'Another proposal ranked ahead for this investigation.')
            send_task(bus, cycle, MANAGER, bid['sender'], task, action, text)
        return winner['sender']

    def collect_result(self, bus, cycle, task, winner):
        reports = bus.receive(MANAGER)
        if self.result is None:
            for report in reports:
                body = report['body']
                if (report['kind'] == MESSAGE_KIND and report['sender'] == winner
                        and body.get('conversation') == task['id'] and body.get('performative') == 'inform'):
                    self.result = dict(task=task['id'], cycle=cycle, status='reported', zone=report['sender'],
                                       dry_plots=body['dry_plots'], adjacent_dry_pairs=body['adjacent_dry_pairs'],
                                       plot_ids=body['plot_ids'], message=body['finding'])
                    break
            else:
                self.result = dict(task=task['id'], cycle=cycle, status='unreported',
                                   message='The investigation did not return an observation.')
