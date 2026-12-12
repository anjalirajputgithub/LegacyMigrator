function coerces(value) {
    return value == 1;
}
function nullish(value) {
    if (value) return value;
}
function scope(value) {
    if (value) { var result = 2; }
    return result;
}
function hoisted() {
    var first = assigned;
    var assigned = 2;
    return first;
}
function closure(value) {
    function inner() { return value + 1; }
    return inner();
}
function binding(value) {
    var object = {value: value, read: function () { return this.value; }};
    return object.read();
}
function plus(a, b) {
    return a + b;
}
function shapes(value) {
    return [value, , {answer: value}];
}
function exception() {
    throw new RangeError("outside range");
}
function render(selector) {
    return $(selector).text();
}
