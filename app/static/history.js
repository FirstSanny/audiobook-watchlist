/* Load the listening history and recommendation fragments so the page paints immediately. */
(function () {
  var german = /^de\b/i.test(document.documentElement.lang || '');

  function loadFragment(element, source, label, fallbackLabel, fallbackLink) {
    if (!element || !source) return;
    fetch(source, { credentials: 'same-origin', headers: { Accept: 'text/html' } })
      .then(function (response) {
        if (!response.ok) throw new Error(label + ' failed');
        return response.text();
      })
      .then(function (html) {
        element.innerHTML = html;
      })
      .catch(function () {
        element.innerHTML = german
          ? '<p class="empty">' + fallbackLabel + ' konnte gerade nicht geladen werden. ' +
            '<a href="' + fallbackLink + '">Erneut versuchen</a>.</p>'
          : '<p class="empty">' + fallbackLabel + ' could not be loaded right now. ' +
            '<a href="' + fallbackLink + '">Try again</a>.</p>';
      });
  }

  var recs = document.getElementById('history-recs');
  if (recs) {
    var recsSrc = recs.getAttribute('data-recs-src');
    loadFragment(
      recs,
      recsSrc,
      german ? 'Empfehlungen' : 'Recommendations',
      german ? 'Deine Empfehlungen' : 'Your recommendations',
      '/history'
    );
  }

  var app = document.getElementById('history-app');
  if (app) {
    var src = app.getAttribute('data-src');
    if (src) {
      var link = src.replace('/history/rows', '/history?full=1');
      loadFragment(
        app,
        src,
        german ? 'Hörverlauf' : 'Listening history',
        german ? 'Dein Hörverlauf' : 'Your listening history',
        link
      );
    }
  }
})();
