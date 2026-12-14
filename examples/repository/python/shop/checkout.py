from .pricing import unit_price


def quote(total=3, units=2):
    return unit_price(total, units)
