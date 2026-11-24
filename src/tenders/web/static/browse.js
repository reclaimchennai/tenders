/* "Inside documents" arrives after the tender results (see
   _doc_results.html): fetch it and put it in place. On failure the section
   says so and offers the documents-only search, rather than spinning. */
(function () {
  var box = document.querySelector('[data-docs-src]');
  if (!box) return;
  fetch(box.getAttribute('data-docs-src'), { headers: { 'Accept': 'text/html' } })
    .then(function (r) { if (!r.ok) throw new Error(r.status); return r.text(); })
    .then(function (html) { box.outerHTML = html; })
    .catch(function () {
      var p = box.querySelector('.empty');
      var href = '/browse?' + box.getAttribute('data-docs-src').split('?')[1].replace(/(^|&)scope=all/, '$1scope=docs');
      if (p) p.innerHTML = 'Could not load document matches. <a href="' + href + '">Search inside documents only</a>.';
      box.removeAttribute('aria-busy');
    });
})();

/* Infinite scroll + scroll/state persistence for the search results.
   - Loads more tender cards as the sentinel nears the viewport.
   - Caches the loaded HTML + scroll position in sessionStorage keyed by the
     query, so returning to the page (e.g. after opening a tender) restores
     exactly where the user was. */
(function () {
  var list = document.getElementById('results-list');
  if (!list) return;
  var sentinel = document.getElementById('sentinel');
  var loadmore = document.getElementById('loadmore');
  var endmsg = document.getElementById('scroll-end');

  var qs = list.dataset.qs || '';
  var next = parseInt(list.dataset.next || '2', 10);
  var size = parseInt(list.dataset.size || '25', 10);
  var total = parseInt(list.dataset.total || '0', 10);
  var loading = false, done = false;
  var KEY = 'browse:' + location.search;

  function countCards() { return list.querySelectorAll('.card').length; }
  function finish() {
    done = true;
    if (loadmore) loadmore.classList.add('hidden');
    if (endmsg && countCards() > 0) endmsg.classList.remove('hidden');
  }

  function save() {
    try {
      sessionStorage.setItem(KEY, JSON.stringify({
        html: list.innerHTML, next: next, done: done,
        y: window.scrollY, t: Date.now()
      }));
    } catch (e) { /* quota — ignore */ }
  }

  // Restore prior session for this exact query (back-navigation).
  function restore() {
    var raw;
    try { raw = sessionStorage.getItem(KEY); } catch (e) { return false; }
    if (!raw) return false;
    try {
      var s = JSON.parse(raw);
      if (!s || !s.html) return false;
      list.innerHTML = s.html;
      next = s.next || next;
      done = !!s.done;
      if (done) finish();
      requestAnimationFrame(function () { window.scrollTo(0, s.y || 0); });
      return true;
    } catch (e) { return false; }
  }

  function load() {
    if (loading || done) return;
    if (countCards() >= total) { finish(); return; }
    loading = true;
    if (loadmore) loadmore.classList.remove('hidden');
    var url = '/browse?' + qs + '&page=' + next + '&partial=1';
    fetch(url, { headers: { 'X-Requested-With': 'fetch' } })
      .then(function (r) { return r.ok ? r.text() : ''; })
      .then(function (html) {
        var tmp = document.createElement('tbody');
        tmp.innerHTML = html.trim();
        var added = tmp.querySelectorAll('.card').length;
        while (tmp.firstChild) list.appendChild(tmp.firstChild);
        foldPackages();
        next += 1;
        loading = false;
        if (loadmore) loadmore.classList.add('hidden');
        if (added < size || countCards() >= total) finish();
        save();
      })
      .catch(function () { loading = false; if (loadmore) loadmore.classList.add('hidden'); });
  }

  // A notice split into packages shows as one card (packages.py). The server
  // folds repeats within a page; a package arriving on a later page is hidden
  // here, since its group's table is already on screen.
  function foldPackages() {
    var seen = {};
    list.querySelectorAll('li.card[data-pkg]').forEach(function (li) {
      var k = li.getAttribute('data-pkg');
      if (li.hidden) return;
      if (seen[k]) li.hidden = true; else seen[k] = true;
    });
  }

  restore();
  foldPackages();

  if ('IntersectionObserver' in window && sentinel) {
    var io = new IntersectionObserver(function (entries) {
      if (entries[0].isIntersecting) load();
    }, { rootMargin: '600px 0px' });
    io.observe(sentinel);
  }

  // Persist scroll position (throttled) and on leaving the page.
  var t;
  window.addEventListener('scroll', function () {
    clearTimeout(t);
    t = setTimeout(save, 250);
  }, { passive: true });
  window.addEventListener('pagehide', save);
})();

/* Sort applies on change.

   The control is a plain <select name="sort"> inside the search form, so with
   no JavaScript it still works — the reader picks an order and presses Search
   (or the Apply button the <noscript> block adds). With JavaScript, waiting for
   a second click to reorder results already on screen is a step nobody expects
   from a sort control, so the form submits itself.

   Submitted via requestSubmit() rather than submit(): submit() bypasses the
   form's own submit handlers and validation, and this form is also the one the
   watch button and the multiselect chips hang off. */
(function () {
  var sel = document.getElementById('f-sort');
  if (!sel) return;
  var form = sel.form;
  if (!form) return;
  sel.addEventListener('change', function () {
    /* Back to page 1: the reader asked for a different order, and offset 50 of
       the old order is a meaningless position in the new one. */
    var page = form.querySelector('input[name="page"]');
    if (page) page.value = '1';
    if (form.requestSubmit) form.requestSubmit();
    else form.submit();
  });
})();
