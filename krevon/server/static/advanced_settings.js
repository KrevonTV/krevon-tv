/* The Advanced tab of Features (2026-12-09): house settings that used to
   need editing main_config.json (krevon/house_settings.py, GET/PUT
   /system/settings) and the nightly housekeeping jobs (/system/housekeeping).
   krevonAdvanced.render(container) draws it into the container. */
(function () {
  const CSS = `
    .ad-card { background: var(--p-surface); border: 1px solid var(--p-border);
      border-radius: 6px; padding: 0.9em 1.3em; margin-bottom: 0.7em; max-width: 820px; }
    .ad-row { display: flex; align-items: center; gap: 1em; }
    .ad-text { flex: 1 1 auto; }
    .ad-name { font-weight: 600; color: var(--p-text); display: flex; align-items: center; }
    .ad-line { font-size: 0.88em; color: var(--p-text-muted); margin-top: 0.15em; }
    .ad-when { font-size: 0.8em; color: var(--p-text-faint, var(--p-text-muted)); margin-top: 0.2em; }
    .ad-num { width: 6em; }
    .ad-fb { font-size: 0.85em; min-height: 1.1em; margin-top: 0.3em; color: var(--p-text-muted); }
    .ad-fb:empty { display: none; }
    .ad-fb.ok { color: #6fdb6f; } .ad-fb.err { color: #f25361; }
    h2.ad-group { margin: 1.6em 0 0.6em; font-size: 1.15em; }
    .ft-toggle { flex: 0 0 auto; position: relative; display: inline-block; width: 48px; height: 26px; }
    .ft-toggle input { display: none; }
    .ft-toggle .slider { position: absolute; cursor: pointer; inset: 0; background: var(--p-border);
      border-radius: 26px; transition: background 0.15s; }
    .ft-toggle .slider::before { content: ""; position: absolute; height: 20px; width: 20px; left: 3px;
      bottom: 3px; background: #fff; border-radius: 50%; transition: transform 0.15s; }
    .ft-toggle input:checked + .slider { background: var(--p-accent, #4a90e2); }
    .ft-toggle input:checked + .slider::before { transform: translateX(22px); }
  `;
  async function render(box) {
    if (!document.getElementById('ad-style')) {
      const st = document.createElement('style'); st.id = 'ad-style'; st.textContent = CSS;
      document.head.appendChild(st);
    }
    box.innerHTML = `
      <p class="desc" style="max-width:820px;">Settings most houses never change.</p>
      <div id="ad-groups">Loading&hellip;</div>
      <h2 class="ad-group">Nightly housekeeping</h2>
      <div id="ad-hk">Loading&hellip;</div>`;

  const esc = v => String(v == null ? '' : v).replace(/[&<>"']/g,
    c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const help = (id, label) => (window.krevonHelp ? window.krevonHelp.button(id, label) : '');
  const id = k => 'ad-' + k.replace(/[^A-Za-z0-9_-]/g, '-');
  const WHEN = {'next start': 'From the server\'s next start.', 'next scan': 'From the next library scan.'};

  let data;
  try {
    data = await window.krevonApi.get('system/settings');
  } catch (e) {
    box.querySelector('#ad-groups').textContent = `Couldn't load the settings: ${e.message || e}`;
    return;
  }
  // Each setting's longer words go in the "?" panel.
  const topics = {};
  for (const st of data.settings) {
    if (st.help) topics['adv-' + st.key] = {title: st.label, body: [esc(st.help)]};
  }
  if (window.krevonHelp) window.krevonHelp.register(topics);

  const card = st => {
    const k = id(st.key);
    const when = WHEN[st.applies] ? `<div class="ad-when">${WHEN[st.applies]}</div>` : '';
    let control;
    if (st.kind === 'bool') {
      control = `<label class="ft-toggle"><input type="checkbox" id="${k}" data-key="${esc(st.key)}" data-kind="bool"
                  ${st.value ? 'checked' : ''}><span class="slider"></span></label>`;
    } else {
      // A number, with a pill for its "off" value (no separate off box).
      const isOff = st.value === st.off;
      control = `<input type="number" class="p-input ad-num" id="${k}-n" min="${st.min}" max="${st.max}"
                   value="${isOff ? st.default : st.value}" ${isOff ? 'disabled' : ''} data-key="${esc(st.key)}" data-kind="int">
                 <label class="ft-toggle" title="Off: ${esc(st.off_label)}"><input type="checkbox" id="${k}" data-key="${esc(st.key)}"
                   data-kind="int-on" ${isOff ? '' : 'checked'}><span class="slider"></span></label>`;
    }
    return `
      <div class="ad-card" id="${k}-card">
        <div class="ad-row">
          <div class="ad-text">
            <div class="ad-name">${esc(st.label)}${st.help ? help('adv-' + st.key, st.label) : ''}</div>
            <div class="ad-line">${esc(st.line)}${st.kind === 'int' ? ` <span class="ad-when">Off: ${esc(st.off_label)}.</span>` : ''}</div>
            ${when}
          </div>
          ${control}
        </div>
        <div class="ad-fb" id="${k}-fb"></div>
      </div>`;
  };
  box.querySelector('#ad-groups').innerHTML = data.groups.map(g => {
    const rows = data.settings.filter(st => st.group === g.key);
    return rows.length ? `<h2 class="ad-group">${esc(g.title)}</h2>${rows.map(card).join('')}` : '';
  }).join('');

  // Nightly housekeeping: the jobs the server runs by itself.
  async function loadHousekeeping() {
    const list = box.querySelector('#ad-hk');
    let hk;
    try { hk = await window.krevonApi.get('system/housekeeping'); }
    catch (e) { list.textContent = `Couldn't load the jobs: ${e.message || e}`; return; }
    list.innerHTML = hk.tasks.map(t => `
      <div class="ad-card">
        <div class="ad-row">
          <div class="ad-text">
            <div class="ad-name">${esc(t.label)}</div>
            <div class="ad-line">${esc(t.line)}${t.at ? ` <span class="ad-when">Nightly at ${esc(t.at)}.</span>` : ''}</div>
          </div>
          <label class="ft-toggle"><input type="checkbox" data-hk="${esc(t.name)}" ${t.enabled ? 'checked' : ''}><span class="slider"></span></label>
        </div>
        <div class="ad-fb" id="hk-${esc(t.name)}-fb"></div>
      </div>`).join('');
  }
  loadHousekeeping();
  box.querySelector('#ad-hk').addEventListener('change', async ev => {
    const el = ev.target, name = el.getAttribute('data-hk');
    if (!name) return;
    const fb = document.getElementById(`hk-${name}-fb`);
    fb.className = 'ad-fb'; fb.textContent = 'Saving…';
    try {
      await window.krevonApi.put('system/housekeeping', {name, enabled: el.checked});
      fb.className = 'ad-fb ok'; fb.textContent = 'Saved.';
      clearTimeout(fb._clear); fb._clear = setTimeout(() => { fb.textContent = ''; }, 2500);
    } catch (e) {
      fb.className = 'ad-fb err'; fb.textContent = `Not saved: ${e.detail || e.message || e}`;
      el.checked = !el.checked;
    }
  });

  const byKey = Object.fromEntries(data.settings.map(st => [st.key, st]));
  async function save(key, value, fbEl, undo) {
    fbEl.className = 'ad-fb';
    fbEl.textContent = 'Saving…';
    try {
      await window.krevonApi.put('system/settings', {[key]: value});
      fbEl.className = 'ad-fb ok';
      fbEl.textContent = 'Saved.';
      clearTimeout(fbEl._clear);
      fbEl._clear = setTimeout(() => { fbEl.textContent = ''; }, 2500);
    } catch (e) {
      fbEl.className = 'ad-fb err';
      fbEl.textContent = `Not saved: ${e.detail || e.message || e}`;
      if (undo) undo();
    }
  }
  box.querySelector('#ad-groups').addEventListener('change', ev => {
    const el = ev.target;
    const key = el.getAttribute('data-key');
    if (!key) return;
    const st = byKey[key];
    const k = id(key);
    const fb = document.getElementById(`${k}-fb`);
    const kind = el.getAttribute('data-kind');
    if (kind === 'bool') {
      save(key, el.checked, fb, () => { el.checked = !el.checked; });
    } else if (kind === 'int-on') {
      const num = document.getElementById(`${k}-n`);
      num.disabled = !el.checked;
      const v = el.checked ? Math.round(Number(num.value)) : st.off;
      save(key, v, fb, () => { el.checked = !el.checked; num.disabled = !el.checked; });
    } else if (kind === 'int') {
      const v = Math.round(Number(el.value));
      if (!Number.isFinite(v) || v < st.min || v > st.max) {
        fb.className = 'ad-fb err';
        fb.textContent = `${st.min} to ${st.max}.`;
        return;
      }
      save(key, v, fb);
    }
  });

  }
  window.krevonAdvanced = {render};
})();
