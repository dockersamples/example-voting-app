const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const ids = ['background-stats-1', 'background-stats-2', 'score-a', 'score-b', 'result'];
const elements = Object.fromEntries(ids.map(id => [id, { style: {} }]));
const handlers = {};
const document = { getElementById: id => elements[id], body: { style: {} } };
const io = { connect: () => ({ on: (event, callback) => { handlers[event] = callback; } }) };
vm.runInNewContext(fs.readFileSync('views/app.js', 'utf8'), { document, io });
handlers.message();
assert.equal(document.body.style.opacity, 1);
for (const [a, b, percent, total] of [[0, 0, 50, 'No votes yet'], [1, 0, 100, '1 vote'], [1, 2, 33, '3 votes']]) {
  handlers.scores(JSON.stringify({ a, b }));
  assert.equal(elements['background-stats-1'].style.width, percent + '%');
  assert.equal(elements['background-stats-2'].style.width, (100 - percent) + '%');
  assert.equal(elements.result.textContent, total);
}
console.log('Result display tests passed');
