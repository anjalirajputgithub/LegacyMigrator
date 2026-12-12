function same(a, b) {
    return a == b;
}

function stringify(value) {
    return "" + value;
}

function shapes(value) {
    return [value, , undefined, null, [], {}];
}

var signed = function (a) {
    if (a >= 0) {
        var result = a + 1;
    } else {
        var result = a - 1;
    }
    return result;
};

function addFromClosure(a, b) {
    function inner(value) {
        return a + value;
    }
    return inner(b);
}

function fail() {
    console.log("legacy output");
    throw new RangeError("outside range");
}

function changing() {
    return Math.random();
}

function renderText(selector) {
    return $(selector).text();
}
