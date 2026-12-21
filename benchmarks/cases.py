"""Versioned, hand-authored evaluation inputs. These values stay out of migration prompts."""
from dataclasses import dataclass, field

VERSION = "11.1"
STRATEGIES = ("A", "B", "C", "D", "D-no-static", "D-no-rag", "D-no-critique", "D-no-repair")


@dataclass(frozen=True)
class Example:
    args: tuple
    value: object = None
    exception: str | None = None
    stdout: str = ""
    type: str | None = None


@dataclass(frozen=True)
class Case:
    id: str
    language: str
    entry: str
    source: dict[str, str]
    function: str
    unit: tuple[Example, ...]
    differential: tuple[Example, ...]
    unsupported: str | None = None
    provenance: dict = field(default_factory=dict)


def _single(language, identifier, body, unit, differential, *, preamble="", unsupported=None):
    py = language == "python"
    entry = "legacy.py" if py else "legacy.cjs"
    source = (
        preamble + "def evaluate(x):\n" + "".join(f"    {line}\n" for line in body.split("\n"))
        if py else preamble + f"function evaluate(x) {{ {body} }}\nmodule.exports = {{ evaluate: evaluate }};\n"
    )
    return Case(identifier, language, entry, {entry: source}, "evaluate", unit, differential, unsupported)


