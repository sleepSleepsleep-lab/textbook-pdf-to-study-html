(function () {
  'use strict';

  var MIN_FS = 14;
  var MAX_FS = 40;
  var DEFAULT_FS = 17;
  var FS_KEY = 'textbook-study-font-size';
  var root = document.documentElement;

  function toArray(list) {
    return Array.prototype.slice.call(list || []);
  }

  function storageGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (err) {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (err) {
      /* file:// storage can be disabled; the control still works for this page */
    }
  }

  function isEditableTarget(target) {
    if (!target || target.nodeType !== 1) return false;
    if (target.isContentEditable) return true;
    var tag = target.tagName ? target.tagName.toLowerCase() : '';
    return tag === 'input' || tag === 'textarea' || tag === 'select';
  }

  /* ---------- 字号：14–40px，默认 17px ---------- */
  function setupFontSize() {
    var up = document.getElementById('fs-up');
    var down = document.getElementById('fs-down');
    var reset = document.getElementById('fs-reset');
    var valueEl = document.getElementById('fs-value') || reset;
    var announcer = document.getElementById('fs-announcer');
    if (!up || !down) return;

    var current = DEFAULT_FS;

    function clamp(value) {
      return Math.max(MIN_FS, Math.min(MAX_FS, value));
    }

    function announce(text) {
      if (announcer) announcer.textContent = text;
    }

    function apply(value, shouldAnnounce) {
      var next = clamp(Math.round(value));
      current = next;
      root.style.setProperty('--fs', next + 'px');
      root.setAttribute('data-font-size', String(next));
      up.disabled = next >= MAX_FS;
      down.disabled = next <= MIN_FS;
      if (valueEl) valueEl.textContent = String(next);
      if (reset) {
        reset.disabled = next === DEFAULT_FS;
        reset.setAttribute('aria-label', '当前正文字号 ' + next + ' 像素；点击恢复默认字号 ' + DEFAULT_FS + ' 像素');
        reset.title = '当前 ' + next + 'px（范围 ' + MIN_FS + '–' + MAX_FS + 'px）\n点击恢复默认 ' + DEFAULT_FS + 'px（快捷键 0）';
      }
      up.title = '增大正文字号（快捷键 + 或 =）';
      down.title = '减小正文字号（快捷键 -）';
      if (shouldAnnounce) announce('正文字号 ' + next + ' 像素');
      storageSet(FS_KEY, String(next));
      try {
        window.dispatchEvent(new Event('resize'));
      } catch (err) {
        /* very old browsers: layout will catch up on the next scroll */
      }
    }

    function step(delta) {
      var next = current + delta;
      if (next > MAX_FS) {
        announce('已是最大正文字号 ' + MAX_FS + ' 像素');
        return;
      }
      if (next < MIN_FS) {
        announce('已是最小正文字号 ' + MIN_FS + ' 像素');
        return;
      }
      apply(next, true);
    }

    var saved = Number(storageGet(FS_KEY));
    if (saved && isFinite(saved)) current = clamp(Math.round(saved));
    apply(current, false);

    up.addEventListener('click', function () { step(1); });
    down.addEventListener('click', function () { step(-1); });
    if (reset) {
      reset.addEventListener('click', function () { apply(DEFAULT_FS, true); });
    }
    if (valueEl) {
      valueEl.addEventListener('dblclick', function () { apply(DEFAULT_FS, true); });
    }

    document.addEventListener('keydown', function (event) {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
      if (isEditableTarget(event.target)) return;
      var key = event.key;
      var handled = true;
      if (key === '+' || key === '=') {
        step(1);
      } else if (key === '-' || key === '_') {
        step(-1);
      } else if (key === '0') {
        apply(DEFAULT_FS, true);
      } else {
        handled = false;
      }
      if (handled) event.preventDefault();
    });
  }

  /* ---------- 展开/收起全部答案，只操作 details.sol ---------- */
  function setupAnswerToggle() {
    var button = document.getElementById('expand-all');
    var main = document.getElementById('main-content');
    if (!button || !main) return;
    var solutions = toArray(main.querySelectorAll('details.sol'));
    if (!solutions.length) {
      button.hidden = true;
      return;
    }

    function allOpen() {
      for (var i = 0; i < solutions.length; i += 1) {
        if (!solutions[i].open) return false;
      }
      return true;
    }

    function sync() {
      var opened = allOpen();
      button.setAttribute('aria-pressed', opened ? 'true' : 'false');
      button.setAttribute('aria-label', opened ? '收起全部答案' : '展开全部答案');
      button.title = opened ? '收起全部答案' : '展开全部答案';
    }

    button.addEventListener('click', function () {
      var shouldOpen = !allOpen();
      for (var i = 0; i < solutions.length; i += 1) {
        solutions[i].open = shouldOpen;
      }
      sync();
    });

    for (var i = 0; i < solutions.length; i += 1) {
      solutions[i].addEventListener('toggle', sync);
    }

    var openedForPrint = [];
    window.addEventListener('beforeprint', function () {
      openedForPrint = [];
      for (var j = 0; j < solutions.length; j += 1) {
        if (!solutions[j].open) {
          openedForPrint.push(solutions[j]);
          solutions[j].open = true;
        }
      }
      sync();
    });
    window.addEventListener('afterprint', function () {
      for (var j = 0; j < openedForPrint.length; j += 1) {
        openedForPrint[j].open = false;
      }
      openedForPrint = [];
      sync();
    });

    sync();
  }

  /* ---------- 窄屏目录抽屉 ---------- */
  function setupDrawer() {
    var toggle = document.getElementById('nav-toggle');
    var sidebar = document.getElementById('sidebar');
    var close = document.getElementById('nav-close');
    var backdrop = document.getElementById('nav-backdrop');
    if (!toggle || !sidebar) return;

    var open = false;
    var lastFocused = null;

    function narrow() {
      return window.innerWidth <= 1120;
    }

    function focusable() {
      return toArray(sidebar.querySelectorAll('a[href], button:not([disabled])')).filter(function (el) {
        return el.offsetWidth > 0 || el.offsetHeight > 0 || el.getClientRects().length;
      });
    }

    function openNav() {
      if (!narrow() || open) return;
      open = true;
      lastFocused = document.activeElement;
      document.body.classList.add('nav-open');
      toggle.setAttribute('aria-expanded', 'true');
      sidebar.setAttribute('role', 'dialog');
      sidebar.setAttribute('aria-modal', 'true');
      if (close) {
        try { close.focus({ preventScroll: true }); } catch (err) { close.focus(); }
        /* The drawer becomes visible via a style change in the same tick.  If
           the browser has not recalculated visibility yet, retry on the next
           frame so focus actually enters the dialog. */
        if (document.activeElement !== close && window.requestAnimationFrame) {
          window.requestAnimationFrame(function () {
            if (open && close) {
              try { close.focus({ preventScroll: true }); } catch (err) { close.focus(); }
            }
          });
        }
      }
    }

    function closeNav(restoreFocus) {
      if (!open) return;
      open = false;
      document.body.classList.remove('nav-open');
      toggle.setAttribute('aria-expanded', 'false');
      sidebar.removeAttribute('role');
      sidebar.removeAttribute('aria-modal');
      if (restoreFocus !== false && lastFocused && typeof lastFocused.focus === 'function') {
        try { lastFocused.focus({ preventScroll: true }); } catch (err) { lastFocused.focus(); }
      }
      lastFocused = null;
    }

    toggle.addEventListener('click', function () {
      if (open) closeNav(true); else openNav();
    });
    if (close) close.addEventListener('click', function () { closeNav(true); });
    if (backdrop) backdrop.addEventListener('click', function () { closeNav(true); });

    document.addEventListener('keydown', function (event) {
      if (!open) return;
      if (event.key === 'Escape' || event.key === 'Esc') {
        event.preventDefault();
        closeNav(true);
        return;
      }
      if (event.key !== 'Tab') return;
      var items = focusable();
      if (!items.length) return;
      var first = items[0];
      var last = items[items.length - 1];
      if (!sidebar.contains(document.activeElement)) {
        event.preventDefault();
        first.focus();
      } else if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });

    sidebar.addEventListener('click', function (event) {
      if (!open) return;
      var link = event.target && event.target.closest ? event.target.closest('a[href^="#"]') : null;
      if (!link) return;
      var id = link.getAttribute('href').slice(1);
      var target = document.getElementById(id);
      closeNav(false);
      if (target) {
        if (!target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
        try { target.focus({ preventScroll: true }); } catch (err) { target.focus(); }
      }
    });

    window.addEventListener('resize', function () {
      if (!narrow() && open) closeNav(false);
    });
  }

  /* ---------- 阅读进度与侧栏当前位置 ---------- */
  function setupScrollUI() {
    var fill = document.getElementById('progress-fill');
    var topbar = document.querySelector('.topbar');
    var entries = [];
    toArray(document.querySelectorAll('.toc a[href^="#"]')).forEach(function (link) {
      var href = link.getAttribute('href');
      if (!href || href.length < 2) return;
      var target = document.getElementById(href.slice(1));
      if (target) entries.push({ link: link, target: target });
    });

    var activeEntry = null;
    var ticking = false;

    function setActive(entry) {
      if (entry === activeEntry) return;
      if (activeEntry) {
        activeEntry.link.classList.remove('on');
        activeEntry.link.removeAttribute('aria-current');
      }
      activeEntry = entry || null;
      if (activeEntry) {
        activeEntry.link.classList.add('on');
        activeEntry.link.setAttribute('aria-current', 'location');
      }
    }

    function update() {
      ticking = false;
      var doc = document.documentElement;
      var body = document.body;
      var scrollTop = window.pageYOffset || doc.scrollTop || (body ? body.scrollTop : 0) || 0;
      var viewport = window.innerHeight || doc.clientHeight;
      var scrollHeight = Math.max(doc.scrollHeight, body ? body.scrollHeight : 0);

      if (fill) {
        var maxScroll = scrollHeight - viewport;
        var ratio = maxScroll > 0 ? Math.max(0, Math.min(1, scrollTop / maxScroll)) : 0;
        fill.style.width = (ratio * 100).toFixed(2) + '%';
      }

      if (!entries.length) return;
      var topbarHeight = topbar ? topbar.getBoundingClientRect().height : 0;
      var threshold = topbarHeight + Math.min(viewport * 0.3, 190);
      var atBottom = scrollTop + viewport >= scrollHeight - 2;
      var best = null;

      for (var i = 0; i < entries.length; i += 1) {
        var rect = entries[i].target.getBoundingClientRect();
        if (rect.top <= threshold) best = entries[i];
      }
      if (atBottom) best = entries[entries.length - 1];
      setActive(best);
    }

    function schedule() {
      if (ticking) return;
      ticking = true;
      if (window.requestAnimationFrame) {
        window.requestAnimationFrame(update);
      } else {
        window.setTimeout(update, 16);
      }
    }

    window.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule);
    window.addEventListener('load', schedule);
    document.addEventListener('toggle', schedule, true);
    update();
  }

  function init() {
    try { setupFontSize(); } catch (err) { /* core reading must survive enhancement failure */ }
    try { setupAnswerToggle(); } catch (err) { /* core reading must survive enhancement failure */ }
    try { setupDrawer(); } catch (err) { /* core reading must survive enhancement failure */ }
    try { setupScrollUI(); } catch (err) { /* core reading must survive enhancement failure */ }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
}());
