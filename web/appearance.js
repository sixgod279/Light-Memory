/* One appearance preference for the atlas and the workbench in this browser. */
(() => {
  'use strict';
  const key = 'light-memory.appearance';
  const root = document.documentElement;
  const normalize = value => value === 'light' ? 'light' : 'regular';
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  let activeReveal = null;

  // These pseudo-elements belong to the document, outside the switch's shadow tree.
  const revealStyle = document.createElement('style');
  revealStyle.textContent = `
    .memory-toolbar {
      position:fixed; inset:0 0 auto; z-index:3; display:flex; align-items:center;
      box-sizing:border-box; height:56px; gap:8px; padding:0 clamp(10px,1.6vw,28px);
      background:#101011; border-bottom:1px solid #28282b; user-select:none;
      -webkit-app-region:drag; app-region:drag;
    }
    .memory-toolbar :is(memory-appearance,button) { -webkit-app-region:no-drag; app-region:no-drag; }
    html[data-appearance-reveal]::view-transition { pointer-events:none }
    html[data-appearance-reveal]::view-transition-group(root),
    html[data-appearance-reveal]::view-transition-old(root) { animation:none }
    html[data-appearance-reveal]::view-transition-old(root),
    html[data-appearance-reveal]::view-transition-new(root) { mix-blend-mode:normal }
    html[data-appearance-reveal]::view-transition-new(root) {
      animation:memory-reveal 1050ms cubic-bezier(.42,.02,.42,1) both;
    }
    @keyframes memory-reveal {
      from { clip-path:circle(0px at var(--reveal-x) var(--reveal-y)) }
      to { clip-path:circle(var(--reveal-radius) at var(--reveal-x) var(--reveal-y)) }
    }`;
  document.head.append(revealStyle);

  function restore() {
    try { changeMode(localStorage.getItem(key)); } catch { /* Session still works without storage. */ }
  }
  function apply(value) {
    const mode = normalize(value);
    if (root.dataset.appearance === mode) return;
    root.dataset.appearance = mode;
    window.dispatchEvent(new Event('memory-appearance-change'));
  }
  function changeMode(value, origin) {
    const mode = normalize(value);
    if (activeReveal) {
      activeReveal.skipTransition();
      activeReveal = null;
    }
    if (!origin || root.dataset.appearance === mode || reducedMotion.matches ||
        document.hidden || !document.startViewTransition) {
      delete root.dataset.appearanceReveal;
      apply(mode);
      return;
    }

    const {x, y} = origin;
    const radius = Math.hypot(Math.max(x, innerWidth-x), Math.max(y, innerHeight-y));
    root.style.setProperty('--reveal-x', x+'px');
    root.style.setProperty('--reveal-y', y+'px');
    root.style.setProperty('--reveal-radius', (Math.ceil(radius)+1)+'px');
    root.dataset.appearanceReveal = '';

    // The browser holds the old screen while the atlas paints the destination layout.
    const reveal = document.startViewTransition(() => {
      if (activeReveal === reveal) apply(mode);
    });
    activeReveal = reveal;
    const finish = () => {
      if (activeReveal !== reveal) return;
      activeReveal = null;
      delete root.dataset.appearanceReveal;
    };
    reveal.ready.catch(() => {}); // Skipping a snapshot still runs its update callback.
    reveal.finished.then(finish, finish);
  }
  window.addEventListener('resize', () => activeReveal?.skipTransition());
  reducedMotion.addEventListener('change', () => {
    if (reducedMotion.matches) activeReveal?.skipTransition();
  });
  restore();
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === null) restore();
  });
  window.addEventListener('pageshow', restore);

  class MemoryAppearance extends HTMLElement {
    constructor() {
      super();
      const shadow = this.attachShadow({mode:'open'});
      shadow.innerHTML = `<style>
        :host{display:inline-flex;flex:none;color-scheme:dark;vertical-align:middle}
        fieldset{position:relative;isolation:isolate;display:grid;grid-template-columns:1fr 1fr;
          width:166px;box-sizing:border-box;margin:0;padding:3px;border:1px solid #363637;
          border-radius:99px;background:#151516;font:500 13px/1.1 "Segoe UI","Microsoft YaHei UI",sans-serif}
        fieldset::before{content:"";position:absolute;z-index:-1;top:3px;bottom:3px;left:3px;
          width:calc((100% - 6px)/2);border-radius:99px;background:#39393b;box-shadow:inset 0 1px #ffffff15;
          transition:transform 350ms cubic-bezier(.26,1.48,.41,1),background-color 160ms ease}
        fieldset:has([value="light"]:checked)::before{transform:translateX(100%);background:#273b47}
        label{position:relative;display:grid;place-items:center;min-height:34px;color:#a7a7aa;
          white-space:nowrap;cursor:pointer;user-select:none;border-radius:99px}
        label:hover,label:has(:checked){color:#fafafa}
        label:has(:focus-visible){outline:2px solid #bcd9dd;outline-offset:1px}
        input{position:absolute;inset:0;width:100%;height:100%;margin:0;opacity:0;cursor:pointer}
        :host-context([data-appearance="light"]) fieldset{background:#0d1923;border-color:#354651}
        @media(pointer:coarse){label{min-height:40px}}
        @media(prefers-reduced-motion:reduce){fieldset::before{transition:none}}
      </style><fieldset aria-label="显示模式">
        <label><input type="radio" name="appearance" value="regular">常规</label>
        <label><input type="radio" name="appearance" value="light">记忆之光</label>
      </fieldset>`;
      this.sync = () => {
        shadow.querySelector('input[value="' + normalize(root.dataset.appearance) + '"]').checked = true;
      };
      let clickPoint = null;
      shadow.addEventListener('click', event => {
        clickPoint = event.detail > 0 ? {x:event.clientX, y:event.clientY} : null;
      }, true);
      shadow.addEventListener('keydown', () => { clickPoint = null; });
      const select = (option, point) => {
        const mode = option.value;
        const rect = option.getBoundingClientRect();
        changeMode(mode, point || {x:rect.left+rect.width/2, y:rect.top+rect.height/2});
        try { localStorage.setItem(key, mode); } catch { /* Keep the in-window selection. */ }
      };
      shadow.addEventListener('change', event => {
        select(event.target, clickPoint);
        clickPoint = null;
      });
      // During a root snapshot Chromium sends physical clicks to <html>.
      // Keep the visible switch usable when the user reverses the transition.
      this.onSnapshotClick = event => {
        if (!activeReveal || event.target !== root || !event.detail) return;
        const x = event.clientX, y = event.clientY;
        for (const option of shadow.querySelectorAll('input')) {
          const rect = option.getBoundingClientRect();
          if (x < rect.left || x >= rect.right || y < rect.top || y >= rect.bottom) continue;
          if (!option.checked) {
            option.checked = true;
            option.focus({preventScroll:true});
            select(option, {x,y});
          }
          return;
        }
      };
    }
    connectedCallback() {
      this.sync();
      window.addEventListener('memory-appearance-change', this.sync);
      root.addEventListener('click', this.onSnapshotClick);
    }
    disconnectedCallback() {
      window.removeEventListener('memory-appearance-change', this.sync);
      root.removeEventListener('click', this.onSnapshotClick);
    }
  }
  customElements.define('memory-appearance', MemoryAppearance);
})();
