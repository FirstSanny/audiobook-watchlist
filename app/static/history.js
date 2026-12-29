/* Load the listening history fragment asynchronously so the page paints immediately. */
(function () {
  var app = document.getElementById('history-app');
  if (!app) return;
  var src = app.getAttribute('data-src');
  if (!src) return;
  var german = /^de\b/i.test(document.documentElement.lang || '');
  function fail() {
    var link = src.replace('/history/rows', '/history?full=1');
    app.innerHTML = german
      ? '<p class="empty">Dein Hörverlauf konnte gerade nicht geladen werden. ' +
        '<a href="' + link + '">Erneut versuchen</a>.</p>'
      : '<p class="empty">Could not load your listening history right now. ' +
        '<a href="' + link + '">Try again</a>.</p>';
  }
  fetch(src, { credentials: 'same-origin', headers: { Accept: 'text/html' } })
    .then(function (response) {
      if (!response.ok) throw new Error('history failed');
      return response.text();
    })
    .then(function (html) {
      app.innerHTML = html;
    })
    .catch(fail);
})();
