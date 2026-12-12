import random

def divide(a, b):
    if isinstance(a, int) and isinstance(b, int):
        return a // b
    return a / b

def long_value(value):
    return int(value)

def sequence(size):
    return list(range(size))

def label(value):
    return str(value)

def raw(value):
    return str(value).encode("ascii")

def dictionary_keys(values):
    return sorted(values.keys())

def lookup(values, key):
    return values[key]

def boundary(value):
    if value >= 50:
        return True
    return False

def guarded(a, b):
    try:
        return divide(a, b)
    except ZeroDivisionError:
        return None

def stateful():
    global count
    count += 1
    return count

def changing():
    return random.random()
