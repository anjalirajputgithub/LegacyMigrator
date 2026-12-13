function coerces(value) { return Number(value) === 1; }
function nullish(value) { if (value) return value; }
function scope(value) { let result; if (value) result = 2; return result; }
function hoisted() { let assigned; const first = assigned; assigned = 2; return first; }
function closure(value) { const inner = () => value + 1; return inner(); }
function binding(value) { return value; }
function plus(a, b) { return a + b; }
function shapes(value) { return [value, , {answer: value}]; }
function exception() { throw new RangeError("outside range"); }
function render(selector) { return $(selector).text(); }
