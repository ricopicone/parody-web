import { strict as assert } from 'node:assert';
import { test } from 'node:test';
import '../parody_web/static/parody_web/js/variants.js';

const { swapIds } = globalThis.parodyVariants;

// A tiny tree with just the DOM surface swapIds uses.
function el(classes, attrs = {}, children = []) {
  const node = {
    classes, attrs: { ...attrs }, children, parent: null,
    hasAttribute(n) { return n in this.attrs; },
    getAttribute(n) { return this.attrs[n]; },
    setAttribute(n, v) { this.attrs[n] = v; },
    removeAttribute(n) { delete this.attrs[n]; },
    all() { return this.children.flatMap((c) => [c, ...c.all()]); },
    matches(sel) {
      if (sel === '[id]') return 'id' in this.attrs;
      if (sel === '[data-variant-id]') return 'data-variant-id' in this.attrs;
      return sel.startsWith('.') && this.classes.includes(sel.slice(1));
    },
    querySelectorAll(sel) { return this.all().filter((n) => n.matches(sel)); },
    closest(sel) {
      for (let n = this; n; n = n.parent) if (n.matches(sel)) return n;
      return null;
    },
  };
  children.forEach((c) => { c.parent = node; });
  return node;
}

function page() {
  const m = el(['analysis-matlab'], {}, [el([], { id: 'fig' })]);
  const p = el(['analysis-python'], {}, [el([], { 'data-variant-id': 'fig' })]);
  const free = el([], { id: 'other' });
  return { m, p, free, root: el([], {}, [m, p, free]) };
}

test('switching moves the id to the newly shown copy', () => {
  const { m, p, free, root } = page();
  swapIds(root, 'analysis', ['matlab', 'python'], 'python');
  assert.equal(m.children[0].attrs.id, undefined);
  assert.equal(m.children[0].attrs['data-variant-id'], 'fig');
  assert.equal(p.children[0].attrs.id, 'fig');
  assert.equal(p.children[0].attrs['data-variant-id'], undefined);
  assert.equal(free.attrs.id, 'other', 'ids outside any option stay');
});

test('switching back restores it, and twice is the same as once', () => {
  const { m, p, root } = page();
  swapIds(root, 'analysis', ['matlab', 'python'], 'python');
  swapIds(root, 'analysis', ['matlab', 'python'], 'python');
  swapIds(root, 'analysis', ['matlab', 'python'], 'matlab');
  assert.equal(m.children[0].attrs.id, 'fig');
  assert.equal(p.children[0].attrs['data-variant-id'], 'fig');
  assert.equal(p.children[0].attrs.id, undefined);
});

test('an id inside a hidden option of ANOTHER dimension stays aside', () => {
  // python copy shown for analysis, but nested in a hidden "tight" box
  const inner = el([], { 'data-variant-id': 'fig' });
  const p = el(['analysis-python'], {}, [inner]);
  const loose = el(['density-loose'], {}, [p]);
  const root = el([], {}, [loose]);
  swapIds(root, 'analysis', ['matlab', 'python'], 'python', ['density-loose']);
  assert.equal(inner.attrs.id, undefined, 'still moved aside');
  assert.equal(inner.attrs['data-variant-id'], 'fig');
  swapIds(root, 'analysis', ['matlab', 'python'], 'python', []);
  assert.equal(inner.attrs.id, 'fig', 'restored when its box is shown');
});

const { withoutParam, choose } = globalThis.parodyVariants;

test('withoutParam drops only that parameter', () => {
  assert.equal(withoutParam('?analysis=python', 'analysis'), '');
  assert.equal(withoutParam('?ed=b&analysis=python', 'analysis'), '?ed=b');
  assert.equal(withoutParam('?analysis=python&ed=b&q=a%20b', 'analysis'),
               '?ed=b&q=a%20b');
  assert.equal(withoutParam('?ed=b', 'analysis'), '?ed=b');
  assert.equal(withoutParam('', 'analysis'), '');
  assert.equal(withoutParam('?analysisx=1&analysis', 'analysis'), '?analysisx=1');
});

test('choosing drops the dimension from the url, keeping the rest', () => {
  const link = (option) => ({
    attrs: { 'data-option': option },
    getAttribute(n) { return this.attrs[n]; },
    setAttribute(n, v) { this.attrs[n] = v; },
    removeAttribute(n) { delete this.attrs[n]; },
    hasAttribute(n) { return n in this.attrs; },
  });
  const sw = {
    links: [link('matlab'), link('python')],
    getAttribute(n) { return n === 'data-dimension' ? 'analysis' : null; },
    querySelectorAll() { return this.links; },
  };
  const calls = [];
  const saved = {};
  for (const k of ['document', 'location', 'history']) saved[k] = globalThis[k];
  globalThis.document = {
    cookie: '',
    documentElement: { setAttribute() {} },
    querySelectorAll(sel) { return sel.startsWith('.variant-switch') ? [sw] : []; },
  };
  globalThis.location = { search: '?ed=b&analysis=python', pathname: '/one/alpha/',
                          hash: '#fig:x', protocol: 'http:' };
  globalThis.history = { state: null, replaceState(...a) { calls.push(a); } };
  try {
    choose('analysis', 'matlab');
    assert.deepEqual(calls, [[null, '', '/one/alpha/?ed=b#fig:x']]);
    assert.match(globalThis.document.cookie, /^parody_variant_analysis=matlab;/);
    calls.length = 0;
    globalThis.location.search = '?ed=b';
    choose('analysis', 'python');
    assert.deepEqual(calls, [], 'nothing to drop: the url is left alone');
  } finally {
    for (const k of Object.keys(saved)) globalThis[k] = saved[k];
  }
});

test('choose saves to the account with keepalive, so leaving at once keeps it', async () => {
  const sw = {
    getAttribute: (n) => (n === 'data-save-url' ? '/variant/' : null),
    querySelectorAll: () => [],
  };
  const calls = [];
  const saved = {
    document: globalThis.document, location: globalThis.location, fetch: globalThis.fetch,
  };
  globalThis.document = {
    documentElement: { setAttribute() {} },
    querySelectorAll: (sel) => (sel.includes('data-dimension="analysis"') ? [sw] : []),
    cookie: 'csrftoken=tok',
  };
  globalThis.location = { search: '', pathname: '/s/', hash: '', protocol: 'http:' };
  globalThis.fetch = (url, opts) => { calls.push([url, opts]); return Promise.resolve(); };
  try {
    globalThis.parodyVariants.choose('analysis', 'python');
  } finally {
    Object.assign(globalThis, saved);
  }
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], '/variant/');
  assert.equal(calls[0][1].method, 'POST');
  assert.equal(calls[0][1].keepalive, true);
  assert.equal(calls[0][1].body.get('option'), 'python');
});
