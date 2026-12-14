// node hardware/test_vision.cjs. Synthetic shapes verify mechanics, not field accuracy.
const assert = require('node:assert/strict');
const {side, features, empty, predict, describe, crops} = require('../web/pot-vision.js');

function picture(shape, shift = 0, colour = [65, 156, 50]) {
  const pixels = new Uint8ClampedArray(4 * side * side);
  for (let y = 0; y < side; y++) {
    for (let x = 0; x < side; x++) {
      if (shape(x - 64 - shift, y - 64))
        pixels.set([...colour, 255], (x + y * side) * 4);
    }
  }
  return features(pixels);
}

const shapes = [
  (x, y) => x*x + y*y < 900,
  (x, y) => Math.abs(x) < 52 && Math.abs(y) < 50,
  (x, y) => Math.abs(Math.abs(x) - Math.abs(y)) < 12,
  (x, y) => x % 9 < 3 && x % 9 >= 0 && Math.abs(y) < 55
];
const examples = empty();
const leaf = picture(shapes[0]);
assert.equal(picture(() => true), null);
assert.equal(picture(() => false), null);
assert.equal(picture(shapes[0], 0, [111, 113, 112]), null);
assert.equal(predict(null, examples).crop, '');
assert.equal(predict(leaf, examples).crop, '');
assert.ok(leaf.green > .16 && leaf.green < .18);
assert.equal(leaf.yellow, 0);
for (const [i, crop] of crops.entries())
  examples[crop] = [-1, 0, 1].map(shift => picture(shapes[i], shift).vector);
for (const [i, shape] of shapes.entries())
  assert.equal(predict(picture(shape, 2), examples).crop, crops[i]);

const yellow = picture(shapes[0], 0, [187, 179, 50]);
assert.equal(yellow.green, 0);
assert.equal(yellow.yellow, leaf.green);
assert.match(describe(yellow, leaf), /\+100.0 points/);
assert.match(describe(leaf, yellow), /-100.0 points/);
assert.match(describe(leaf, leaf), /unchanged/);
assert.equal(predict(yellow, examples).crop, '');
assert.equal(predict(leaf, {...examples, Pepper: examples.Tomato}).crop, '');
console.log('Visual features, similar classes, weak matches, training minimum and colour changes passed.');
