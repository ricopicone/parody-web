/* Reader-selectable variants (see parody_web/variants.py).

   The page carries every option; CSS keyed on <html data-variant-X="opt">
   hides the others. A click on a switch link changes that attribute in place,
   moves ids between the shown and hidden copies (a figure exists in each, and
   only the shown one may hold the anchor), remembers the choice in a cookie
   and, for a signed-in reader, tells the server, and takes a ?<dimension>=
   the reader arrived with out of the url. No reload, no scroll. */
(function () {
  'use strict';
  var COOKIE_PREFIX = 'parody_variant_';
  var MAX_AGE = 365 * 24 * 3600;

  function swapIds(root, dimension, options, chosen, otherHidden) {
    // class selectors of every unselected option, other dimensions included
    var hidden = (otherHidden || []).map(function (c) { return '.' + c; });
    options.forEach(function (option) {
      var cls = '.' + dimension + '-' + option;
      if (option === chosen) return;
      hidden.push(cls);
      Array.prototype.forEach.call(root.querySelectorAll(cls), function (box) {
        var nodes = [box].concat(Array.prototype.slice.call(
          box.querySelectorAll('[id]')));
        nodes.forEach(function (el) {
          if (el.hasAttribute('id')) {
            el.setAttribute('data-variant-id', el.getAttribute('id'));
            el.removeAttribute('id');
          }
        });
      });
    });
    var shown = '.' + dimension + '-' + chosen;
    Array.prototype.forEach.call(root.querySelectorAll(shown), function (box) {
      var nodes = [box].concat(Array.prototype.slice.call(
        box.querySelectorAll('[data-variant-id]')));
      nodes.forEach(function (el) {
        if (!el.hasAttribute('data-variant-id')) return;
        // still inside a hidden option of some dimension: keep it moved aside
        if (hidden.some(function (cls) { return el.closest(cls); })) return;
        el.setAttribute('id', el.getAttribute('data-variant-id'));
        el.removeAttribute('data-variant-id');
      });
    });
  }

  function readCookie(name) {
    var parts = (typeof document !== 'undefined' ? document.cookie : '')
      .split(';');
    for (var i = 0; i < parts.length; i++) {
      var kv = parts[i].trim();
      if (kv.indexOf(name + '=') === 0) return decodeURIComponent(kv.slice(name.length + 1));
    }
    return '';
  }

  // `search` (location.search) without the `name` parameter; every other
  // parameter is kept as written.
  function withoutParam(search, name) {
    var query = search.charAt(0) === '?' ? search.slice(1) : search;
    if (!query) return search;
    var kept = query.split('&').filter(function (pair) {
      var key = pair.split('=')[0];
      try { key = decodeURIComponent(key.replace(/\+/g, ' ')); } catch (e) {}
      return key !== name;
    });
    return kept.length ? '?' + kept.join('&') : '';
  }

  function choose(dimension, option) {
    var root = document.documentElement;
    var switches = document.querySelectorAll(
      '.variant-switch[data-dimension="' + dimension + '"]');
    var options = [];
    Array.prototype.forEach.call(switches, function (sw) {
      Array.prototype.forEach.call(sw.querySelectorAll('a[data-option]'), function (a) {
        var key = a.getAttribute('data-option');
        if (options.indexOf(key) < 0) options.push(key);
        if (key === option) a.setAttribute('aria-current', 'true');
        else a.removeAttribute('aria-current');
      });
    });
    root.setAttribute('data-variant-' + dimension, option);
    var others = [];
    Array.prototype.forEach.call(
      document.querySelectorAll('.variant-switch[data-dimension]'), function (sw) {
        var d = sw.getAttribute('data-dimension');
        if (d === dimension) return;
        Array.prototype.forEach.call(sw.querySelectorAll('a[data-option]'), function (a) {
          var c = d + '-' + a.getAttribute('data-option');
          if (!a.hasAttribute('aria-current') && others.indexOf(c) < 0) others.push(c);
        });
      });
    swapIds(document, dimension, options, option, others);
    document.cookie = COOKIE_PREFIX + dimension + '=' + encodeURIComponent(option) +
      '; path=/; max-age=' + MAX_AGE + '; SameSite=Lax' +
      (location.protocol === 'https:' ? '; Secure' : '');
    // A ?<dimension>=… the reader arrived with outranks the cookie: left in
    // the url, a reload would undo this choice and overwrite the cookie.
    var search = withoutParam(location.search, dimension);
    if (search !== location.search && typeof history !== 'undefined' &&
        history.replaceState) {
      try {
        history.replaceState(history.state, '',
          location.pathname + search + location.hash);
      } catch (e) { /* the cookie holds the choice; only a reload is wrong */ }
    }
    var url = switches.length && switches[0].getAttribute('data-save-url');
    if (url) {
      var body = new URLSearchParams();
      body.set('dimension', dimension);
      body.set('option', option);
      try {
        fetch(url, {
          method: 'POST', body: body, credentials: 'same-origin',
          // Finish the save even if the reader leaves the page right away;
          // for a signed-in reader the account choice wins on the next page.
          keepalive: true,
          headers: { 'X-CSRFToken': readCookie('csrftoken') }
        }).catch(function () {});
      } catch (e) { /* the cookie already holds the choice */ }
    }
  }

  var api = { swapIds: swapIds, withoutParam: withoutParam, choose: choose };
  if (typeof globalThis !== 'undefined') globalThis.parodyVariants = api;

  if (typeof document === 'undefined') return;
  document.addEventListener('click', function (event) {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey ||
        event.ctrlKey || event.shiftKey || event.altKey) return;
    var link = event.target.closest && event.target.closest(
      '.variant-switch a[data-option]');
    if (!link) return;
    var sw = link.closest('.variant-switch');
    event.preventDefault();
    choose(sw.getAttribute('data-dimension'), link.getAttribute('data-option'));
  });
})();
