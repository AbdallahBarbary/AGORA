"""One bounded offer / response / confirmation round per BDI cycle.

The opening offer shares delivery within critical/normal tiers. Agents can
counter with feasible protective needs or concede an optional refill. The
Manager then applies crop-aware priorities; no offer is executed beforehand.
"""
from units import volume_text

EPSILON = 1e-8
KIND = 'water-negotiation'


def opening_offer(requests, tank, config):
    remaining = min(tank, config.pump_budget)
    offers = {r['cell']: 0.0 for r in requests}
    for priority in ('critical', 'normal'):
        group = [r for r in requests if r['priority'] == priority]
        total = sum(min(r['amount'], config.plot_budget) for r in group)
        ratio = min(1.0, remaining / total) if total else 0.0
        for r in group:
            offers[r['cell']] = min(r['amount'], config.plot_budget) * ratio
        remaining = max(0.0, remaining - total * ratio)
    return offers


def respond(requests, offers, config, peer_shortfall, unit='L'):
    replies = []
    for r in requests:
        offered = offers.get(r['cell'], 0.0)
        minimum = min(r['amount'], r['minimum_dose'], config.plot_budget)
        safe = r['priority'] != 'critical' and (r['deadline_cycles'] is None or r['deadline_cycles'] > 1)
        if peer_shortfall > EPSILON and safe and minimum <= EPSILON:
            action, cap = 'defer', 0.0
            reason = 'My optional refill can wait one cycle so peers can protect their crops.'
        elif offered + EPSILON < minimum:
            action, cap = 'counter', min(r['amount'], config.plot_budget)
            reason = f'This offer falls short of my feasible protective need of {volume_text(minimum, unit)} this cycle.'
        else:
            action, cap = 'accept', offered if peer_shortfall > EPSILON else min(r['amount'], config.plot_budget)
            reason = 'This offer covers my feasible protection for this cycle.'
        replies.append(dict(cell=r['cell'], action=action, offered=offered,
                            minimum=minimum, current_cap=cap, review_at=None, reason=reason))
    return replies


def send(bus, cycle, sender, recipient, conversation, phase, text, **body):
    return bus.send(cycle, sender, recipient, KIND,
                    dict(conversation=conversation, phase=phase, **body), text,
                    topic=f'{conversation}:{phase}')
