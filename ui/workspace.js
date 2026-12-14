// The only I/O channel is the host's scoped MessagePort.
(() => {
  const ctx = xgpu.context,
    el = (id) => document.getElementById(id);
  const e = (v) =>
    String(v ?? '').replace(
      /[&<>"']/g,
      (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
    );
  const style = document.createElement('style');
  style.textContent = `
:root{color-scheme:dark;font:14px/1.48 Inter,system-ui,sans-serif;color:#edf2f2;background:#252d31;--line:#455257;--a:#d5bbff}
*{box-sizing:border-box}body{margin:0;padding:2px 3px 20px} header,.row,footer,nav{display:flex;align-items:center;gap:10px;flex-wrap:wrap}header,footer{justify-content:space-between}
h2,h3,p{margin:0}h2{font-size:20px;letter-spacing:-.4px}h3{font-size:15px}small,.muted,label{color:#b4c3c9;font-size:12px}
section,article,.card{border:1px solid var(--line);border-radius:11px;padding:17px;background:#2c3539;min-width:0}
section,nav,footer,.grid,details{margin-top:13px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(224px,100%),1fr));gap:12px}
button,input,select{font:inherit;color:inherit;border:1px solid #576569;border-radius:7px;background:#212a2e;padding:9px 13px;max-width:100%}
button{cursor:pointer;font-weight:600}button:hover,button.active,.chosen{border-color:var(--a);background:#403651;color:#f0e2ff}
button:disabled{opacity:.5;cursor:default}button.primary{color:#231532;background:var(--a);border-color:transparent}button.danger,#error{color:#ffb4a8}
label{display:grid;gap:5px;font-weight:600;min-width:0}label input,label select{color:#eef2f4;font-size:14px;width:100%}
strong{font-size:21px;display:block}b{color:#e4d3ff}small{display:block}article,.card{display:grid;align-content:start;gap:9px;text-align:left;overflow-wrap:anywhere}
.tag{color:#b7e9da;background:#234842;padding:3px 8px;border-radius:5px;font:600 11px/1.5 system-ui;letter-spacing:.04em}
.canvas{background:radial-gradient(#415055 1px,transparent 1px) #1d252a;background-size:17px 17px;padding:24px;min-height:230px;text-align:center;border-radius:9px;margin-top:12px}
.node{background:#293439;border:1px solid #607580;display:inline-flex;gap:10px;text-align:left;align-items:center;padding:11px 15px;border-radius:9px;overflow-wrap:anywhere}
.icon{display:inline-grid;place-items:center;width:34px;height:34px;border-radius:8px;background:#43365a;color:#ddc6ff;font-size:21px;flex:none}
.edge{width:2px;height:19px;background:#8599a3;margin:auto}.zone{border:1px dashed #7a8e97;padding:12px;border-radius:9px;background:#23303699}.zone+.zone{margin-top:10px}

.fleet{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(224px,100%),1fr));gap:10px;margin-top:12px}
.fleet button{width:100%;display:grid;text-align:left;gap:6px;min-width:0;background:#233036;border-color:#485b62;overflow-wrap:anywhere;padding:12px}
.fleet button:hover,.fleet button.active{border-color:var(--a);box-shadow:inset 3px 0 var(--a);background:#342f43}
.fleet strong{font-size:13px;font-weight:600}.fleet .row{justify-content:space-between}
.fleet .led{color:#83dec8}.fleet .off{color:#ffb4a8}
.pool{flex:1;min-width:0;padding:0 10px 12px;border-radius:10px;background:#1a22295e}
.panel{padding:16px;text-align:left;margin-top:14px;border:1px solid #665b7e;background:#262b37;border-radius:10px}
.panel p{margin:8px 0;color:#c9d4db}.panel .row{margin-top:10px}
.branch{display:flex;justify-content:center;flex-wrap:wrap;gap:15px}.branch>div{min-width:min(200px,100%)}.branch .node{border-color:#5bb7a5}
pre,.scroll{overflow:auto;max-height:345px;margin:10px 0}pre{padding:14px;color:#c5eddf;background:#151d21;font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere;border-radius:7px}
table{width:100%;border-collapse:collapse;white-space:nowrap}td,th{padding:10px;text-align:left;border-bottom:1px solid var(--line)}th{position:sticky;top:0;background:#283135;color:#afc2c9;font-size:12px}
tr[data-idx]{cursor:pointer}tr[data-idx]:hover{background:#3a424c}summary{cursor:pointer;color:var(--a)}#error:not(:empty){padding:12px;background:#493539;border-radius:8px;margin:8px 0}#note{color:#bfe4d9}nav span{padding:7px 10px;color:#aec0c7}nav .current{color:var(--a);border-bottom:2px solid var(--a)}button:focus-visible,input:focus,select:focus{outline:2px solid var(--a)}@media(max-width:600px){section,.canvas{padding:10px}button{padding:8px}h2{font-size:17px}}
`;
  document.head.append(style);
  document.body.innerHTML =
    '<header><div><small id="scope"></small><h2 id="title"></h2></div><div class="row" id="tools"></div></header><div id="error" role="alert"></div><small id="note" role="status"></small><main id="main"></main>';
  if (!ctx) {
    el('error').textContent = 'Update the dashboard to use project workspaces.';
    return;
  }
  el('scope').textContent = ctx.aggregate
    ? 'Selected scope · read only'
    : [ctx.organization, ctx.group, ctx.project].filter(Boolean).join(' / ');
  const btn = (a, t, c = '', v = '') => `<button data-a="${e(a)}" data-v="${e(v)}" class="${c}">${e(t)}</button>`;
  const tag = (x) => `<span class="tag">${e(x)}</span>`;
  const options = (rows, value) =>
    rows
      .map(([v, t]) => `<option value="${e(v)}" ${String(v) === String(value) ? 'selected' : ''}>${e(t)}</option>`)
      .join('');
  const pick = (id, label, rows, value) =>
    `<label>${e(label)}<select id="${id}">${options(rows, value)}</select></label>`;
  const input = (id, label, value, attrs = '') =>
    `<label>${e(label)}<input id="${id}" value="${e(value)}" ${attrs}></label>`;
  const table = (cols, rows) =>
    `<div class="scroll"><table><thead><tr>${cols.map((x) => '<th>' + e(x) + '</th>').join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
  const money = (n, c) =>
    n == null
      ? 'Unpriced'
      : Number(n).toLocaleString('en', { minimumFractionDigits: 2, maximumFractionDigits: 4 }) + ' ' + (c || '');
  const read = (name, data = {}) => xgpu.read('infra.' + name, data);
  const write = (name, data) => xgpu.requestWrite('infra.' + name, data);
  let images = [],
    inventory = [];
  let busy = false,
    timer,
    mode = ctx.view,
    projects = [],
    envs = [],
    selected = 0,
    draft = {},
    profiles = [],
    templates = [],
    sources = [],
    types = [],
    step = 0,
    source = null,
    run,
    log = [],
    cursor = 0,
    view = 'diagram',
    filter = '',
    chargeRows = [],
    billingMode = 'actual',
    version = '';
  function header(title, tools = '') {
    el('title').textContent = title;
    el('tools').innerHTML = tools;
  }
  function show(html) {
    el('main').innerHTML = html;
  }
  function status(text) {
    el('note').textContent = text;
  }
  async function task(fn) {
    if (busy) return;
    busy = true;
    el('error').textContent = '';
    status('Loading…');
    try {
      await fn();
      if (el('note').textContent === 'Loading…') status('');
    } catch (err) {
      status('');
      el('error').textContent =
        err.message === 'Operation unavailable'
          ? 'Request declined or unavailable. Check project access, connection and revision, then refresh.'
          : err.message;
    } finally {
      busy = false;
    }
  }
  const pools = (d) =>
    d.pools || [
      ...(d.kind === 'kubespray'
        ? [{ role: 'control_plane', count: d.control_plane_count, type: { sku: d.control_plane_sku } }]
        : []),
      { role: d.kind === 'kubespray' ? 'worker' : 'vps', count: d.count, type: { sku: d.sku } },
    ];

  function hostTile(h) {
    const gpu = h.gpu || [];
    return (
      '<button data-a="host" data-v="' +
      inventory.indexOf(h) +
      '"><span class="row"><strong>' +
      e(h.name) +
      '</strong><span class="' +
      (h.online ? 'led' : 'off') +
      '">●</span></span><small>' +
      e(h.address || 'No address') +
      ' · ' +
      e(h.labels['xgpu-sku'] || h.site) +
      '</small><span class="row">' +
      tag(
        h.labels['xgpu-role'] === 'control_plane'
          ? 'Control plane'
          : h.consumer === 'core'
            ? 'Training'
            : h.consumer,
      ) +
      '<small>' +
      e(gpu.length ? gpu.length + ' × ' + (gpu[0].model || 'GPU') : 'CPU') +
      '</small></span></button>'
    );
  }
  function diagram(d, t, hosts = []) {
    const groups = t?.topology?.groups || [],
      links = t?.topology?.links || [];
    const node = (icon, title, sub) =>
      `<div class="node"><span class="icon">${icon}</span><div>${e(title)}<small>${e(sub)}</small></div></div>`;
    const edge = '<div class="edge"></div>';
    let html =
      '<div class="branch">' +
      pools(d)
        .map((p) => {
          const members = hosts.filter((h) => h.labels?.['xgpu-role'] === p.role);
          return (
            '<div class="pool">' +
            edge +
            node(
              '▤',
              p.count + ' × ' + (p.type.sku || 'Select instance'),
              groups.find((g) => g.role === p.role)?.label || p.role,
            ) +
            (members.length ? '<div class="fleet">' + members.map(hostTile).join('') + '</div>' : '') +
            '</div>'
          );
        })
        .join('') +
      '</div>' +
      links.map((l) => '<small>' + e(l.label) + '</small>').join('');
    for (const g of groups.filter((g) => g.kind !== 'pool').reverse())
      html =
        '<div class="zone">' +
        node(g.kind === 'firewall' ? '◇' : '⌘', g.label, g.detail || g.kind) +
        html +
        '</div>';
    return (
      '<div class="canvas">' +
      node('☁', d.provider || t?.provider || 'Git', d.location || d.profile || 'Select region') +
      edge +
      html +
      edge +
      node(
        '↳',
        d.consumer === 'core' ? 'Training' : d.consumer || 'Training',
        t?.stages?.join(' → ') || 'Git · requested capacity',
      ) +
      '</div>'
    );
  }
  async function load() {
    clearTimeout(timer);
    const op = ctx.view === 'billing' ? 'billing' : 'workspace';
    if (ctx.view === 'settings') return settings();
    projects = ctx.aggregate ? await xgpu.readScope() : [{ ...ctx, output: await read(op) }];
    if (ctx.view === 'billing') return billing();
    envs = projects.flatMap((p) => (p.output?.environments || []).map((d) => ({ d, p })));
    templates = projects[0]?.output?.templates || [];
    if (mode === 'create') return wizard();
    overview();
  }
  function overview() {
    mode = 'overview';
    clearTimeout(timer);
    header('Infrastructure', btn('refresh', 'Refresh') + (ctx.aggregate ? '' : btn('new', '+ Create', 'primary')));
    const hosts = projects.flatMap((p) => p.output?.machines || []);
    inventory = hosts;
    if (!envs[selected]) selected = 0;
    const current = envs[selected];
    const card = (n, t) => '<article><small>' + e(t) + '</small><strong>' + n + '</strong></article>';
    let html =
      '<div class="grid">' +
      card(envs.length, 'Environments') +
      card(
        envs.reduce((n, x) => n + x.d.nodes, 0),
        'Defined nodes',
      ) +
      card(hosts.length, 'Inventory hosts') +
      card(hosts.filter((x) => x.online).length, 'Online') +
      '</div>';
    if (projects.some((p) => p.failed)) html += '<p>Some projects could not be loaded. Totals are partial.</p>';
    if (current) {
      const { d, p } = current,
        runs = p.output.runs.filter((r) => r.environment === d.name),
        last = runs[0],
        machines = p.output.machines.filter((m) => m.labels?.['xgpu-environment'] === d.name);
      const t = last?.repo
        ? null
        : p.output.templates.find((t) =>
            last?.template ? t.id === last.template : t.kind === d.kind && t.provider === d.provider,
          );
      html +=
        '<section><header>' +
        pick(
          'env',
          'Environment',
          envs.map(({ d, p }, i) => [i, p.project + ' / ' + d.name]),
          selected,
        ) +
        tag(last?.status || 'Definition') +
        '<b>' +
        e(money(d.monthly_net, d.currency)) +
        ' / mo est.</b></header>' +
        diagram(d, t, machines) +
        '<div id="nodePanel"></div>';
      if (!ctx.aggregate)
        html +=
          '<footer><div class="row">' +
          btn('edit', 'Edit & plan', 'primary') +
          btn('drift', 'Check drift') +
          (t && d.kind === 'kubespray' && machines.length
            ? btn('scale', 'Scale workers') +
              btn('upgrade', 'Upgrade') +
              btn('health', 'Cluster health') +
              btn('backup', 'Back up etcd') +
              btn('configure', 'Reconcile cluster')
            : t
              ? btn('configure', 'Configure hosts')
              : '') +
          '</div>' +
          btn('destroy', 'Plan removal', 'danger') +
          '</footer>';
      html += '</section>';
      if (runs.length)
        html +=
          '<section><h3>Activity</h3>' +
          table(
            ['Started', 'Action', 'Status', 'Source', ''],
            runs.map(
              (r) =>
                '<tr><td>' +
                e(new Date(r.created).toLocaleString()) +
                '</td><td>' +
                e([r.intent, r.node_name || r.release].filter(Boolean).join(' · ')) +
                '</td><td>' +
                tag(r.status) +
                '</td><td>' +
                e(r.template || r.repo) +
                '</td><td>' +
                (ctx.aggregate ? '' : btn('log', 'Inspect', '', r.id)) +
                '</td></tr>',
            ),
          ) +
          '</section>';
    } else
      html +=
        '<section><h3>No environments yet</h3><p>Connect an account in Settings, then choose a template to preview the network and size your hosts.</p></section>';
    if (hosts.length)
      html +=
        '<details><summary>Inventory · ' +
        hosts.length +
        '</summary>' +
        table(
          ['Host', 'Site', 'Consumer', 'Mode', 'Status', 'Maintenance'],
          hosts.map(
            (h, i) =>
              '<tr>' +
              [h.name, h.site, h.consumer, h.management_mode, h.online ? 'Online' : 'Offline']
                .map((v) => '<td>' + e(v) + '</td>')
                .join('') +
              '<td>' +
              (ctx.aggregate
                ? ''
                : pick(
                    'mode' + i,
                    'Mode',
                    ['observe-only', 'execution', 'managed'].map((x) => [x, x]),
                    h.management_mode,
                  ) +
                  btn('mode', 'Change mode', '', i) +
                  (h.management_mode === 'observe-only' || h.labels?.['xgpu-environment']
                    ? ''
                    : btn('retire', 'Retire from inventory', 'danger', i))) +
              '</td></tr>',
          ),
        ) +
        '</details>';
    show(html);
  }

  const current = () => envs[selected] || envs[0];
  const skuLabel = (x) => x.sku + ' · ' + x.vcpus + ' vCPU · ' + x.ram_mib / 1024 + ' GiB';
  async function wizard(edit = false) {
    mode = 'create';
    step = 0;
    filter = '';
    view = 'diagram';
    profiles = (await read('list_profiles')).items.filter((x) => x.credential_revision > 0);
    sources = (await read('sources')).items;
    const chosen = edit ? current().d : null;
    draft = chosen
      ? { ...chosen, pools: undefined }
      : {
          name: '',
          count: 1,
          consumer: 'core',
          revision: 0,
          control_plane_count: 0,
          control_plane_sku: '',
          sku: '',
        };
    const last = edit ? current().p.output.runs.find((r) => r.environment === draft.name) : null;
    source = edit
      ? last?.repo
        ? sources.find(
            (s) =>
              s.repo === last.repo &&
              s.environment === draft.name &&
              s.stack === last.stack &&
              s.branch === last.branch &&
              s.directory === last.directory,
          )
        : templates.find((t) => t.kind === draft.kind && t.provider === draft.provider)
      : null;
    if (edit && !source) throw Error('The previous source is no longer available for this environment.');
    if (edit) {
      step = 1;
      await size();
    } else renderWizard();
  }
  function renderWizard() {
    header(draft.revision ? 'Edit ' + draft.name : 'New infrastructure', btn('back', 'Overview'));
    let html =
      '<nav>' +
      ['Structure', 'Instances', 'Review']
        .map((t, i) => '<span class="' + (step === i ? 'current' : '') + '">' + (i + 1) + ' · ' + t + '</span>')
        .join('') +
      '</nav>';
    if (step === 0) {
      const cards = templates.map((t, i) => btn('template', t.name, source === t ? 'active' : '', i)).join('');
      html +=
        '<section><h3>Template library</h3><div class="grid">' +
        cards +
        '</div><details><summary>Import from approved Git repositories</summary><div class="grid">' +
        (sources
          .map((s, i) =>
            btn(
              'repo',
              s.repo + ' · ' + s.branch + ' / ' + s.directory + ' · ' + s.environment,
              source === s ? 'active' : '',
              i,
            ),
          )
          .join('') || '<small>No trusted repositories configured for this project.</small>') +
        '</div></details></section>';
      if (source) {
        const accounts = profiles.filter((x) => !source.provider || x.provider === source.provider);
        html +=
          '<section><header><h3>' +
          e(source.name || source.repo) +
          '</h3><div class="row">' +
          btn('diagram', 'Diagram', view === 'diagram' ? 'active' : '') +
          btn('code', 'Code', view === 'code' ? 'active' : '') +
          '</div></header><small>' +
          e(source.description || 'Git preview shows requested capacity. Review the saved plan for changes.') +
          '</small>';
        html +=
          view === 'code'
            ? '<pre>' +
              e(
                source.files
                  ? Object.entries(source.files)
                      .map(([k, v]) => '# ' + k + '\n' + v)
                      .join('\n')
                  : JSON.stringify(
                      {
                        repo: source.repo,
                        branch: source.branch,
                        directory: source.directory,
                        environment: source.environment,
                      },
                      null,
                      2,
                    ),
              ) +
              '</pre>'
            : diagram(draft, source);
        html +=
          '<div class="grid">' +
          input('name', 'Environment name', draft.name, source.repo ? 'readonly' : 'placeholder="training-dev"') +
          pick(
            'profile',
            'Connection',
            accounts.map((x) => [x.profile, x.profile + ' · ' + x.location]),
            draft.profile,
          );
        const targets = [
          ['core', 'Training'],
          ...['harness', 'artex']
            .filter((k) => ctx.enabled.includes('xgpu-' + k))
            .map((k) => [k, k === 'artex' ? 'Artex' : 'Harness']),
        ];
        html +=
          pick('consumer', 'Destination', targets, draft.consumer) +
          (source.repo
            ? pick(
                'kind',
                'Structure',
                [
                  ['vps', 'VPS'],
                  ['kubespray', 'Kubernetes'],
                ],
                draft.kind,
              )
            : '') +
          '</div>';
        html += accounts.length
          ? '<footer><small>Use a unique name in this project.</small>' +
            btn('size', 'Select instances →', 'primary') +
            '</footer>'
          : '<p>First add a matching connection in Settings.</p>';
        html += '</section>';
      }
    } else if (step === 1) {
      const cluster = draft.kind === 'kubespray';
      html +=
        '<section><header><h3>' +
        e(draft.profile) +
        ' · ' +
        e(draft.location) +
        '</h3>' +
        btn('reloadTypes', 'Refresh catalog') +
        '</header><div class="grid">' +
        input('query', 'Search instance or GPU', filter, 'placeholder="GPU, architecture, name"') +
        pick(
          'order',
          'Sort by',
          [
            ['monthly_net', 'Monthly price'],
            ['vcpus', 'CPU'],
            ['ram_mib', 'RAM'],
            ['gpu_count', 'GPU'],
          ],
          'monthly_net',
        ) +
        input('count', cluster ? 'Workers' : 'Instances', draft.count, 'type="number" min="1" max="1000"') +
        '</div><div id="types"></div><div class="grid">' +
        (images.length
          ? pick(
              'image',
              'Linux image',
              images.map((x) => [x.id, x.label]),
              draft.image,
            )
          : input('image', 'Linux image', draft.image || '')) +
        (cluster
          ? pick(
              'control_plane_sku',
              'Control plane',
              types.filter((x) => x.enabled !== false).map((x) => [x.sku, skuLabel(x)]),
              draft.control_plane_sku,
            ) +
            pick(
              'control_plane_count',
              'Control plane count',
              [1, 3, 5].map((x) => [x, x]),
              draft.control_plane_count,
            )
          : '') +
        '</div><small>' +
        e(source.image_hint || 'Image reference expected by the Git module') +
        '</small><footer>' +
        (draft.revision ? '' : btn('structure', '← Structure')) +
        btn('review', 'Review →', 'primary') +
        '</footer></section>';
    } else {
      const costs = pools(draft).map((p) => [p.count, types.find((x) => x.sku === p.type.sku)]);
      const cur = costs[0][1].currency;
      const cost = costs.every(([, x]) => x.monthly_net != null && cur === x.currency)
        ? costs.reduce((n, [k, x]) => n + k * Number(x.monthly_net), 0)
        : null;
      html +=
        '<section><header><h3>' +
        e(draft.name) +
        '</h3>' +
        tag(draft.image) +
        '<b>' +
        e(money(cost, cur)) +
        ' / month · compute only</b></header>' +
        diagram(draft, source) +
        '<p>' +
        e(source.name || source.repo) +
        ' · ' +
        e(draft.profile) +
        ' · ' +
        e(draft.location) +
        '</p><small>' +
        e(version) +
        ' Save the definition and calculate changes. Provisioning requires separate approval.</small><footer>' +
        btn('instances', '← Instances') +
        btn('plan', 'Save & plan', 'primary') +
        '</footer></section>';
    }
    show(html);
    if (step === 1) listTypes();
  }
  function listTypes() {
    const key = el('order').value;
    const list = types
      .filter((x) =>
        [x.name, x.sku, x.gpu_model, x.architecture].join(' ').toLowerCase().includes(filter.toLowerCase()),
      )
      .sort((a, b) =>
        key === 'monthly_net'
          ? Number(a[key] ?? Infinity) - Number(b[key] ?? Infinity)
          : (b[key] || 0) - (a[key] || 0),
      );
    el('types').innerHTML =
      table(
        ['Instance', 'vCPU', 'RAM', 'Disk', 'GPU', 'Hourly', 'Monthly', 'Availability', ''],
        list.map(
          (x) =>
            '<tr class="' +
            (draft.sku === x.sku ? 'chosen' : '') +
            '">' +
            [
              x.sku,
              x.vcpus,
              x.ram_mib / 1024 + ' GiB',
              x.disk_gb ? x.disk_gb + ' GB' : '—',
              x.gpu_count ? x.gpu_count + ' × ' + x.gpu_model : '—',
              money(x.hourly_net, x.currency),
              money(x.monthly_net, x.currency),
              x.availability + ' · ' + x.freshness,
            ]
              .map((t) => '<td>' + e(t) + '</td>')
              .join('') +
            '<td>' +
            (x.enabled === false ? '' : btn('sku', draft.sku === x.sku ? 'Selected' : 'Select', '', x.sku)) +
            '</td></tr>',
        ),
      ) +
      '<small>' +
      list.length +
      ' types · Selected ' +
      e(draft.sku || 'none') +
      '</small>';
  }
  function collect() {
    for (const key of ['profile', 'consumer', 'kind', 'image', 'name', 'control_plane_sku'])
      if (el(key)) draft[key] = el(key).value.trim();
    for (const key of ['count', 'control_plane_count']) if (el(key)) draft[key] = Number(el(key).value);
  }
  async function size(refresh = false) {
    const profile = profiles.find((x) => x.profile === draft.profile);
    if (!profile) throw Error('Connect a cloud profile in Settings first.');
    draft.location = profile.location;
    draft.provider = profile.provider;
    if (refresh || !profile.type_count || profile.status === 'Stale') {
      await write('refresh_catalog', { profile: draft.profile });
      profile.status = 'Current';
    }
    images = source.repo ? [] : (await read('images', { profile: draft.profile })).items || [];
    if (draft.image && !images.some((x) => x.id === draft.image))
      images.unshift({ id: draft.image, label: draft.image });
    types = (await read('list_server_types', { profile: draft.profile })).items;
    if (!types.length) throw Error('The selected region has no catalog entries.');
    step = 1;
    renderWizard();
  }
  function src(s) {
    return s.repo
      ? { repo: s.repo, branch: s.branch, directory: s.directory, stack: s.stack }
      : { template: s.id || s.template, stack: s.stack || 'main' };
  }
  async function launch(intent, params = {}) {
    const plan = intent === 'plan',
      d = plan ? draft : current().d;
    const previous = plan
      ? source
      : current().p.output.runs.find((r) => r.environment === d.name) ||
        templates.find((t) => t.provider === d.provider && t.kind === d.kind);
    if (!previous) throw Error('No matching template or Git source.');
    const body = {
      environment: d.name,
      intent,
      request: Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) => x.toString(16).padStart(2, '0'))
        .join('')
        .replace(/^(........)(....)(....)(....)(.*)$/, '$1-$2-$3-$4-$5'),
      ...src(previous),
      ...params,
    };
    if (!previous.repo && previous.template) body.template = previous.template;
    if (plan)
      for (const k of [
        'profile',
        'sku',
        'consumer',
        'count',
        'kind',
        'image',
        'revision',
        'control_plane_sku',
        'control_plane_count',
      ])
        body[k] = d[k] ?? (k === 'control_plane_sku' ? '' : 0);
    await write('launch', body);
    await inspect(body.request);
  }
  async function inspect(id) {
    clearTimeout(timer);
    log = [];
    cursor = 0;
    const rows = (await read('tf_runs')).items;
    run = rows.find((x) => x.id === id);
    if (!run) throw Error('Run not found. Refresh the overview.');
    mode = 'log';
    await follow();
  }
  async function follow() {
    if (mode !== 'log') return;
    const data = await read('tf_run_log', { id: run.id, after: cursor });
    cursor = data.after;
    log.push(...data.items);
    log = log.slice(-1500);
    if (data.status !== run.status) run = (await read('tf_runs')).items.find((x) => x.id === run.id) || run;
    header(run.environment + ' · ' + run.intent, btn('back', 'Overview') + btn('poll', 'Refresh'));
    const active = ['QUEUED', 'PLANNING', 'APPROVED', 'APPLYING', 'CONFIGURING'].includes(data.status);
    const approve =
      (run.needs_route || run.needs_image) && run.status === 'REVIEW'
        ? '<small>Plan only. ' +
          (run.needs_route ? 'Set a reachable Tower URL in Settings. ' : '') +
          (run.needs_image ? 'Infra needs a trusted, digest-pinned GPU workload image. ' : '') +
          'Generate a new plan before provisioning.</small>'
        : run.status === 'REVIEW'
          ? btn(
              'approve',
              run.intent === 'destroy' ? 'Approve deletion' : 'Approve & apply',
              run.intent === 'destroy' ? 'danger' : 'primary',
            )
          : '';
    show(
      '<section><header>' +
        tag(run.status) +
        '<small>' +
        e(run.template || run.sha) +
        '</small></header><p>' +
        e(run.events) +
        '</p>' +
        (run.preview ? '<pre>' + e(run.preview) + '</pre>' : '') +
        '<footer><small>' +
        e(run.expires ? 'Plan expires ' + new Date(run.expires).toLocaleString() : '') +
        '</small>' +
        approve +
        '</footer></section><section><header><h3>Execution log</h3>' +
        tag(active ? 'LIVE' : 'History') +
        '</header><pre id="tail">' +
        e(
          log.map((x) => new Date(x.at).toLocaleTimeString() + '   ' + x.stage + '   ' + x.line).join('\n') ||
            'Waiting for runner…',
        ) +
        '</pre></section>',
    );
    el('tail').scrollTop = el('tail').scrollHeight;
    if (active || data.items.length === 500) timer = setTimeout(() => task(follow), 3500);
  }

  async function settings() {
    header('Cloud connections', btn('refresh', 'Refresh'));
    profiles = (await read('list_profiles')).items;
    const settings = await read('get_runner_settings'),
      tags = await read('releases');
    show(
      '<div class="grid">' +
        (profiles
          .map(
            (p) =>
              '<article><h3>' +
              e(p.profile) +
              '</h3><small>' +
              e(p.provider) +
              ' · ' +
              e(p.location) +
              ' · ' +
              e(p.type_count) +
              ' types</small>' +
              btn('connect', 'Refresh catalog', '', p.profile) +
              '</article>',
          )
          .join('') || '<article>Use the encrypted form below to connect your first cloud account.</article>') +
        '</div><section><h3>Training VPS & GPU workers · agent enrollment</h3><div class="grid">' +
        input(
          'towerUrl',
          'Tower HTTPS API base',
          settings.tower || '',
          'type="url" placeholder="https://tower.example.com/api"',
        ) +
        input(
          'otelUrl',
          'OTLP HTTP gateway · optional',
          settings.collector || '',
          'type="url" placeholder="https://otel.example.com"',
        ) +
        '</div><footer><small>' +
        (settings.tower
          ? 'Use a trusted address reachable from every training node.'
          : 'Local only · plans available, agent provisioning blocked.') +
        (settings.worker_image_ready ? ' · Worker image ready' : ' · GPU worker image not configured') +
        '</small>' +
        btn('endpoints', 'Save endpoints', 'primary') +
        '</footer></section><section><header>' +
        pick(
          'release',
          'Kubespray · project default',
          [...new Set([settings.kubespray_version, ...tags.releases])].map((v) => [
            v,
            v + (settings.kubespray_tested.includes(v) ? ' · tested' : ' · unverified'),
          ]),
          settings.kubespray_version,
        ) +
        btn('saveVersion', 'Save version', 'primary') +
        '</header><small>' +
        (tags.offline
          ? 'GitHub unavailable. Showing cached releases.'
          : 'Stable GitHub releases · cached for 15 minutes. A plan pins the selected version.') +
        '</small></section>',
    );
  }
  function billing() {
    header('Billing', btn('refresh', 'Refresh'));
    chargeRows = projects.flatMap((p) =>
      ['actual', 'estimates'].flatMap((k) =>
        (p.output?.[k] || []).map((r) => ({
          ...r,
          mode: k,
          organization: p.organization,
          group: p.group,
          project: p.project,
        })),
      ),
    );
    if (!chargeRows.some((x) => x.mode === 'actual')) billingMode = 'estimates';
    const opts = (k) => [
      ['', 'All'],
      ...[...new Set(chargeRows.map((x) => x[k]).filter(Boolean))]
        .sort()
        .reverse()
        .map((v) => [v, v]),
    ];
    show(
      '<section><div class="grid">' +
        pick(
          'basis',
          'Cost basis',
          [
            ['actual', 'Imported provider charges'],
            ['estimates', 'Estimated monthly compute'],
          ],
          billingMode,
        ) +
        pick('provider', 'Provider', opts('provider'), '') +
        pick('period', 'Invoice month', opts('period'), '') +
        pick(
          'by',
          'Group by',
          ['organization', 'group', 'project', 'provider', 'name'].map((k) => [
            k,
            k === 'name' ? 'Environment' : k,
          ]),
          'project',
        ) +
        '</div><div id="totals"></div></section>',
    );
    if (!ctx.aggregate) {
      const accounts = chargeRows.filter((x) => x.mode === 'estimates' && ['aws', 'azure'].includes(x.provider));
      el('main').insertAdjacentHTML(
        'beforeend',
        '<section><h3>Provider statements</h3><p>Import one monthly total per environment and currency. Matching entries are replaced.</p><small>CSV · environment,provider,month,amount,currency · up to 1,024 characters per batch</small><footer><input id="statement" type="file" accept=".csv">' +
          btn('upload', 'Import CSV') +
          '</footer>' +
          (accounts.length
            ? '<hr><div class="row">' +
              pick(
                'awsEnv',
                'Environment',
                accounts.map((x) => [x.name, x.provider + ' · ' + x.name]),
              ) +
              input('awsMonth', 'Month', new Date().toISOString().slice(0, 7), 'type="month"') +
              btn('aws', 'Refresh provider charges') +
              '</div><small>AWS UnblendedCost or Azure pre-tax cost. Configure xgpu-project and xgpu-environment allocation tags before syncing. Current month is provisional.</small>'
            : '') +
          '</section>',
      );
    }
    totals();
  }
  function totals() {
    billingMode = el('basis').value;
    el('period').disabled = billingMode !== 'actual';
    const rows = chargeRows.filter(
      (x) =>
        x.mode === billingMode &&
        (!el('provider').value || x.provider === el('provider').value) &&
        (billingMode !== 'actual' || !el('period').value || x.period === el('period').value),
    );
    const sums = new Map(),
      by = el('by').value;
    for (const x of rows) {
      const name =
        by === 'provider'
          ? x.provider
          : ['organization', 'group', 'project', 'name']
              .slice(0, ['organization', 'group', 'project', 'name'].indexOf(by) + 1)
              .map((k) => x[k])
              .join(' / ');
      const cur = x.monthly_net == null ? 'Unpriced' : x.currency,
        k = JSON.stringify([name, cur]);
      const r = sums.get(k) || { name, cur, total: 0, count: 0 };
      r.total += Number(x.monthly_net);
      r.count++;
      sums.set(k, r);
    }
    el('totals').innerHTML =
      '<p style="margin-top:15px">' +
      (billingMode === 'actual'
        ? 'Provider totals from imported monthly statements. Missing statements are not zero spend.'
        : 'Saved estimates exclude storage, network and taxes. Definitions can include undeployed infrastructure.') +
      '</p>' +
      (projects.some((p) => p.failed) ? '<p>Partial results · some projects were unavailable.</p>' : '') +
      (rows.length
        ? table(
            ['Scope', 'Entries', 'Total'],
            [...sums.values()]
              .sort((a, b) => a.cur.localeCompare(b.cur) || b.total - a.total)
              .map(
                (x) =>
                  '<tr><td>' +
                  e(x.name) +
                  '</td><td>' +
                  x.count +
                  '</td><td>' +
                  e(x.cur === 'Unpriced' ? x.cur : money(x.total, x.cur)) +
                  '</td></tr>',
              ),
          ) +
          table(
            ['Project', 'Environment', 'Cloud', 'Month', 'Amount'],
            rows.map(
              (x) =>
                '<tr>' +
                [x.project, x.name, x.provider, x.period || 'Estimate', money(x.monthly_net, x.currency)]
                  .map((v) => '<td>' + e(v) + '</td>')
                  .join('') +
                '</tr>',
            ),
          )
        : '<article>No data for this selection.</article>');
  }

  let chosenHost, release;
  const scopedHosts = () =>
    current().p.output.machines.filter((h) => h.labels?.['xgpu-environment'] === current().d.name);
  function panel(title, body) {
    const box = el('nodePanel');
    box.innerHTML =
      '<div class="panel"><header><h3>' +
      e(title) +
      '</h3>' +
      btn('closePanel', 'Close') +
      '</header>' +
      body +
      '</div>';
    box.scrollIntoView({ block: 'nearest' });
  }
  function nodeView(i) {
    const h = inventory[i];
    if (!scopedHosts().includes(h)) throw Error('Refresh the selected environment.');
    chosenHost = h;
    document
      .querySelectorAll('.fleet button')
      .forEach((b) => b.classList.toggle('active', b.dataset.v === String(i)));
    const { d, p } = current(),
      role = h.labels['xgpu-role'],
      last = p.output.runs.find((r) => r.environment === d.name);
    const cluster = !ctx.aggregate && d.kind === 'kubespray' && last?.template;
    panel(
      h.name,
      '<p>' +
        e(
          [h.site, h.address, h.management_mode, h.online ? 'Online in inventory' : 'Offline in inventory'].join(
            ' · ',
          ),
        ) +
        '</p>' +
        '<small>' +
        e(
          [
            h.cpu?.cores + ' vCPU',
            h.ram,
            h.core_server_id ? 'Tower server ' + h.core_server_id : '',
            h.gpu?.length ? h.gpu.length + ' GPU' : '',
          ]
            .filter(Boolean)
            .join(' · '),
        ) +
        '</small>' +
        (cluster
          ? '<div class="row">' +
            btn('nodeRun', 'Inspect node & pods', '', 'inspect_node') +
            (role === 'worker'
              ? btn('nodeRun', 'Cordon', '', 'cordon') +
                btn('nodeRun', 'Resume scheduling', '', 'uncordon') +
                btn('drain', 'Drain worker', 'danger') +
                (h.core_server_id && h.consumer === 'core' && h.management_mode === 'managed'
                  ? btn('stopAgent', 'Stop agent', 'danger')
                  : '')
              : '') +
            '</div><small>Cordon prevents new Kubernetes scheduling. Tower assignments and existing pods are unaffected.</small>'
          : ''),
    );
  }
  function scalePreview() {
    const n = Number(el('workerCount').value),
      workers = scopedHosts().filter((h) => h.labels['xgpu-role'] === 'worker');
    const removed = workers.filter((h) => Number(h.name.split('-').pop()) >= n);
    el('scaleNote').textContent = !el('workerCount').checkValidity()
      ? 'Choose a whole number within the limit.'
      : removed.length
        ? 'Drain before applying and stop any training agents. Workers to remove: ' +
          removed.map((h) => h.name).join(', ')
        : workers.length + ' in inventory → ' + n + ' requested. Review Terraform changes before applying.';
  }
  const actions = {
    host: nodeView,
    closePanel: () => {
      el('nodePanel').innerHTML = '';
      document.querySelectorAll('.fleet button').forEach((b) => b.classList.remove('active'));
    },
    nodeRun: (action) => {
      if (!scopedHosts().includes(chosenHost)) throw Error('Select the node again.');
      return launch(action, { node_uid: chosenHost.external_uid });
    },
    stopAgent: () =>
      panel(
        'Stop agent on ' + chosenHost.name,
        '<p>Cordon the worker and stop all training first. This deletes the agent DaemonSet and can interrupt jobs. Reconcile cluster restores it if the worker remains.</p>' +
          btn('nodeRun', 'Stop this agent', 'danger', 'stop_agent'),
      ),
    drain: () =>
      panel(
        'Drain ' + chosenHost.name,
        '<p>This cordons the worker and evicts eligible pods. DaemonSets stay running. Disruption budgets and local data can block this action.</p>' +
          btn('nodeRun', 'Cordon & drain', 'danger', 'drain'),
      ),
    scale: () => {
      const d = current().d,
        max = 200 - d.control_plane_count;
      panel(
        'Scale worker pool',
        input(
          'workerCount',
          'Workers · ' + d.sku,
          d.count,
          'type="number" required min="1" step="1" max="' + max + '"',
        ) +
          '<p id="scaleNote"></p>' +
          btn('resize', 'Generate Terraform plan', 'primary'),
      );
      scalePreview();
    },
    resize: async () => {
      if (!el('workerCount').reportValidity()) return;
      const { d, p } = current(),
        last = p.output.runs.find((r) => r.environment === d.name);
      if (!last?.template) throw Error('Choose a deployed template cluster.');
      draft = { ...d, count: Number(el('workerCount').value) };
      source = { id: last.template, stack: last.stack };
      await launch('plan');
    },
    upgrade: async () => {
      const target = current();
      const settings = await read('get_runner_settings');
      if (current() !== target) return;
      release = settings.kubespray_version;
      panel(
        'Rolling upgrade · ' + release,
        '<p>Uses the Kubernetes version bundled with this project’s Kubespray release. Change the release in Settings. The runner checks versions, backs up etcd and upgrades one node at a time.</p><p>Schedule downtime and stop training first. A single control plane can become unavailable.</p>' +
          btn('runUpgrade', 'Back up & upgrade', 'danger'),
      );
    },
    runUpgrade: () => launch('upgrade', { release }),

    upload: async () => {
      const file = el('statement').files[0];
      if (!file || file.size > 4096) throw Error('Choose a small statement CSV.');
      const statement = (await file.text()).trim();
      if (statement.length > 1024 || !statement.startsWith('environment,provider,month,amount,currency'))
        throw Error('Check the header and batch size.');
      await write('import_charges', { statement });
      billingMode = 'actual';
      await load();
    },
    aws: async () => {
      await write('provider_charges', { environment: el('awsEnv').value, month: el('awsMonth').value });
      billingMode = 'actual';
      await load();
    },
    mode: async (i) => {
      await write('change_management_mode', {
        external_uid: inventory[i].external_uid,
        management_mode: el('mode' + i).value,
      });
      await load();
    },
    retire: async (i) => {
      await write('destroy_machine', { external_uid: inventory[i].external_uid });
      await load();
    },
    refresh: load,
    back: async () => {
      mode = 'overview';
      await load();
    },
    new: () => wizard(),
    edit: () => wizard(true),
    template: async (v) => {
      source = templates[v];
      Object.assign(draft, {
        kind: source.kind,
        profile: '',
        sku: '',
        image: source.provider === 'hetzner' ? 'ubuntu-24.04' : '',
        provider: source.provider,
        control_plane_count: source.kind === 'vps' ? 0 : 1,
        control_plane_sku: '',
      });
      view = 'diagram';
      renderWizard();
    },
    repo: (v) => {
      source = sources[v];
      Object.assign(draft, {
        name: source.environment,
        kind: 'vps',
        profile: '',
        provider: '',
        sku: '',
        image: '',
      });
      view = 'diagram';
      renderWizard();
    },
    code: async () => {
      collect();
      if (source.id && !source.files) source.files = (await read('list_templates', { template: source.id })).files;
      view = 'code';
      renderWizard();
    },
    diagram: () => {
      collect();
      view = 'diagram';
      renderWizard();
    },
    size: async () => {
      collect();
      if (!/^[a-z][a-z0-9-]{0,47}$/.test(draft.name))
        throw Error('Use 1–48 lowercase letters, digits or hyphens, beginning with a letter.');
      if (envs.some((x) => x.d.name === draft.name)) throw Error('Name already used. Select Edit in Overview.');
      if (draft.kind === 'vps') {
        draft.control_plane_sku = '';
        draft.control_plane_count = 0;
      }
      await size();
    },
    structure: () => {
      collect();
      step = 0;
      renderWizard();
    },
    instances: () => {
      step = 1;
      renderWizard();
    },
    reloadTypes: () => {
      collect();
      return size(true);
    },
    sku: (v) => {
      draft.sku = v;
      listTypes();
    },
    review: async () => {
      collect();
      if (
        !Number.isInteger(draft.count) ||
        draft.count < 1 ||
        draft.count > 1000 ||
        !types.some((t) => t.sku === draft.sku && t.enabled !== false)
      )
        throw Error('Select an available instance type and a count from 1 to 1000.');
      if (
        draft.kind === 'kubespray' &&
        !types.some((x) => x.sku === draft.control_plane_sku && x.enabled !== false)
      )
        throw Error('Choose a control plane type.');
      if (!draft.image || (source.image_pattern && !new RegExp(source.image_pattern).test(draft.image)))
        throw Error(source.image_hint || 'Choose an image.');
      const config = await read('get_runner_settings');
      version =
        draft.kind === 'kubespray'
          ? 'Kubespray ' +
            config.kubespray_version +
            (draft.consumer === 'core' && !source.repo && types.find((x) => x.sku === draft.sku)?.gpu_count
              ? config.tower && config.worker_image_ready
                ? ' · One agent per GPU worker.'
                : ' · Plan only. Check Tower and GPU image settings.'
              : '.')
          : draft.consumer === 'core' && !source.repo
            ? config.tower
              ? 'Agent registration follows bootstrap.'
              : 'Local only. Configure the Tower route before apply.'
            : '';
      step = 2;
      renderWizard();
    },
    plan: () => launch('plan'),
    drift: () => launch('drift'),
    destroy: () => launch('destroy'),
    health: () => launch('health'),
    backup: () => launch('backup'),
    configure: () => launch('configure'),
    approve: async () => {
      await write('tf_approve', { id: run.id, digest: run.digest, intent: run.intent });
      await inspect(run.id);
    },
    poll: () => {
      clearTimeout(timer);
      return follow();
    },
    log: inspect,
    connect: async (profile) => {
      await write('refresh_catalog', { profile });
      await settings();
    },
    endpoints: async () => {
      const tower = el('towerUrl').value.trim(),
        collector = el('otelUrl').value.trim();
      if ([tower, collector].some((url) => url && !url.startsWith('https://')))
        throw Error('Use HTTPS base URLs, or leave empty for local-only planning.');
      await write('set_endpoints', { tower, collector });
      await settings();
      status('Saved. Generate a new plan to use the updated routes.');
    },
    saveVersion: async () => {
      await write('save_runner_settings', { kubespray_version: el('release').value });
      await settings();
      status('Version saved.');
    },
  };
  document.addEventListener('click', (ev) => {
    const b = ev.target.closest('button[data-a]');
    if (b) task(() => actions[b.dataset.a](b.dataset.v));
  });
  document.addEventListener('change', (ev) => {
    const k = ev.target.id;
    if (k === 'env') {
      selected = Number(ev.target.value);
      overview();
    }
    if (k === 'order') listTypes();
    if (['basis', 'provider', 'period', 'by'].includes(k)) totals();
  });
  document.addEventListener('input', (ev) => {
    if (ev.target.id === 'workerCount') scalePreview();
    if (ev.target.id === 'query') {
      filter = ev.target.value;
      listTypes();
    }
  });
  task(load);
})();
