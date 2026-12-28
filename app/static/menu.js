/* Close the header menus when clicking elsewhere, pressing Escape or opening another one. */
(function () {
  var menus = document.querySelectorAll('header .menu');
  if (!menus.length) return;
  document.addEventListener('click', function (event) {
    menus.forEach(function (menu) {
      if (menu.open && !menu.contains(event.target)) menu.open = false;
    });
  });
  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape') return;
    menus.forEach(function (menu) {
      if (menu.open) menu.open = false;
    });
  });
  menus.forEach(function (menu) {
    menu.addEventListener('toggle', function () {
      if (!menu.open) return;
      menus.forEach(function (other) {
        if (other !== menu && other.open) other.open = false;
      });
    });
  });
})();
