"""Volume text for agent messages: whole litres in the field simulation, tenths of a mL on the pots."""


def amount_text(x, unit='L'):
    return f'{x:,.0f}' if unit == 'L' else f'{x:,.1f}'.rstrip('0').rstrip('.')


def volume_text(x, unit='L'):
    return f'{amount_text(x, unit)} {unit}'
