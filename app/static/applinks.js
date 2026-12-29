/* Open Audiobookshelf and Audible links in their native mobile apps and fall
   back to the normal web link when the app is not installed. */
(function () {
  var FALLBACK_DELAY_MS = 1500;

  function mobilePlatform() {
    var ua = navigator.userAgent || '';
    if (/Android/i.test(ua)) return 'android';
    if (/iPhone|iPad|iPod/i.test(ua)) return 'ios';
    if (/Macintosh/i.test(ua) && navigator.maxTouchPoints > 1) return 'ios';
    return '';
  }

  function buildAndroidIntent(link, appUrl) {
    var pkg = link.dataset.appPackage;
    if (!pkg) return '';
    var scheme = link.dataset.appIntentScheme || appUrl.slice(0, appUrl.indexOf(':'));
    var source = scheme === 'https' || scheme === 'http' ? link.href : appUrl;
    var path = source.slice(source.indexOf('://') + 3);
    return (
      'intent://' +
      path +
      '#Intent;scheme=' +
      scheme +
      ';package=' +
      pkg +
      ';S.browser_fallback_url=' +
      encodeURIComponent(link.href) +
      ';end'
    );
  }

  function openWithFallback(targetUrl, fallbackUrl) {
    var left = false;
    var timer = null;

    function cleanup() {
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('pagehide', onLeave);
      if (timer) clearTimeout(timer);
    }

    function onLeave() {
      left = true;
      cleanup();
    }

    function onVisibility() {
      if (document.hidden) onLeave();
    }

    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('pagehide', onLeave);
    timer = window.setTimeout(function () {
      cleanup();
      if (!left && !document.hidden) window.location.href = fallbackUrl;
    }, FALLBACK_DELAY_MS);
    window.location.href = targetUrl;
  }

  document.addEventListener('click', function (event) {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    var link = event.target && event.target.closest ? event.target.closest('a[data-app-url]') : null;
    if (!link) return;
    var platform = mobilePlatform();
    if (!platform) return;
    var appUrl = link.dataset.appUrl;
    if (!appUrl) return;
    event.preventDefault();
    if (platform === 'android') {
      var intentUrl = buildAndroidIntent(link, appUrl);
      if (intentUrl) {
        openWithFallback(intentUrl, link.href);
        return;
      }
    }
    openWithFallback(appUrl, link.href);
  });
})();
