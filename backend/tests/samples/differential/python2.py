import random

def divide(a, b):
    return a / b

def long_value(value):
    return long(value)

def sequence(size):
    return range(size)

def label(value):
    return unicode(value)

def raw(value):
    return str(value)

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
        return a / b
    except ZeroDivisionError:
        return None

def stateful():
    global count
    count += 1
    return count

def changing():
    return random.random()
