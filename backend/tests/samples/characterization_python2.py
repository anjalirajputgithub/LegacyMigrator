# coding: utf-8
import random


def divide(a, b):
    return a / b


def last_name(value):
    return u"café:" + unicode(value)


def lookup(values):
    return values["x"]


def passes(score):
    if score >= 50:
        return True
    return False


def first_or_none(items):
    if len(items) == 0:
        return None
    return items[0]


def emit(value):
    print value
    return True


def guarded(a, b):
    try:
        return a / b
    except ZeroDivisionError:
        return "zero"


def changing():
    return random.random()
