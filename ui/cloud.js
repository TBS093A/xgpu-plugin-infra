// The host supplies project context and confirms changes outside this frame.
(() => {
    const css = document.createElement('style');
    css.textContent = `
      :root {color-scheme:dark; font:14px/1.45 system-ui,sans-serif; color:#edf2f2; background:#252d31}
      * {box-sizing:border-box} body {margin:0} header,footer {display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
      section {background:#2b3337;border:1px solid #465157;border-radius:10px;padding:15px}
      h2,h3,p {margin:0} h2 {font-size:17px} h3 {font-size:16px;overflow-wrap:anywhere}
      small,#message {color:#c0cdd1;font-size:12px} #message {margin:8px 0;min-height:18px}
      main {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(265px,100%),1fr));gap:12px;max-height:226px;overflow:auto}
      article {padding:14px;border:1px solid #536167;background:#222a2e;border-radius:8px;display:grid;gap:10px}
      button {font:inherit;font-weight:600;cursor:pointer;color:inherit;border:1px solid #536167;background:#273036;padding:7px 10px;border-radius:6px}
      button.primary {background:#d4b8ff;color:#25173e;border-color:transparent}
      button:hover:enabled {border-color:#d4b8ff;color:#e3cfff;background:#423653}
      button:disabled {opacity:.55;cursor:default}
      .badge {font-size:12px;border-radius:6px;padding:3px 7px;background:#423653;color:#e3cfff}
      .current {color:#a7e4c4;background:#21463b} .stale {color:#ffdc94;background:#553d1a}
    `;
    document.head.append(css);
    document.body.innerHTML = `<section>
        <header><h2>Project cloud connections</h2><button id="reload">Reload status</button></header>
        <p id="message" role="status" aria-live="polite"></p><main></main></section>`;
    const main = document.querySelector('main');
    const message = document.querySelector('#message');
    const add = (parent, tag, text = '', style = '') => {
        const node = document.createElement(tag);
        node.textContent = text;
        node.className = style;
        parent.append(node);
        return node;
    };
    let busy = false;
    function draw(items) {
        main.replaceChildren();
        if (!items.length) add(main, 'p', 'No connections yet. Add a profile in Cloud settings.');
        for (const row of items) {
            const card = add(main, 'article');
            const head = add(card, 'header');
            add(head, 'small', row.provider.toUpperCase() + ' · ' + row.location);
            add(head, 'span', row.status, 'badge ' + row.status.toLowerCase());
            add(card, 'h3', row.profile);
            add(card, 'small', row.refreshed_at ?
                row.type_count + ' types · ' + new Date(row.refreshed_at).toLocaleString() : 'No cached offers');
            const actions = add(card, 'footer');
            const refresh = add(actions, 'button', row.refreshed_at ? 'Refresh catalog' : 'Connect catalog', 'primary');
            refresh.onclick = () => run('infra.refresh_catalog', row.profile);
            if (row.refreshed_at) {
                const clear = add(actions, 'button', 'Clear catalog');
                clear.onclick = () => run('infra.disconnect_profile', row.profile);
            }
        }
    }
    async function run(operation, profile) {
        if (busy) return;
        busy = true;
        const buttons = document.querySelectorAll('button');
        buttons.forEach(b => b.disabled = true);
        let saved = false;
        try {
            if (operation) {
                message.textContent = 'Review the request in Tower.';
                await window.xgpu.requestWrite(operation, { profile });
                saved = true;
            }
            message.textContent = 'Loading connections…';
            draw((await window.xgpu.read('infra.list_profiles')).items);
            message.textContent = saved ? 'Catalog updated for ' + profile + '.' :
                'Clearing a catalog stops automatic refresh. Credentials and saved environments are retained.';
        } catch {
            message.textContent = saved ? 'Change saved. Reload to check the latest status.' :
                'Request cancelled or unavailable. Reload status before retrying.';
        } finally {
            busy = false;
            buttons.forEach(b => b.disabled = false);
        }
    }
    document.querySelector('#reload').onclick = () => run();
    setInterval(() => { if (document.visibilityState === 'visible') run(); }, 300000);
    run();
})();
