// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Display-only highlight overlay for product demos (.claude/skills/product-demo/SKILL.md).
// Install it with the chrome-devtools MCP `evaluate_script` tool, passing this file as
// `sourcePath`, once after every full page load. It defines:
//
//   await window.__hl({...})   draw a box (and optional arrow) around an element
//   window.__hlClear()         remove every box
//
// __hl options (one target, plus any in `also`, are boxed together):
//   text      visible text of the element to find (smallest element holding it)
//   exact     match `text` exactly instead of as a substring
//   selector  CSS selector to search within; with `text`, the first match containing it
//   index     pick the n-th match (default 0)
//   closest   expand to the nearest ancestor matching this selector (for a form field,
//             '.compact-form-field' is the whole field: label, help text and control)
//   up        expand to the n-th parent element
//   also      more targets [{text|selector, ...}] boxed with the first, for a group of rows
//   withListbox  include an open dropdown list ([role="listbox"]) in the box, so a box
//             drawn while a picklist is open covers every option instead of cutting
//             across them
//   pad       padding in px (default 8)
//   arrow     'left' or 'top' to add an arrow pointing at the box
//   keep      keep the boxes already drawn (default clears them first)
//   noScroll  do not scroll; by default an element outside the viewport is scrolled
//             to the middle of it first
//   block     'start' to scroll the element near the top instead of the middle
//
// It returns {ok, inView, rect}. Treat inView: false as a failed step: the viewer
// would be told about something off the screen.
() => {
  if (window.__hl) return 'already';
  const layer = document.createElement('div');
  layer.id = '__demo_hl_layer';
  Object.assign(layer.style, {
    position: 'fixed', inset: '0', pointerEvents: 'none', zIndex: '2147483646',
  });
  document.body.appendChild(layer);
  const active = [];

  const visibleText = (el) => (el.innerText || el.textContent || '').trim();

  const find = (o) => {
    let el = null;
    if (o.selector) {
      const all = [...document.querySelectorAll(o.selector)];
      el = o.text ? all.find((e) => visibleText(e).includes(o.text)) : all[o.index || 0];
    } else if (o.text) {
      const cands = [...document.querySelectorAll('body *')].filter((e) => {
        if (e.closest('#__demo_hl_layer')) return false;
        const t = visibleText(e);
        if (!(o.exact ? t === o.text : t.includes(o.text))) return false;
        const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      });
      cands.sort((a, b) => {
        const ra = a.getBoundingClientRect();
        const rb = b.getBoundingClientRect();
        return ra.width * ra.height - rb.width * rb.height;
      });
      el = cands[o.index || 0] || null;
    }
    if (el && o.closest) el = el.closest(o.closest) || el;
    for (let i = 0; el && i < (o.up || 0); i++) el = el.parentElement;
    return el;
  };

  const rectOf = (els, pad) => {
    const rs = els.map((e) => e.getBoundingClientRect());
    const l = Math.min(...rs.map((r) => r.left)) - pad;
    const t = Math.min(...rs.map((r) => r.top)) - pad;
    const r = Math.max(...rs.map((x) => x.right)) + pad;
    const b = Math.max(...rs.map((x) => x.bottom)) + pad;
    return { l, t, w: r - l, h: b - t };
  };

  const draw = (els, o) => {
    const pad = o.pad ?? 8;
    const box = document.createElement('div');
    Object.assign(box.style, {
      position: 'fixed', border: '4px solid #ff9900', borderRadius: '10px',
      boxShadow: '0 0 0 4px rgba(255,153,0,0.25), 0 0 18px rgba(255,153,0,0.55)',
      transition: 'opacity 250ms', opacity: '0',
    });
    layer.appendChild(box);
    let arrow = null;
    if (o.arrow) {
      arrow = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      arrow.setAttribute('width', '90');
      arrow.setAttribute('height', '90');
      arrow.setAttribute('viewBox', '0 0 90 90');
      arrow.style.position = 'fixed';
      arrow.style.opacity = '0';
      arrow.style.transition = 'opacity 250ms';
      arrow.innerHTML = '<defs><marker id="__demo_ah" markerWidth="8" markerHeight="8" refX="4" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#ff9900"/></marker></defs>'
        + '<line x1="8" y1="8" x2="72" y2="72" stroke="#ff9900" stroke-width="7" stroke-linecap="round" marker-end="url(#__demo_ah)"/>';
      layer.appendChild(arrow);
    }
    const place = () => {
      const r = rectOf(els, pad);
      Object.assign(box.style, { left: r.l + 'px', top: r.t + 'px', width: r.w + 'px', height: r.h + 'px' });
      if (arrow) {
        if (o.arrow === 'top') {
          arrow.style.left = (r.l + r.w / 2 - 80) + 'px';
          arrow.style.top = (r.t - 92) + 'px';
          arrow.style.transform = 'rotate(90deg)';
        } else {
          arrow.style.left = (r.l - 96) + 'px';
          arrow.style.top = (r.t + r.h / 2 - 84) + 'px';
        }
      }
    };
    place();
    // Follow the element while the page scrolls or re-renders.
    const entry = { box, arrow, running: true };
    const loop = () => { if (!entry.running) return; place(); requestAnimationFrame(loop); };
    requestAnimationFrame(loop);
    requestAnimationFrame(() => { box.style.opacity = '1'; if (arrow) arrow.style.opacity = '1'; });
    active.push(entry);
    return rectOf(els, pad);
  };

  window.__hlClear = () => {
    while (active.length) {
      const e = active.pop();
      e.running = false;
      e.box.remove();
      if (e.arrow) e.arrow.remove();
    }
    return 'cleared';
  };

  window.__hl = async (o) => {
    if (!o.keep) window.__hlClear();
    const targets = [o, ...(o.also || [])].map(find);
    if (targets.some((t) => !t)) return { ok: false, missing: targets.map((t) => !!t) };
    if (o.withListbox) {
      const lb = [...document.querySelectorAll('[role="listbox"]')].find((e) => e.getBoundingClientRect().height > 0);
      if (lb) targets.push(lb);
    }
    const vh = window.innerHeight;
    const vw = window.innerWidth;
    const r0 = rectOf(targets, 0);
    const fits = r0.t >= 110 && r0.t + r0.h <= vh - 30 && r0.l >= 0 && r0.l + r0.w <= vw;
    if (!fits && !o.noScroll) {
      const desired = o.block === 'start' ? r0.t - 150 : r0.t + r0.h / 2 - vh / 2;
      window.scrollBy({ top: desired, behavior: 'smooth' });
      await new Promise((res) => setTimeout(res, 900));
    }
    const r = draw(targets, o);
    const inView = r.t >= 60 && r.t + r.h <= vh && r.l >= 0 && r.l + r.w <= vw;
    return { ok: true, inView, rect: r };
  };
  return 'installed';
}