def corpus():
    e = Example
    python = (
        ("integer-division", "return x / 2", (e((5,), 2),), (e((-5,), -3), e((5.0,), 2.5))),
        ("zero-division", "return 10 / x", (e((2,), 5),), (e((0,), exception="ZeroDivisionError"),)),
        ("map-list", "return map(lambda n: n * 2, x)", (e(([2, 3],), [4, 6]),), (e(([],), []),)),
        ("filter-list", "return filter(lambda n: n > 0, x)", (e(([-2, 0, 4],), [4]),), (e(([-1],), []),)),
        ("zip-list", "return zip(x, [3, 4])", (e(([1],), [(1, 3)]),), (e(([8, 9, 0],), [(8, 3), (9, 4)]),)),
        ("xrange-sum", "return sum(xrange(x))", (e((4,), 6),), (e((0,), 0), e((7,), 21))),
        ("dictionary-membership", "return {'sku': 42}.has_key(x)", (e(("sku",), True),), (e(("",), False),)),
        ("dictionary-items", "return sorted({'a': x, 'b': x + 1}.iteritems())",
         (e((0,), [("a", 0), ("b", 1)]),), (e((-1,), [("a", -1), ("b", 0)]),)),
        ("old-except", "try:\n    return int(x)\nexcept ValueError, error:\n    return -1",
         (e(("6",), 6),), (e(("bad",), -1), e((None,), exception="TypeError"))),
        ("legacy-print", "print x\nreturn len(x)", (e(("ok",), 2, stdout="ok\n"),),
         (e(("",), 0, stdout="\n"),)),
        ("unicode-length", "return len(unicode(x.encode('utf-8'), 'utf-8'))", (e(("abc",), 3),),
         (e((" ",), 1), e(("",), 0))),
        ("unicode-normalization", "return (u'\\u00e9' + unicode(x)).upper()", (e(("test",), "ÉTEST"),),
         (e(("",), "É"),)),
        ("long-arithmetic", "return long(x) + 999999999999999999L", (e((2,), 1000000000000000001),),
         (e((-1,), 999999999999999998),)),
        ("reduce-balance", "return reduce(lambda a, b: a - b, x, 0)", (e(([2, 3],), -5),),
         (e(([],), 0), e(([-3, 2],), 1))),
        ("key-error", "return {'red': 1}[x]", (e(("red",), 1),), (e(("blue",), exception="KeyError"),)),
        ("raw-input", "raw_input(x)\nreturn None", (e(("Prompt",), exception="EOFError"),), ()),
    )
    javascript = (
        ("loose-equality", "return x == 1;", (e((1,), True),), (e(("1",), True), e((None,), False))),
        ("numeric-addition", "var offset = 2; return x + offset;", (e((3,), 5),), (e(("3",), "32"),)),
        ("hoisted-variable", "if (x) { var total = 2; } return total;", (e((True,), 2),),
         (e((False,), type="undefined"),)),
        ("hoisted-function", "return twice(x); function twice(n) { return n * 2; }",
         (e((2,), 4),), (e((-2,), -4),)),
        ("shared-closure", "var f = []; for (var i = 0; i < x; i++) { f.push(function () { return i; }); } return f.map(function(cb) { return cb(); });",
         (e((2,), [2, 2]),), (e((3,), [3, 3, 3]),)),
        ("function-scope", "var n = 1; if (x) { var n = 2; } return n;", (e((True,), 2),), (e((False,), 1),)),
        ("null-undefined", "var slots = [null]; return slots[x];", (e((0,), None),), (e((1,), type="undefined"),)),
        ("object-coercion", "return x == '';",
         (e(("",), True),), (e(([],), True), e(({},), False))),
        ("radix", "return parseInt(x);", (e(("08",), 8),), (e(("0x10",), 16), e(("bad",), type="nan"))),
        ("js-exception", "if (x < 0) throw new RangeError('negative'); return x;",
         (e((0,), 0),), (e((-1,), exception="RangeError"),)),
        ("legacy-substr", "return x.substr(-2, 1);", (e(("abc",), "b"),), (e(("a",), "a"), e(("",), ""))),
        ("arguments", "return Array.prototype.slice.call(arguments);", (e((2,), [2]),), (e((None,), [None]),)),
        ("numeric-boundary", "var rate = x > 10 ? 2 : 1; return x * rate;",
         (e((11,), 22),), (e((10,), 10), e((9,), 9))),
        ("closure-factory", "var step = x; return [1, 2].map(function(n) { return step + n; });",
         (e((0,), [1, 2]),), (e(("A",), ["A1", "A2"]),)),
        ("browser-dom", "return document.querySelector(x).textContent;",
         (e(("#notice",), exception="ReferenceError"),), ()),
        ("negative-zero", "var n = x * -1; return 1 / n;", (e((2,), -0.5),),
         (e((0,), type="-inf"),)),
    )
    cases = [
        _single(language, name, body, unit, diff,
                unsupported={"raw-input": "Interactive stdin is outside supported characterization.",
                             "browser-dom": "DOM access requires a browser runtime."}.get(name))
        for language, items in (("python", python), ("javascript", javascript))
        for name, body, unit, diff in items
    ]
    cases.extend((
        Case("python-invoice", "python", "invoice.py", {
            "pricing.py": "def unit(total):\n    return total / 2\n",
            "invoice.py": "from pricing import unit\n\ndef total(amount):\n    return unit(amount) + 1\n",
        }, "total", (e((9,), 5),), (e((-9,), -4), e((9.0,), 5.5))),
        Case("commonjs-discount", "javascript", "invoice.cjs", {
            "eligibility.cjs": "function eligible(x) { var flag = x == 1; return flag; }\nmodule.exports = { eligible: eligible };\n",
            "invoice.cjs": "const eligibility = require('./eligibility.cjs');\nfunction discount(x) { return eligibility.eligible(x) ? 10 : 0; }\nmodule.exports = { discount };\n",
        }, "discount", (e((1,), 10),), (e(("1",), 10), e((0,), 0))),
        Case("commonjs-cycle", "javascript", "a.cjs", {
            "a.cjs": "var b = require('./b.cjs');\nfunction total(n) { return n <= 0 ? 0 : b.next(n - 1); }\nmodule.exports.total = total;\n",
            "b.cjs": "var a = require('./a.cjs');\nfunction next(n) { return n <= 0 ? 1 : 1 + a.total(n - 1); }\nmodule.exports.next = next;\n",
        }, "total", (e((0,), 0),), (e((1,), 1), e((4,), 2))),
    ))
    return cases
