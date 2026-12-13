function coerces(value) { return value === 1; }
function nullish(value) { return value || null; }
function scope(value) { if (value) { let result = 2; } return result; }
function hoisted() { const first = assigned; const assigned = 2; return first; }
function closure(value) { function inner() { return value + 2; } return inner(); }
function binding(value) { return value; }
function plus(a, b) { return Number(a) + Number(b); }
function shapes(value) { return [value, null, {answer: value}]; }
function exception() { throw new TypeError("outside range"); }
function render(selector) { return $(selector).text(); }
