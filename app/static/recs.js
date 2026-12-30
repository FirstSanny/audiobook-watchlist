/* Load the recommendations fragment so Discover paints immediately. */
(function () {
  var host = document.getElementById('discover-recs');
  if (!host) return;
  var src = host.getAttribute('data-recs-src');
  if (!src) return;
  var german = /^de\b/i.test(document.documentElement.lang || '');
  fetch(src, { credentials: 'same-origin', headers: { Accept: 'text/html' } })
    .then(function (response) {
      if (!response.ok) throw new Error('recommendations failed');
      return response.text();
    })
    .then(function (html) {
      host.innerHTML = html;
    })
    .catch(function () {
      host.innerHTML = german
        ? '<p class="empty">Empfehlungen konnten gerade nicht geladen werden. Seite neu laden zum Wiederholen.</p>'
        : '<p class="empty">Recommendations could not be loaded right now. Reload the page to retry.</p>';
    });
})();
