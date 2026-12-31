/* Unified Discover search: switch between catalogue search and AI recommendation. */
(function () {
  var card = document.getElementById('search-combined');
  if (!card) return;
  var modeInput = document.getElementById('unified-mode');
  var input = document.getElementById('unified-q');
  var label = document.getElementById('unified-label');
  var button = document.getElementById('unified-go');
  var hint = document.getElementById('unified-hint');
  var chips = document.getElementById('unified-chips');
  var buttons = card.querySelectorAll('.seg-btn');
  var STORE = 'watchlist.discoverSearchMode';

  function text(mode, kind) {
    return card.getAttribute('data-' + kind + '-' + mode) || '';
  }

  function apply(mode) {
    if (!modeInput || (mode !== 'ai' && mode !== 'catalog')) return;
    modeInput.value = mode;
    for (var i = 0; i < buttons.length; i++) {
      var active = buttons[i].getAttribute('data-mode') === mode;
      buttons[i].setAttribute('aria-pressed', active ? 'true' : 'false');
    }
    if (label) label.textContent = text(mode, 'label');
    if (input) input.placeholder = text(mode, 'placeholder');
    if (button) button.textContent = text(mode, 'button');
    if (hint) hint.textContent = text(mode, 'hint');
    if (chips) chips.hidden = mode !== 'catalog';
    card.setAttribute('data-mode', mode);
  }

  for (var i = 0; i < buttons.length; i++) {
    buttons[i].addEventListener('click', function () {
      var mode = this.getAttribute('data-mode');
      apply(mode);
      try {
        window.localStorage.setItem(STORE, mode);
      } catch (err) {
        /* storage blocked (private mode) – the switch still works for this page */
      }
      if (input) input.focus();
    });
  }

  if (card.getAttribute('data-remember') === '1' && modeInput) {
    var stored = null;
    try {
      stored = window.localStorage.getItem(STORE);
    } catch (err) {
      stored = null;
    }
    if ((stored === 'ai' || stored === 'catalog') && stored !== modeInput.value) {
      apply(stored);
    }
  }
})();
