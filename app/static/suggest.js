/* Typeahead suggestions for every search box: titles, authors, narrators and
   series from three characters on. Server: GET /search/suggest?q=... */
(function () {
  var MIN_LENGTH = 3;
  var DEBOUNCE_MS = 220;
  var german = /^de\b/i.test(document.documentElement.lang || '');
  var LABELS = german
    ? {
        titles: 'Titel',
        authors: 'Autoren',
        narrators: 'Sprecher',
        series: 'Serien',
        author: 'Autor',
        narrator: 'Sprecher',
        seriesOne: 'Serie',
      }
    : {
        titles: 'Titles',
        authors: 'Authors',
        narrators: 'Narrators',
        series: 'Series',
        author: 'Author',
        narrator: 'Narrator',
        seriesOne: 'Series',
      };
  var inputs = document.querySelectorAll('input[type="search"][name="q"]');
  if (!inputs.length) return;

  inputs.forEach(function (input) {
    var form = input.closest('form');
    if (!form) return;
    var box = document.createElement('div');
    box.className = 'suggest-box';
    box.hidden = true;
    box.setAttribute('role', 'listbox');
    box.id = 'suggest-' + Math.random().toString(36).slice(2, 8);
    form.classList.add('has-suggest');
    form.appendChild(box);
    input.setAttribute('autocomplete', 'off');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-expanded', 'false');
    input.setAttribute('aria-controls', box.id);

    var timer = null;
    var requestSeq = 0;
    var options = [];
    var activeIndex = -1;

    function close() {
      box.hidden = true;
      box.innerHTML = '';
      options = [];
      activeIndex = -1;
      input.setAttribute('aria-expanded', 'false');
    }

    function highlight() {
      options.forEach(function (option, index) {
        if (index === activeIndex) {
          option.classList.add('is-active');
          option.setAttribute('aria-selected', 'true');
          option.scrollIntoView({ block: 'nearest' });
        } else {
          option.classList.remove('is-active');
          option.setAttribute('aria-selected', 'false');
        }
      });
    }

    function buildGroup(label, entries) {
      if (!entries.length) return;
      var heading = document.createElement('div');
      heading.className = 'suggest-heading';
      heading.textContent = label;
      box.appendChild(heading);
      entries.forEach(function (entry) {
        var link = document.createElement('a');
        link.className = 'suggest-option';
        link.href = entry.url;
        link.setAttribute('role', 'option');
        link.setAttribute('aria-selected', 'false');
        var name = document.createElement('span');
        name.className = 'suggest-label';
        name.textContent = entry.label;
        link.appendChild(name);
        if (entry.meta) {
          var meta = document.createElement('span');
          meta.className = 'suggest-meta';
          meta.textContent = entry.meta;
          link.appendChild(meta);
        }
        box.appendChild(link);
        options.push(link);
      });
    }

    function render(data) {
      box.innerHTML = '';
      options = [];
      activeIndex = -1;
      buildGroup(
        LABELS.titles,
        (data.titles || []).map(function (item) {
          return { label: item.title, meta: (item.authors || []).join(', '), url: item.url };
        })
      );
      buildGroup(
        LABELS.authors,
        (data.authors || []).map(function (item) {
          return { label: item.name, meta: LABELS.author, url: item.url };
        })
      );
      buildGroup(
        LABELS.narrators,
        (data.narrators || []).map(function (item) {
          return { label: item.name, meta: LABELS.narrator, url: item.url };
        })
      );
      buildGroup(
        LABELS.series,
        (data.series || []).map(function (item) {
          return { label: item.name, meta: LABELS.seriesOne, url: item.url };
        })
      );
      box.hidden = options.length === 0;
      input.setAttribute('aria-expanded', options.length ? 'true' : 'false');
    }

    function load(query) {
      var seq = ++requestSeq;
      fetch('/search/suggest?q=' + encodeURIComponent(query), {
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
      })
        .then(function (response) {
          if (!response.ok) throw new Error('suggest failed');
          return response.json();
        })
        .then(function (data) {
          if (seq !== requestSeq) return;
          if ((input.value || '').trim() !== query) return;
          render(data);
        })
        .catch(function () {
          if (seq === requestSeq) close();
        });
    }

    input.addEventListener('input', function () {
      var query = (input.value || '').trim();
      if (query.length < MIN_LENGTH) {
        requestSeq++;
        close();
        if (timer) clearTimeout(timer);
        return;
      }
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () {
        load(query);
      }, DEBOUNCE_MS);
    });

    input.addEventListener('keydown', function (event) {
      if (box.hidden || !options.length) return;
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        activeIndex = (activeIndex + 1) % options.length;
        highlight();
      } else if (event.key === 'ArrowUp') {
        event.preventDefault();
        activeIndex = (activeIndex - 1 + options.length) % options.length;
        highlight();
      } else if (event.key === 'Enter' && activeIndex >= 0 && options[activeIndex]) {
        event.preventDefault();
        window.location.href = options[activeIndex].href;
      } else if (event.key === 'Escape') {
        close();
      }
    });

    document.addEventListener('click', function (event) {
      if (!form.contains(event.target)) close();
    });
  });
})();
