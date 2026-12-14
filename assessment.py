"""Summarize a completed cycle for the dashboard using the simulator's outcomes."""


def cycle_report(cells, before, assessments, decisions, config, *, tank_available, tank_remaining,
                 irrigation_drainage=0):
    zones = {}
    for cell in cells:
        trigger = cell.get('trigger', config.trigger)
        critical = cell.get('critical', config.critical)
        zone = zones.setdefault(cell['zone'], dict(
            zone=cell['zone'], crop=cell.get('crop', 'Tomato'), trigger=trigger, critical=critical, estimated_dry=0, dry_before=0, dry_after=0,
            critical_before=0, critical_after=0, recovered=[], newly_critical=[], still_critical=[],
            requested=0.0, delivered=0.0, deferred=0,
        ))
        cell_id = cell['id']
        previous, current = before[cell_id], cell['moisture']
        assessment = assessments[cell_id]
        zone['estimated_dry'] += assessment['level'] < trigger
        zone['dry_before'] += previous < trigger
        zone['dry_after'] += current < trigger
        zone['critical_before'] += previous < critical
        zone['critical_after'] += current < critical
        if previous < critical <= current:
            zone['recovered'].append(cell_id)
        if current < critical:
            if previous < critical:
                zone['still_critical'].append(cell_id)
            else:
                zone['newly_critical'].append(cell_id)
        zone['deferred'] += bool(assessment.get('bdi', {}).get('shared_evidence'))

    for decision in decisions:
        zone = zones[decision['zone']]
        zone['requested'] += decision['amount']
        zone['delivered'] += decision.get('delivered', decision['allocated'])

    rows = list(zones.values())
    totals = {key: sum(row[key] for row in rows) for key in (
        'estimated_dry', 'dry_before', 'dry_after', 'critical_before', 'critical_after',
        'requested', 'delivered', 'deferred',
    )}
    totals['unfilled'] = max(0.0, totals['requested'] - totals['delivered'])
    return dict(zones=rows, totals=totals, tank_available=tank_available, tank_remaining=tank_remaining,
                delivery_limit=config.pump_budget, plot_limit=config.plot_budget,
                irrigation_drainage=irrigation_drainage)


def decision_board(zone_names, assessments, decisions, negotiation):
    """Compare all zones, including monitoring and shared-outlook deferrals."""
    rows = []
    for zone in zone_names:
        plots = [a for a in assessments.values() if a['zone'] == zone]
        releases = [d for d in decisions if d['zone'] == zone]
        talks = [r for r in (negotiation or {}).get('plots', []) if r['zone'] == zone]
        deadlines = [a['deadline_cycles'] for a in plots if a.get('deadline_cycles') is not None]
        wanted = sum(a.get('bdi', {}).get('proposed_litres', a['amount']) for a in plots)
        protective = sum(a.get('minimum_dose', 0.0) for a in plots)
        allocated = sum(d['allocated'] for d in releases)
        delivered = sum(d.get('delivered', d['allocated']) for d in releases)
        deferred = sum(bool(a.get('bdi', {}).get('shared_evidence')) for a in plots)
        deferred += sum(r['action'] == 'defer' for r in talks)
        counters = sum(r['action'] == 'counter' for r in talks)
        critical = sum(a['priority'] == 'critical' for a in plots)
        investigations = sum(a.get('outcome', {}).get('investigation', False) for a in plots)
        if investigations:
            reason = f'{investigations} response investigations; larger doses are limited to test pulses.'
        elif not wanted:
            reason = 'Monitoring; no irrigation requested.'
        elif deferred and not allocated:
            reason = 'Deferred for urgent peers; review next cycle.'
        elif critical:
            reason = 'Severe stress: protective needs receive first priority.'
        elif allocated + 1e-8 < protective:
            reason = 'Protection remains incomplete within the available delivery budget.'
        else:
            reason = 'Feasible protection covered; remaining capacity may support refills.'
        if counters:
            reason += f' {counters} plot offers countered.'
        rows.append(dict(zone=zone, crop=plots[0]['crop'] if plots else '', requested=wanted,
                         protective=protective, deadline_cycles=min(deadlines) if deadlines else None,
                         offered=sum(r['offered'] for r in talks) if negotiation else None,
                         allocated=allocated, delivered=delivered, deferred=deferred, counters=counters,
                         critical_plots=critical, investigations=investigations, reason=reason))
    return rows
