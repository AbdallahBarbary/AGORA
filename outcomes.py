"""Check irrigation response using observations and approved doses only.

Non-overlapping windows prevent counting the same shortfall repeatedly. The
noise allowance uses both endpoint errors; rates are the agent's forecast,
never the simulator's drying rate. A shortfall cannot identify its cause.
"""


class OutcomeMonitor:
    def __init__(self):
        self.previous = {}
        self.windows = {}
        self.results = {}
        self.failures = {}
        self.recoveries = {}
        self.incidents = set()

    def reset_window(self, cell):
        self.windows.pop(cell, None)
        self.previous.pop(cell, None)

    def check(self, cell, reading, irrigation, rate, noise):
        previous = self.previous.get(cell)
        self.previous[cell] = reading
        common = dict(cell=cell, investigation=cell in self.incidents,
                      failed_windows=self.failures.get(cell, 0))
        if reading is None or previous is None:
            self.windows.pop(cell, None)
            result = dict(common, status='unavailable' if reading is None else 'waiting',
                          reason='Two usable endpoint readings are needed; missing intervals are not treated as failed watering.')
        else:
            window = self.windows.get(cell)
            if window is None and irrigation > 1e-8:
                window = dict(start=previous, water=0.0, natural=0.0, cycles=0)
                self.windows[cell] = window
            if window is None:
                result = dict(common, status='waiting', reason='Waiting for a watered interval to check.')
            else:
                window['water'] += irrigation
                window['natural'] += rate
                window['cycles'] += 1
                expected = max(0.0, min(100.0, window['start'] + window['water'] + window['natural']))
                tolerance = 2 * noise + .5 + .25 * abs(window['natural'])
                delta = expected - reading
                result = dict(common, expected=expected, observed=reading, shortfall=delta,
                              tolerance=tolerance, cycles=window['cycles'], irrigation_points=window['water'])
                enough = window['cycles'] >= 3 and window['water'] > tolerance
                if enough:
                    self.windows.pop(cell, None)
                    if delta > tolerance:
                        self.failures[cell] = self.failures.get(cell, 0) + 1
                        self.recoveries[cell] = 0
                        if self.failures[cell] >= 3:
                            self.incidents.add(cell)
                        result.update(status='investigate' if cell in self.incidents else 'suspect',
                                      reason='Moisture rose less than expected beyond the noise allowance. Check delivery, the probe, and drying conditions; cause is unconfirmed.')
                    else:
                        self.failures[cell] = 0
                        self.recoveries[cell] = self.recoveries.get(cell, 0) + 1
                        recovered = cell in self.incidents and self.recoveries[cell] >= 2
                        if recovered:
                            self.incidents.remove(cell)
                        result.update(status='recovered' if recovered else 'consistent',
                                      reason='Observed moisture is consistent with the expected response within tolerance; this does not prove the cause of any earlier shortfall.')
                    result.update(investigation=cell in self.incidents, failed_windows=self.failures.get(cell, 0))
                else:
                    result.update(status='collecting', reason='Collecting a larger watering signal before judging the response against sensor noise.')
                    if window['cycles'] >= 48:
                        self.windows.pop(cell, None)
                        result.update(status='inconclusive', reason='The watering signal was too small to distinguish reliably from sensor noise in this window.')
        self.results[cell] = result
        return result
