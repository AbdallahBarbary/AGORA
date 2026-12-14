"""Compare irrigation policies and optionally replay a reference checkout with matched seeds."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from itertools import product
from pathlib import Path
from statistics import mean, stdev
import sys


def load_engine(checkout):
    sys.path.insert(0, str(checkout))


def trial(task):
    from engine import Farm

    scenario, policy, seed, days = task
    farm = Farm(scenario, seed=seed, policy=policy)
    flow_limited = hasattr(farm.config, 'pump_budget')
    critical = dry = 0
    peak = 0.0
    for _ in range(round(days * 1440 / farm.config.tick_minutes)):
        before = farm.used
        if flow_limited:
            farm.step(snapshot=False)
            counts = farm.assessment['cycle_report']['totals']
            critical += counts['critical_after']
            dry += counts['dry_after']
        else:
            state = farm.step()
            critical += sum(c['moisture'] < c.get('critical', farm.config.critical) for c in state['cells'])
            dry += sum(c['moisture'] < c.get('trigger', farm.config.trigger) for c in state['cells'])
        peak = max(peak, farm.used - before)
    metrics = dict(critical=critical, dry=dry, delivered=farm.used, spill=farm.spilled,
                   final_tank=farm.tank, peak_delivery=peak)
    if flow_limited:
        state = farm.state()
        if 'et_fraction' in state:
            metrics['water_demand_met_pct'] = 100 * state['et_fraction']
        else:
            metrics['yield_pct'] = 100 * state['yield_index']
    return scenario, policy, seed, metrics


def evaluate(checkout, tasks, workers):
    # Use a fresh process even for one worker so an earlier checkout's imports cannot leak.
    with ProcessPoolExecutor(max_workers=workers, initializer=load_engine, initargs=(checkout,)) as pool:
        return {(scenario, policy, seed): metrics
                for scenario, policy, seed, metrics in pool.map(trial, tasks)}


def describe(rows):
    return '; '.join(
        f'{key} {mean(series):.1f} +/- {stdev(series) if len(series) > 1 else 0:.1f}'
        for key in rows[0] for series in [[row[key] for row in rows]]
    )


def difference(candidate, comparison):
    return {key: candidate[key] - comparison[key] for key in candidate if key in comparison}


def main():
    from engine import POLICIES, SCENARIOS

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seeds', type=int, default=20)
    parser.add_argument('--first-seed', type=int, default=42)
    parser.add_argument('--days', type=int, default=10)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--scenario', action='append', choices=SCENARIOS)
    parser.add_argument('--reference', type=Path, help='Folder containing a reference AGORA checkout')
    args = parser.parse_args()
    if min(args.seeds, args.days, args.workers) < 1:
        parser.error('Seeds, days and workers must be positive.')
    if args.reference and not (args.reference / 'engine.py').is_file():
        parser.error('The reference folder must contain engine.py.')

    scenarios = args.scenario or tuple(s for s in SCENARIOS if s not in ('shared-shortage', 'crop-comparison', 'response-check', 'negotiation-demo'))
    seeds = range(args.first_seed, args.first_seed + args.seeds)
    tasks = list(product(scenarios, POLICIES, seeds, [args.days]))
    print(f'{args.seeds} matched seeds, {args.days} days. Mean +/- sample standard deviation. '
          'Current-level pricing.', flush=True)
    current = evaluate(Path(__file__).resolve().parent, tasks, args.workers)
    reference = evaluate(args.reference.resolve(), tasks, args.workers) if args.reference else None
    for scenario in scenarios:
        print(f'\n{scenario}', flush=True)
        for policy in POLICIES:
            keys = [(scenario, policy, seed) for seed in seeds]
            print(f'  {policy}: {describe([current[key] for key in keys])}')
            if reference:
                print(f'    reference: {describe([reference[key] for key in keys])}')
                print('    current minus reference: ' +
                      describe([difference(current[key], reference[key]) for key in keys]))
        for candidate, comparison in (('bdi', 'baseline'), ('planning', 'bdi')):
            changes = [difference(current[scenario, candidate, seed], current[scenario, comparison, seed])
                       for seed in seeds]
            print(f'  {candidate} minus {comparison}: {describe(changes)}')


if __name__ == '__main__':
    main()
