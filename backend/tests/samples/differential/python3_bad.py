import random

def divide(a, b):
    if b == 0:
        raise ValueError("zero divisor")
    return a / b

def long_value(value):
    return float(value)

def sequence(size):
    return iter(range(size))

def label(value):
    return str(value).encode("utf-8")

def raw(value):
    return str(value)

def dictionary_keys(values):
    return values.keys()

def lookup(values, key):
    return values.get(key)

def boundary(value):
    return value > 50

def guarded(a, b):
    return a / b

def stateful():
    global count
    count += 1
    return count

def changing():
    return random.random()
