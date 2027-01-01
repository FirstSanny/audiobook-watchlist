/* Load the recommendations fragment so Discover paints immediately. */
(function () {
  var host = document.getElementById('discover-recs');
  if (!host) return;
  var src = host.getAttribute('data-recs-src');
  if (!src) return;
  var fallbackError = /^de\b/i.test(document.documentElement.lang || '')
    ? 'Empfehlungen konnten gerade nicht geladen werden. Seite neu laden zum Wiederholen.'
    : 'Recommendations could not be loaded right now. Reload the page to retry.';

  var textEl = host.querySelector('.reco-loading-text');
  var steps = [];
  if (host.getAttribute('data-ai') === '1') {
    for (var i = 1; i <= 3; i++) {
      var step = host.getAttribute('data-step-' + i);
      if (step) steps.push(step);
    }
  }
  var stepIndex = 0;
  var timer = null;
  if (steps.length > 1) {
    if (textEl) textEl.textContent = steps[0];
    timer = window.setInterval(function () {
      stepIndex = (stepIndex + 1) % steps.length;
      if (textEl) textEl.textContent = steps[stepIndex];
    }, 4000);
  }

  function stopTimer() {
    if (timer !== null) {
      window.clearInterval(timer);
      timer = null;
    }
  }

  fetch(src, { credentials: 'same-origin', headers: { Accept: 'text/html' } })
    .then(function (response) {
      if (!response.ok) throw new Error('recommendations failed');
      return response.text();
    })
    .then(function (html) {
      stopTimer();
      host.innerHTML = html;
      var nextValue = window.location.pathname + window.location.search;
      var nextFields = host.querySelectorAll('input[name="next"]');
      for (var n = 0; n < nextFields.length; n++) {
        nextFields[n].value = nextValue;
      }
      host.classList.add('reco-loaded');
    })
    .catch(function () {
      stopTimer();
      var message = host.getAttribute('data-loading-error') || fallbackError;
      host.innerHTML = '';
      var note = document.createElement('p');
      note.className = 'empty';
      note.setAttribute('role', 'alert');
      note.textContent = message;
      host.appendChild(note);
    });
})();
