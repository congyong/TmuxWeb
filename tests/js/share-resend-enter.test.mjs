// Unit tests for the send-result display in web/share.html.
// Run with: node --test tests/js/share-resend-enter.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const root = path.dirname(new URL(import.meta.url).pathname);
const web = path.join(root, '..', '..', 'web');
// A share page is the console itself (share-mode.js only re-addresses its calls), so the
// send result a visitor sees is the console's own.
const page = fs.readFileSync(path.join(web, 'assets', 'console-app.js'), 'utf8');
const shareMode = fs.readFileSync(path.join(web, 'assets', 'share-mode.js'), 'utf8');
const gate = fs.readFileSync(path.join(web, 'share.html'), 'utf8');

function grab(name) {
  const start = page.indexOf('  function ' + name + '(');
  assert.notEqual(start, -1, `missing function ${name}`);
  let depth = 0;
  for (let i = page.indexOf('{', start); i < page.length; i += 1) {
    if (page[i] === '{') depth += 1;
    else if (page[i] === '}') {
      depth -= 1;
      if (!depth) return page.slice(start, i + 1);
    }
  }
  throw new Error(`unbalanced ${name}`);
}

const sendResultState = new Function(grab('sendResultState') + 'return sendResultState;')();
const inputResultText = (result) => sendResultState(result).text;
const pendingClass = (result) => sendResultState(result).kind;

test('pasted_not_submitted shows the warning text', () => {
  assert.equal(inputResultText({ status: 'pasted_not_submitted', submitted: false }), '已粘贴但未提交');
});

test('sent shows the ok text', () => {
  assert.equal(inputResultText({ status: 'sent', submitted: true }), '已发送 ✓');
});

test('a missing result defaults to the sent text', () => {
  assert.equal(inputResultText(null), '已发送 ✓');
  assert.equal(inputResultText({}), '已发送 ✓');
});

test('the warning text renders with the fail class', () => {
  assert.equal(pendingClass({ status: 'pasted_not_submitted' }), 'bad');
  assert.equal(pendingClass({ status: 'sent', submitted: true }), 'ok');
  assert.equal(pendingClass({ status: 'retrying', retrying: true }), 'retrying');
});

test('sendMessage reads the response body instead of trusting HTTP 200', () => {
  const start = page.indexOf('  async function sendInput()');
  assert.notEqual(start, -1, 'missing sendInput');
  const body = page.slice(start, page.indexOf('\n  }', start));
  assert.match(body, /const d=await api\(`\/api\/panes\/\$\{encodeURIComponent\(pane\)\}\/input`/,
    'chat sends must use the parsed response');
  assert.ok(body.includes('sendResultState(d)'), 'sendInput must map the result to a status text');
});

test('the share page sends through the console, addressed to its own share', () => {
  assert.ok(shareMode.includes('share.base + url.pathname'), 'share-mode.js must scope calls to the share');
  assert.match(shareMode, /window\.fetch\s*=/, 'share-mode.js must re-address the console API calls');
  assert.ok(!gate.includes('function sendMessage'), 'the password page must not carry its own chat');
});
