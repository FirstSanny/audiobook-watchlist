/* Load the listening history fragment asynchronously so the page paints immediately. */
(function () {
  var app = document.getElementById('history-app');
  if (!app) return;
  var src = app.getAttribute('data-src');
  if (!src) return;
  function fail() {
    app.innerHTML =
      '<p class="empty">Could not load your listening history right now. ' +
      '<a href="' + src.replace('/history/rows', '/history?full=1') + '">Try again</a>.</p>';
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
