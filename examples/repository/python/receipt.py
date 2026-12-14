from shop.checkout import quote


def receipt(total=3, units=2):
    return quote(total, units)
