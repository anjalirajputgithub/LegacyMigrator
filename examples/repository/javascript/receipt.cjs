const { eligible } = require('./pricing.cjs');

function receipt(value) {
    if (typeof value === 'undefined') {
        value = '1';
    }
    return eligible(value);
}
module.exports = { receipt };
