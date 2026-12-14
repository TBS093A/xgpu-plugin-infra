// Runs in the plugin frame. Only static markup is inserted as HTML.
(() => {
    const css = document.createElement('style');
    css.textContent = `
        :root {color-scheme:dark; font:14px/1.45 system-ui,sans-serif; color:#edf2f2; background:#252d31}
        * {box-sizing:border-box} body {margin:0} section {padding:16px; background:#2b3337; border:1px solid #465157; border-radius:10px}
        h2 {font-size:17px;margin:0} header,footer,.row {display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
        form {display:grid;grid-template-columns:repeat(auto-fit,minmax(143px,1fr));gap:12px;margin:18px 0;align-items:end}
        button,input,select {font:inherit;background:#20282c;color:inherit;padding:8px 10px;border:1px solid #536167;border-radius:6px;min-height:37px}
        input,select {display:block;width:100%;margin-top:5px;color:#fff}
        button {cursor:pointer;font-weight:600} button:disabled {opacity:.5;cursor:default}
        button.primary {background:#d4b8ff;color:#25173e;border-color:transparent}
        button:hover:enabled,button[aria-pressed=true] {border-color:#d4b8ff;color:#e3cfff;background:#423653}
        label,small,footer,th,#status {font-size:12px;color:#c0cdd1}
        #status {min-height:22px} .scroll {overflow:auto;max-height:430px;margin:8px 0 14px}
        table {border-collapse:collapse;white-space:nowrap;width:100%;font-size:13px;font-variant-numeric:tabular-nums}
        td,th {padding:9px;text-align:right;border-bottom:1px solid #414c51} th {position:sticky;top:0;background:#20282c}
        td:first-child,th:first-child,td:nth-child(2),th:nth-child(2) {text-align:left}
        td button {padding:3px 8px;min-height:28px} tr:hover {background:#334046}
        .price {color:#bceacb;font-weight:600} .stale {color:#ffd39e}
        #pinned {display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:10px;margin-bottom:12px}
        article {padding:12px;background:#232a30;border-left:3px solid #bd94ef;border-radius:4px;overflow-wrap:anywhere}
        article strong {display:block;font-size:16px;margin:6px 0} article button {padding:0 6px;min-height:24px}
        @media(max-width:550px){section{padding:10px}form{grid-template-columns:1fr 1fr}}
    `;
    document.head.append(css);
    document.body.innerHTML = `
        <section>
          <header><h2>Compare compute offers</h2><button id="refresh">Refresh</button></header>
          <form id="filters">
            <label>Provider<select name="provider"><option value="">All clouds</option><option value="aws">AWS</option><option value="azure">Azure</option><option value="ovh">OVH</option></select></label>
            <label>Region or market<input name="market" placeholder="eu-central-1"></label>
            <label>SKU contains<input name="search" placeholder="g5"></label>
            <label>Min. vCPUs<input type="number" name="min_cpu" min="0"></label>
            <label>Min. RAM (GiB)<input type="number" name="min_ram_gib" min="0"></label>
            <label>Min. GPUs<input type="number" name="min_gpu" min="0"></label>
            <label>Currency<select name="currency"><option value="">All currencies</option><option>USD</option><option>PLN</option><option>EUR</option></select></label>
            <label>Max. hourly rate<input name="max_hourly" type="number" min="0.000001" step="any"></label>
            <label>Order by<select name="order"><option value="hourly">Hourly cost</option><option value="monthly">Monthly cost</option><option value="gpu">GPUs</option><option value="cpu">vCPUs</option><option value="ram">Memory</option></select></label>
            <button type="button" class="primary">Apply filters</button><button type="reset">Reset</button>
          </form>
          <div class="row"><small>Pin up to four offers. Pinned prices reflect the time shown.</small><small id="status" role="status"></small></div>
          <div id="pinned"></div>
          <div class="scroll"><table><thead><tr><th>SKU</th><th>Cloud / market</th><th>vCPU</th><th>GiB</th><th>GPU</th><th>Hourly</th><th>730 hours</th><th>Checked</th><th>Compare</th></tr></thead><tbody></tbody></table></div>
          <footer><span id="results"></span><div class="row"><button id="prev">Previous</button><button id="next">Next</button></div></footer>
        </section>`;
    const el = (selector) => document.querySelector(selector);
    const form = el('form');
    const pins = new Map();
    const money = (amount, currency) => Number(amount).toLocaleString('en', { maximumFractionDigits: 8 }) + ' ' + currency;
    const when = (row) => (row.freshness === 'Stale' ? 'Stale · ' : '') + new Date(row.rate_as_of).toLocaleString();
    const add = (parent, tag, value) => {
        const node = document.createElement(tag);
        node.textContent = value ?? '—';
        parent.append(node);
        return node;
    };
    let filters = {}, offset = 0, page, loading = false;
    function draw() {
        el('#pinned').replaceChildren();
        el('tbody').replaceChildren();
        pins.forEach((v, key) => {
            const card = add(el('#pinned'), 'article', '');
            const top = add(card, 'div', '');
            top.className = 'row';
            add(top, 'small', v.provider.toUpperCase() + ' · ' + v.rate_market);
            add(top, 'button', 'Remove').onclick = () => { pins.delete(key); draw(); };
            add(card, 'strong', v.sku);
            add(card, 'div', money(v.monthly_net, v.currency) + ' / month').className = 'price';
            add(card, 'small', when(v));
        });
        page.items.forEach((v) => {
            const tr = add(el('tbody'), 'tr', '');
            [v.sku, v.provider.toUpperCase() + ' · ' + v.rate_market, v.vcpus, v.ram_mib == null ? null : v.ram_mib / 1024,
                v.gpu_count, money(v.hourly_net, v.currency)].forEach((value) => add(tr, 'td', value));
            add(tr, 'td', money(v.monthly_net, v.currency)).className = 'price';
            add(tr, 'td', when(v)).className = v.freshness === 'Stale' ? 'stale' : '';
            const selected = pins.has(v.key);
            const pin = add(add(tr, 'td', ''), 'button', selected ? 'Unpin' : 'Pin');
            pin.disabled = !selected && pins.size >= 4;
            pin.setAttribute('aria-pressed', String(selected));
            pin.onclick = () => { if (selected) pins.delete(v.key); else pins.set(v.key, v); draw(); };
        });
        el('#results').textContent = page.items.length ? (offset + 1) + '–' + (offset + page.items.length) + ' of ' + page.total : 'No matching offers';
        el('#prev').disabled = offset === 0;
        el('#next').disabled = page.next_offset == null;
    }
    async function read(start, query = filters) {
        if (loading) return;
        loading = true;
        el('#status').textContent = 'Loading…';
        form.querySelectorAll('button').forEach(b => b.disabled = true);
        try {
            page = await window.xgpu.read('infra.public_offers', { ...query, offset: start });
            offset = start;
            filters = query;
            draw();
            el('.scroll').scrollTop = 0;
            el('#status').textContent = '';
        } catch {
            el('#status').textContent = 'Could not load prices. Try again.';
        } finally {
            loading = false;
            form.querySelectorAll('button').forEach(b => b.disabled = false);
        }
    }
    form.onkeydown = (e) => {
        if (e.key === 'Enter' && e.target.tagName === 'INPUT') {
            e.preventDefault();
            el('.primary').click();
        }
    };
    el('.primary').onclick = () => {
        if (!form.reportValidity()) return;
        const query = {};
        for (const [k,v] of new FormData(form)) if (v.trim()) query[k] = k.startsWith('min_') ? Number(v) : v.trim();
        if (query.max_hourly && !query.currency) {
            el('#status').textContent = 'Choose a currency for the hourly budget.';
            return;
        }
        read(0, query);
    };
    form.onreset = () => read(0, {});
    el('#prev').onclick = () => read(Math.max(0, offset - 100));
    el('#next').onclick = () => { if (page?.next_offset != null) read(page.next_offset); };
    el('#refresh').onclick = () => read(offset);
    setInterval(() => { if (document.visibilityState === 'visible') read(offset); }, 300000);
    read(0);
})();
