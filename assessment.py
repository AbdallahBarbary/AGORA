"""Summarize a completed cycle for the dashboard using the simulator's outcomes."""


def cycle_report(cells, before, assessments, decisions, config, *, tank_available, tank_remaining,
                 irrigation_drainage=0):
    zones = {}
    for cell in cells:
        zone = zones.setdefault(cell['zone'], dict(
            zone=cell['zone'], estimated_dry=0, dry_before=0, dry_after=0,
            critical_before=0, critical_after=0, recovered=[], newly_critical=[], still_critical=[],
            requested=0.0, delivered=0.0, deferred=0,
        ))
        cell_id = cell['id']
        previous, current = before[cell_id], cell['moisture']
        assessment = assessments[cell_id]
        zone['estimated_dry'] += assessment['level'] < config.trigger
        zone['dry_before'] += previous < config.trigger
        zone['dry_after'] += current < config.trigger
        zone['critical_before'] += previous < config.critical
        zone['critical_after'] += current < config.critical
        if previous < config.critical <= current:
            zone['recovered'].append(cell_id)
        if current < config.critical:
            if previous < config.critical:
                zone['still_critical'].append(cell_id)
            else:
                zone['newly_critical'].append(cell_id)
        zone['deferred'] += bool(assessment.get('bdi', {}).get('shared_evidence'))

    for decision in decisions:
        zone = zones[decision['zone']]
        zone['requested'] += decision['amount']
        zone['delivered'] += decision['allocated']

    rows = list(zones.values())
    totals = {key: sum(row[key] for row in rows) for key in (
        'estimated_dry', 'dry_before', 'dry_after', 'critical_before', 'critical_after',
        'requested', 'delivered', 'deferred',
    )}
    totals['unfilled'] = max(0.0, totals['requested'] - totals['delivered'])
    return dict(zones=rows, totals=totals, tank_available=tank_available, tank_remaining=tank_remaining,
                delivery_limit=config.pump_budget, plot_limit=config.plot_budget,
                irrigation_drainage=irrigation_drainage)
