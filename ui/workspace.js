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
.depGrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:18px;margin-top:18px}.depList,.dep{display:flex;flex-direction:column;gap:6px;min-width:0}.depList{position:relative}.depList+.depList:before{content:"→";position:absolute;left:-17px;top:50px;color:var(--a)}button.dep{align-items:flex-start;text-align:left;padding:12px;overflow-wrap:anywhere}button.dep.active{border-color:var(--a);background:#443757}.dep small:first-child{color:var(--a);font-size:10px;letter-spacing:1px}@media(max-width:580px){.depGrid{grid-template-columns:1fr}.depList+.depList:before{display:none}}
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
.tfRow{margin-top:12px;padding:10px 12px;border-radius:8px;background:#222b2f}
.tfRow small:last-child{margin-left:auto}
.tag.neutral{background:#39454b;color:#d4dfe3}
.tag.warn{background:#594524;color:#ffdb91}
.tag.bad{background:#592e37;color:#ffbbc5}
.canvas{background:radial-gradient(#415055 1px,transparent 1px) #1d252a;background-size:17px 17px;padding:24px;min-height:230px;text-align:center;border-radius:9px;margin-top:12px}
.node{background:#293439;border:1px solid #607580;display:inline-flex;gap:10px;text-align:left;align-items:center;padding:11px 15px;border-radius:9px;overflow-wrap:anywhere}
.icon{display:inline-grid;place-items:center;width:34px;height:34px;border-radius:8px;background:#43365a;color:#ddc6ff;font-size:21px;flex:none}
.edge{width:2px;height:19px;background:#8599a3;margin:auto}.zone{border:1px dashed #7a8e97;padding:12px;border-radius:9px;background:#23303699}.zone+.zone{margin-top:10px}


.boardScroll{overflow:auto;margin-top:14px;border:1px solid #48545e;border-radius:12px;background:radial-gradient(#415055 1px,transparent 1px) #192227;background-size:18px 18px}
.board{width:760px;height:414px;position:relative;margin:0 auto}
.board>svg{position:absolute;inset:0;pointer-events:none}
.board>svg path{stroke:#7ac8be;stroke-width:2;fill:none;stroke-dasharray:6 4}
.block{position:absolute;width:198px;height:102px;display:grid;align-content:center;gap:4px;text-align:left;background:#2c3941;border:1px solid #55747a;border-radius:11px;box-shadow:0 6px 15px #10151b66;cursor:grab;touch-action:none;user-select:none;font-size:13px}
.block b,.block small{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.block .row{flex-wrap:nowrap;gap:7px;font-size:12px}.block{grid-template-columns:minmax(0,1fr);grid-template-rows:23px 20px 19px}.block i{color:#98e3cf;line-height:0}.block:active{cursor:grabbing;z-index:2}
.block:disabled{opacity:1;cursor:default}
.block[data-block=edge]{border-color:#d5a976}.block[data-block=worker],.block[data-block=vps]{border-color:#b294d5}
.tfLegend,.tfExtras{margin-top:14px;font-size:12px;gap:14px}
.present{--tf:90,224,177}.missing{--tf:255,118,136}.warn{--tf:255,189,86}
.tfLegend span,.tfCount{color:rgb(var(--tf))}
.tfChip{padding:7px 12px;border-radius:8px;background:#243137;border:1px solid transparent}
.board .block.tfGlow,.tfChip.tfGlow,.node.tfGlow{border-color:rgba(var(--tf),.79);box-shadow:0 7px 17px -3px rgba(var(--tf),.46),0 0 8px rgba(var(--tf),.14)}
.tfCount{font:600 11px/1.5 system-ui;white-space:nowrap;margin-left:6px}
.block .tfCount{position:absolute;bottom:-10px;right:9px;padding:1px 7px;background:#182225;border:1px solid rgba(var(--tf),.6);border-radius:8px}
.block.active{outline:2px solid var(--a);outline-offset:3px}
.notice{color:#ecd1a3;font-size:13px;margin:12px 0 0}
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
  const targets = [
    ['core', 'Training'],
    ...['harness', 'artex']
      .filter((k) => ctx.enabled?.includes('xgpu-' + k))
      .map((k) => [k, k === 'artex' ? 'Artex' : 'Harness']),
  ];
  const destination = (id) => targets.find(([key]) => key === id)?.[1] || id;
  const workerPools = (d) => [
    { sku: d.sku, count: d.count, consumer: d.consumer, slot: 0 },
    ...(d.extra_pools || []),
  ];
  const selectedPool = () => draft.extra_pools?.find((p) => 'pool' + p.slot === part) || draft;
  const poolName = (slot) => (slot ? 'Pool ' + slot : 'Main pool');
  const pools = (d) =>
    d.pools || [
      ...(d.kind === 'kubespray'
        ? [{ role: 'control_plane', count: d.control_plane_count, type: { sku: d.control_plane_sku } }]
        : []),
      ...workerPools(d).map((p) => ({
        role: d.kind === 'kubespray' ? 'worker' : 'vps',
        slot: p.slot,
        consumer: p.consumer,
        count: p.count,
        type: { sku: p.sku },
      })),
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
      e(
        (h.labels['xgpu-role'] === 'worker' ? poolName(Number(h.labels['xgpu-pool'] || 0)) + ' · ' : '') +
          (h.labels['xgpu-sku'] || h.site),
      ) +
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
  let registry = { items: [], drafts: {} },
    offline = false,
    draftVersion = 0;
  function library() {
    return (
      '<section><header><h3>Infrastructure Designer</h3>' +
      tag('Draft mode') +
      '</header><p>Start with a topology. Save your design before connecting a cloud account.</p><div class="grid">' +
      templates
        .map((t, i) => {
          const saved = registry.drafts[t.id];
          return (
            '<article><small>' +
            e(t.provider.toUpperCase()) +
            ' · ' +
            (t.kind === 'kubespray' ? 'Kubernetes' : 'VPS') +
            '</small><h3>' +
            e(saved?.name || t.name) +
            '</h3><small>' +
            e(saved ? 'Saved draft · revision ' + saved.revision : t.description) +
            '</small>' +
            btn('startDraft', saved ? 'Resume draft' : 'Open Designer', 'primary', i) +
            '</article>'
          );
        })
        .join('') +
      '</div></section>'
    );
  }
  function software() {
    const node = selectedPool(),
      kind = draft.kind === 'kubespray' ? 'kubernetes' : 'virtual_machine';
    const gpu = types.find((x) => x.sku === node.sku)?.gpu_count;
    const training = node.consumer === 'core' && (kind === 'virtual_machine' || gpu || offline);
    const list = registry.items.filter(
      (w) =>
        w.targets.includes(kind) &&
        (w.owner === 'infra'
          ? w.gpu_required
            ? (offline || gpu) && (kind === 'kubernetes' || training)
            : training
          : w.owner === node.consumer),
    );
    return (
      '<section><header><h3>Software · ' +
      e(destination(node.consumer)) +
      '</h3>' +
      tag(kind === 'kubernetes' ? 'Worker' : 'Host') +
      '</header><div class="grid">' +
      list
        .map(
          (w) =>
            '<article><h3>' +
            e(w.display_name) +
            '</h3><small>' +
            e(w.owner) +
            ' · v' +
            e(w.version) +
            '</small>' +
            (w.id === 'infra.collector'
              ? pick(
                  'collectorChoice',
                  'Telemetry',
                  [
                    [0, 'Install when OTLP is configured'],
                    [1, 'Skip installation'],
                  ],
                  draft.design.skip_collector?.includes(node.slot || 0) ? 1 : 0,
                )
              : '<small>' +
                (!w.executable
                  ? 'Published metadata · installer unavailable'
                  : w.gpu_required
                    ? 'Automatic on NVIDIA hosts'
                    : kind === 'kubernetes'
                      ? 'Automatic on training GPU workers'
                      : 'Automatic on training hosts') +
                '</small>') +
            '</article>',
        )
        .join('') +
      '</div>' +
      (node.consumer !== 'core' && !list.some((w) => w.owner === node.consumer)
        ? '<p class="notice">No worker installer published by ' +
          e(destination(node.consumer)) +
          '. Infra prepares and assigns the host.</p>'
        : '') +
      '</section>'
    );
  }
  let part = 'network',
    previewFile = '',
    drag = null;
  function defaultDesign(d) {
    const prefix = d.provider === 'aws' ? '10.43.' : '10.42.';
    return {
      cidr: prefix + '0.0/16',
      subnet: prefix + '0.0/20',
      edge: prefix + '16.0/24',
      ssh: '',
      mode: d.provider === 'hetzner' && d.kind === 'kubespray' ? 'private_lan' : 'public',
      layout: {},
    };
  }
  function glyph(id) {
    const paths = {
      '⌘': 'M9 3H15V9H9Z M2 15H8V21H2Z M16 15H22V21H16Z M12 9V12 M5 15V12H19V15',
      '↗': 'M3 9H21L16 4 M21 15H3L8 20',
      '◇': 'M12 2L22 8L12 14L2 8Z M2 13L12 19L22 13',
      '▥': 'M12 2L21 7V17L12 22L3 17V7Z M3 7L12 12L21 7 M12 12V22',
      '▤': 'M3 3H21V10H3Z M3 14H21V21H3Z M6 6H9 M6 17H9',
    };
    return (
      '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="' +
      paths[id] +
      '"/></svg>'
    );
  }
  const poolKey = (p) => p.slot ? 'pool' + p.slot : p.role;
  function stackState(d) {
    const stacks = d.terraform || [];
    return stacks.find((r) => r.stack === 'main') || (stacks.length === 1 ? stacks[0] : null);
  }
  function componentStates(d, r) {
    if (!r?.managed || !r.components) return {};
    const aws = d.provider === 'aws', nat = aws && d.design?.mode === 'nat';
    const expected = { firewall: 1, key: 1 };
    if (aws || d.kind === 'kubespray' || d.design?.mode === 'private_lan') Object.assign(expected, { network: 1, subnet: 1 });
    if (aws) expected.internet = 1;
    if (nat) Object.assign(expected, { edge: 1, nat: 1, jump: 1 });
    for (const p of pools(d)) expected[poolKey(p)] = p.count;
    const states = {};
    for (const key of new Set([...Object.keys(expected), ...Object.keys(r.components)])) {
      const { count = 0, tainted = 0 } = r.components[key] || {};
      const target = expected[key] || 0;
      const tone = tainted ? 'warn' : !count ? 'missing' : count === target ? 'present' : 'warn';
      states[key] = { tone, text: count + '/' + target + (tainted ? ' · ' + tainted + ' tainted' : '') };
    }
    return Object.values(states).some((item) => item.tone !== 'present') ? states : {};
  }
  const glow = (state) => state ? ' tfGlow ' + state.tone : '';
  const countLabel = (state) => state ? '<span class="tfCount">' + e(state.text) + '</span>' : '';
  function componentBar(states, mapped, stack) {
    if (!Object.keys(states).length) return '';
    const labels = { key: 'SSH key', firewall: 'Firewall', network: 'Network', subnet: 'Subnet',
      internet: 'Internet gateway', nat: 'NAT gateway', jump: 'Bastion', edge: 'Public subnet' };
    const legend = '<div class="row tfLegend"><small>Terraform · ' + e(stack) + ' · recorded / expected</small>' +
      '<span class="present">● In state</span><span class="warn">● Partial or tainted</span>' +
      '<span class="missing">● Missing</span></div>';
    return legend + '<div class="row tfExtras">' + Object.entries(states).filter(([k]) => !mapped.includes(k))
      .map(([k, state]) => '<div class="tfChip' + glow(state) + '">' + e(labels[k] || k) + ' ' + countLabel(state) + '</div>').join('') + '</div>';
  }
  function removalControl(d) {
    const rows = d.terraform || [];
    if (!rows.length) return btn('destroy', 'Plan removal', 'danger');
    return rows.map((r) => {
      const name = rows.length > 1 ? r.stack + ' · ' : '';
      if (r.check === 'uncertain' && !r.recovery)
        return '<small>' + name + 'Removal blocked. Verify the failed run, state lock and rescue copy first.</small>';
      if (r.check === 'busy') return '<small>' + name + 'Wait for the active operation or lock to finish.</small>';
      if (r.managed === 0 || r.serial == null) return '';
      if (r.managed == null) return '<small>State unreadable. Refresh before planning removal.</small>';
      const partial = Object.keys(componentStates(d, r)).length || r.recovery;
      return btn('destroy', name + (partial ? 'Plan partial removal' : 'Plan removal'), 'danger', r.stack);
    }).join('');
  }
  function chart(d, editable = false, states = {}) {
    const net = d.design,
      aws = d.provider === 'aws',
      nat = net.mode === 'nat',
      lan = aws || net.mode === 'private_lan',
      cluster = d.kind === 'kubespray';
    const boxes = [],
      height = 414 + 124 * (d.extra_pools?.length || 0);
    let offset = 0;
    function add(id, x, y, icon, title, line, detail, parent) {
      const xy = net.layout[id] || [x, y];
      boxes.push({
        id,
        x: Math.min(540, xy[0]),
        y: Math.min(height - 112, xy[1]),
        icon,
        title,
        line,
        detail,
        parent,
      });
    }
    add(
      'network',
      24,
      142,
      '⌘',
      aws ? 'AWS VPC' : lan ? 'Private network' : 'Public network',
      lan ? net.cidr : d.location,
      d.provider.toUpperCase() + ' · ' + d.location,
    );
    if (nat) add('edge', 265, 26, '↗', 'Public subnet', net.edge, 'NAT gateway + bastion', 'network');
    add(
      'subnet',
      265,
      nat ? 244 : 142,
      '◇',
      nat ? 'Private subnet' : lan ? 'Node subnet' : 'Public IPv4',
      lan ? net.subnet : 'Direct access',
      nat ? 'Outbound via NAT' : aws ? 'Internet gateway' : lan ? 'LAN + public access' : 'SSH firewall',
      nat ? 'edge' : 'network',
    );
    for (const p of pools(d)) {
      const plane = p.role === 'control_plane',
        detail = p.type.gpu_count ? p.type : types?.find((t) => t.sku === p.type.sku);
      add(
        p.slot ? 'pool' + p.slot : p.role,
        535,
        cluster ? (plane ? 53 : 232 + 124 * offset++) : 142,
        plane ? '▥' : '▤',
        plane
          ? 'Control plane'
          : cluster
            ? poolName(p.slot) + ' · ' + destination(p.consumer || d.consumer)
            : 'VPS fleet',
        p.count + ' × ' + (p.type.sku || 'Select type'),
        detail?.gpu_count
          ? p.count * detail.gpu_count + ' GPU · ' + (detail.gpu_model || 'Accelerated')
          : p.role === 'control_plane'
            ? 'etcd · Kubernetes API'
            : cluster
              ? 'CPU workers'
              : destination(d.consumer),
        'subnet',
      );
    }
    const links = boxes
      .filter((b) => b.parent)
      .map(
        (b) =>
          '<path data-from="' +
          b.parent +
          '" data-to="' +
          b.id +
          '" d="' +
          wire(
            boxes.find((a) => a.id === b.parent),
            b,
          ) +
          '"/>',
      )
      .join('');
    return (
      componentBar(states, boxes.map((b) => b.id), stackState(d)?.stack) +
      '<div class="boardScroll"><div class="board" id="board" style="height:' +
      height +
      'px"><svg width="760" height="' +
      height +
      '" aria-hidden="true">' +
      links +
      '</svg>' +
      boxes
        .map(
          (b) =>
            '<button class="block ' +
            (editable && part === b.id ? 'active' : '') + glow(states[b.id]) +
            '" style="left:' +
            b.x +
            'px;top:' +
            b.y +
            'px" data-block="' +
            b.id +
            '" ' +
            (editable ? 'data-a="part" data-v="' + b.id + '"' : 'disabled') +
            '><span class="row"><i>' +
            glyph(b.icon) +
            '</i>' +
            e(b.title) +
            '</span><b>' +
            e(b.line) +
            '</b><small>' +
            e(b.detail) +
            '</small>' + countLabel(states[b.id]) + '</button>',
        )
        .join('') +
      '</div></div>'
    );
  }
  function wire(a, b) {
    const x = a.x + 99,
      y = a.y + 51,
      u = b.x + 99,
      v = b.y + 51;
    return 'M ' + x + ' ' + y + ' C ' + u + ' ' + y + ' ' + x + ' ' + v + ' ' + u + ' ' + v;
  }
  document.addEventListener('pointerdown', (ev) => {
    const target = ev.target.closest('[data-block]:not(:disabled)');
    if (!target || ev.button !== 0) return;
    target.setPointerCapture(ev.pointerId);
    drag = { target, x: ev.clientX - target.offsetLeft, y: ev.clientY - target.offsetTop };
  });
  document.addEventListener('pointermove', (ev) => {
    if (!drag || !drag.target.hasPointerCapture(ev.pointerId)) return;
    const { target, x, y } = drag,
      left = Math.min(540, Math.max(0, Math.round((ev.clientX - x) / 6) * 6)),
      top = Math.min(el('board').offsetHeight - 112, Math.max(0, Math.round((ev.clientY - y) / 6) * 6));
    target.style.left = left + 'px';
    target.style.top = top + 'px';
    draft.design.layout[target.dataset.block] = [left, top];
    const pos = (id) => {
      const b = document.querySelector('[data-block="' + id + '"]');
      return { x: b.offsetLeft, y: b.offsetTop };
    };
    el('board')
      .querySelectorAll('path[data-from]')
      .forEach((p) => p.setAttribute('d', wire(pos(p.dataset.from), pos(p.dataset.to))));
  });
  for (const event of ['pointerup', 'pointercancel', 'lostpointercapture'])
    document.addEventListener(event, () => {
      drag = null;
    });
  function inspector() {
    const n = draft.design,
      aws = draft.provider === 'aws',
      cluster = draft.kind === 'kubespray';
    const modes = aws
      ? [
          ['public', 'Public IPs'],
          ['nat', 'Private · NAT + bastion'],
        ]
      : [...(!cluster ? [['public', 'Public IPs']] : []), ['private_lan', 'Private LAN + public IPs']];
    let fields;
    if (['network', 'subnet', 'edge'].includes(part)) {
      fields =
        pick('routing', 'Routing', modes, n.mode) +
        (aws || n.mode === 'private_lan'
          ? input('cidr', 'Network CIDR', n.cidr) + input('subnet', 'Node subnet', n.subnet)
          : '') +
        (n.mode === 'nat' ? input('edge', 'Public subnet', n.edge) : '') +
        input(
          'ssh',
          cluster ? 'Runner CIDR · SSH & API' : 'Runner CIDR · SSH',
          n.ssh,
          'placeholder="203.0.113.5/32"',
        );
    } else {
      const plane = part === 'control_plane',
        key = plane ? 'control_plane_sku' : 'sku';
      const choices = types
        .filter((t) => t.enabled !== false)
        .map((t) => [
          t.sku,
          skuLabel(t) + (t.gpu_count ? ' · ' + t.gpu_count + ' × ' + (t.gpu_model || 'GPU') : ''),
        ]);
      fields =
        (offline
          ? '<article><small>Instance type</small>Choose after connecting a cloud account</article>'
          : pick(
              'poolSku',
              plane ? 'Control plane type' : 'Instance type',
              [['', 'Choose type'], ...choices],
              selectedPool()[key],
            )) +
        (plane
          ? pick(
              'poolSize',
              'Control planes',
              [1, 3, 5].map((x) => [x, x]),
              draft.control_plane_count,
            )
          : input('poolSize', 'Instances', selectedPool().count, 'type="number" min="1" max="200"')) +
        (!plane && (cluster || offline)
          ? pick(
              'poolTarget',
              'Destination',
              targets.some(([k]) => k === selectedPool().consumer)
                ? targets
                : [...targets, [selectedPool().consumer, selectedPool().consumer + ' · unavailable']],
              selectedPool().consumer,
            )
          : '');
    }
    return (
      '<section><header><h3>' +
      e(part.startsWith('pool') || part === 'worker' ? poolName(selectedPool().slot) : part.replace('_', ' ')) +
      '</h3>' +
      tag(draft.provider + ' · ' + draft.location) +
      '</header><div class="grid">' +
      fields +
      '</div>' +
      (part.startsWith('pool')
        ? '<footer><small>Removing a deployed pool requires a reviewed plan. Drain nodes first.</small>' +
          btn('deletePool', 'Remove pool', 'danger') +
          '</footer>'
        : '') +
      designNote(n) +
      '</section>'
    );
  }
  function designNote(n) {
    return (
      '<p class="notice">' +
      (n.mode === 'nat'
        ? 'AWS bills NAT, traffic, public IPv4 and the SSH bastion separately. Only the bastion accepts public SSH. Enter the runner’s outbound IPv4 CIDR.'
        : !n.ssh
          ? 'The template allows public SSH and, for Kubernetes, API access. Set the runner CIDR to restrict access.'
          : 'Access restricted to ' + e(n.ssh) + '.') +
      '</p>'
    );
  }
  function readInspector() {
    const n = draft.design;
    if (el('draftName')) draft.name = el('draftName').value.trim();
    if (el('collectorChoice')) {
      const slot = selectedPool().slot || 0;
      n.skip_collector = (n.skip_collector || []).filter((v) => v !== slot);
      if (el('collectorChoice').value === '1') n.skip_collector.push(slot);
    }
    for (const k of ['cidr', 'subnet', 'edge', 'ssh']) if (el(k)) n[k] = el(k).value.trim();
    if (el('routing')) n.mode = el('routing').value;
    if (el('poolSize')) {
      const plane = part === 'control_plane';
      if (el('poolSku')) selectedPool()[plane ? 'control_plane_sku' : 'sku'] = el('poolSku').value;
      selectedPool()[plane ? 'control_plane_count' : 'count'] = Number(el('poolSize').value);
      if (el('poolTarget')) selectedPool().consumer = el('poolTarget').value;
    }
  }
  let dependencyGraph;
  function dependencies(focus) {
    const { nodes, edges, draft: unsized } = dependencyGraph;
    const current =
      nodes.find((n) => n.id === focus) || nodes.find((n) => n.kind === 'compute' && n.id !== 'jump') || nodes[0];
    const byId = new Map(nodes.map((n) => [n.id, n]));
    function related(from, to) {
      const ids = new Set();
      function visit(id) {
        for (const link of edges)
          if (link[from] === id && !ids.has(link[to])) {
            ids.add(link[to]);
            visit(link[to]);
          }
      }
      visit(current.id);
      return [...ids].map((id) => byId.get(id));
    }
    function card(n) {
      return (
        '<button class="dep ' +
        (n === current ? 'active' : '') +
        '" data-a="dependency" data-v="' +
        e(n.id) +
        '"><small>' +
        e(n.kind.toUpperCase()) +
        '</small><b>' +
        e(n.label) +
        '</b><small>' +
        e(n.detail) +
        '</small></button>'
      );
    }
    const column = (title, list, empty) =>
      '<div class="depList"><h3>' +
      title +
      ' · ' +
      list.length +
      '</h3>' +
      (list.map(card).join('') || '<small>' + empty + '</small>') +
      '</div>';
    show(
      '<section><header><h3>Dependencies · ' +
        nodes.length +
        ' resources</h3>' +
        btn('resumeDesign', '← Diagram') +
        '</header><p class="muted">' +
        (unsized ? 'Draft · GPU software is resolved after sizing. ' : '') +
        'Select a resource to trace all upstream and downstream dependencies. This view describes the design before Terraform planning.</p>' +
        '<div class="depGrid">' +
        column('Requires', related('to', 'from'), 'No prerequisites') +
        '<div class="depList"><h3>Selected</h3>' +
        card(current) +
        '</div>' +
        column('Used by', related('from', 'to'), 'No dependents') +
        '</div></section>' +
        '<section><h3>All resources</h3><div class="grid">' +
        nodes.map(card).join('') +
        '</div></section>',
    );
  }
  function draftPayload() {
    const list = workerPools(draft).map(({ slot, count, consumer }) => ({ slot, count, consumer }));
    return {
      template: source.id,
      revision: draftVersion,
      name: draft.name,
      planes: draft.control_plane_count,
      pools: JSON.stringify(list),
      design: JSON.stringify(draft.design),
    };
  }
  function designPage() {
    const scroll = el('board')?.parentElement.scrollLeft || 0;
    header((draft.name || source.name) + ' · Designer', btn('back', 'Overview'));
    show(
      '<section><header><div><h3>Network & compute</h3><small>Select a component to edit it. Drag to arrange the diagram.</small></div><div class="row">' +
        (draft.kind === 'kubespray' && workerPools(draft).length < 6
          ? btn('addPool', '+ Worker pool', 'primary')
          : '') +
        btn('resetLayout', 'Auto layout') +
        btn('dependencies', 'Dependencies') +
        btn('designCode', offline ? 'Template code' : 'Preview HCL') +
        '</div></header>' +
        (offline
          ? '<div class="grid">' +
            input('draftName', 'Draft name', draft.name || '', 'placeholder="training-dev"') +
            '<article><b>Draft · ' +
            e(source.name) +
            '</b><small>No credentials needed. Select a connected profile before choosing SKUs or running Terraform.</small></article></div>'
          : '') +
        chart(draft, true) +
        '</section>' +
        inspector() +
        (['vps', 'worker'].includes(part) || part.startsWith('pool') ? software() : '') +
        '<footer>' +
        (offline
          ? btn('setup', 'Connection & sizing') + btn('saveDraft', 'Save project draft', 'primary')
          : btn('instances', '← Instances') + btn('review', 'Review →', 'primary')) +
        '</footer>',
    );
    el('board').parentElement.scrollLeft = scroll;
  }
  document.addEventListener('change', (ev) => {
    if (!el('board') || step !== 1.5) return;
    if (['routing', 'poolSku', 'poolSize', 'poolTarget', 'cidr', 'subnet', 'edge', 'ssh'].includes(ev.target.id)) {
      readInspector();
      if (['poolTarget', 'poolSku'].includes(ev.target.id)) {
        designPage();
        return;
      }
      if (ev.target.id === 'routing') {
        part = 'network';
        designPage();
        return;
      }
      const parent = el('board').parentElement,
        scroll = parent.scrollLeft;
      parent.outerHTML = chart(draft, true);
      el('board').parentElement.scrollLeft = scroll;
      document.querySelector('.notice').outerHTML = designNote(draft.design);
    }
  });
  function specFields(d) {
    const fields = {};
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
      fields[k] = d[k] ?? (k === 'control_plane_sku' ? '' : 0);
    if (d.extra_pools?.length) fields.extra_pools = JSON.stringify(d.extra_pools);
    if (d.design) fields.design = JSON.stringify(d.design);
    return fields;
  }
  async function generated() {
    const { extra_pools, ...base } = specFields(draft);
    if (draft.kind === 'kubespray') {
      const all = workerPools(draft);
      if (
        all.some(
          (p) =>
            !Number.isInteger(p.count) || p.count < 1 || !types.some((t) => t.enabled !== false && t.sku === p.sku),
        )
      )
        throw Error('Choose an available instance type and a positive count for every pool.');
      if (all.reduce((sum, p) => sum + p.count, draft.control_plane_count) > 200)
        throw Error('The cluster can contain at most 200 nodes.');
      if (all.some((p) => !targets.some(([id]) => id === p.consumer)))
        throw Error('A worker destination is unavailable in this project.');
    }
    const proposal = JSON.stringify({ ...base, environment: draft.name, template: source.id });
    const result = await read('preview_design', { proposal, ...(extra_pools ? { extra_pools } : {}) });
    previewFile = result.hcl;
    dependencyGraph = result.graph;
  }
  function codePreview() {
    return (
      '<details open><summary>designer.auto.tfvars · generated inputs</summary><pre>' +
      e(previewFile) +
      '</pre></details>'
    );
  }
  function diagram(d, t, hosts = [], stack = null) {
    const states = componentStates(d, stack);
    if (d.design)
      return chart(d, false, states) + (hosts.length ? '<div class="fleet">' + hosts.map(hostTile).join('') + '</div>' : '');
    const groups = t?.topology?.groups || [],
      links = t?.topology?.links || [];
    const node = (icon, title, sub, state) =>
      `<div class="node${glow(state)}"><span class="icon">${icon}</span><div>${e(title)}<small>${e(sub)}</small>${countLabel(state)}</div></div>`;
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
              groups.find((g) => g.role === p.role)?.label || p.role, states[poolKey(p)],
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
        node(g.kind === 'firewall' ? '◇' : '⌘', g.label, g.detail || g.kind, states[g.id]) +
        html +
        '</div>';
    return (
      componentBar(states, [...pools(d).map(poolKey), ...groups.map((g) => g.id)], stack?.stack) +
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
    if (ctx.view === 'gitops') return ctx.aggregate ? scopeGitops() : gitops();
    if (ctx.view === 'settings') return settings();
    projects = ctx.aggregate ? await xgpu.readScope() : [{ ...ctx, output: await read(op) }];
    if (ctx.view === 'billing') return billing();
    envs = projects.flatMap((p) => (p.output?.environments || []).map((d) => ({ d, p })));
    templates = projects[0]?.output?.templates || [];
    if (!ctx.aggregate) registry = await read('list_workloads');
    if (mode === 'create') return wizard();
    overview();
  }
  function terraformStatus(d) {
    const badge = (text, tone = 'neutral') => '<span class="tag ' + tone + '">' + e(text) + '</span>';
    const checks = {
      unchecked: ['Not checked'], unknown: ['Check unavailable'], busy: ['In progress', 'warn'],
      uncertain: ['Reconcile required', 'bad'], failed: ['Check failed', 'bad'],
      drift: ['Drift detected', 'bad'], pending: ['Plan pending', 'warn'],
      aligned: ['Cloud matches state', ''], synced: ['In sync', ''],
    };
    if (!d.terraform) return '<div class="row tfRow">' + badge('State unavailable') + '</div>';
    const rows = d.terraform.length ? d.terraform : [{ stack: 'main', check: 'unchecked' }];
    return rows.map((r) => {
      const known = r.managed != null;
      const partial = Object.keys(componentStates(d, r)).length > 0 || (r.managed && r.nodes != null && r.nodes !== d.nodes);
      const label = r.serial == null ? 'No state' : !known ? 'State unreadable' :
        r.managed === 0 ? 'Not deployed' : partial ? 'Partial · ' + r.nodes + '/' + d.nodes + ' nodes' :
        'Deployed · ' + r.managed + ' managed';
      const time = r.checked_at ? new Date(r.checked_at) : null;
      const stale = time && Date.now() - time.getTime() > 3600000;
      const [check, tone] = r.recovery ? ['Removal available', 'warn'] : checks[r.check] || checks.unknown;
      return '<div class="row tfRow"><small>' + e(r.stack) +
        (r.serial == null ? '' : ' · tfstate #' + e(r.serial)) + '</small>' +
        badge(label, partial ? 'warn' : r.managed ? '' : 'neutral') +
        badge(stale && tone === '' ? 'Recheck needed' : check, stale && tone === '' ? 'warn' : tone) +
        (r.active ? badge(r.active, 'warn') : '') +
        (time ? '<small>Checked ' + e(time.toLocaleString()) + '</small>' : '') + '</div>';
    }).join('');
  }
  function overview() {
    mode = 'overview';
    clearTimeout(timer);
    header(
      'Infrastructure · 1.28.0',
      btn('refresh', 'Refresh') + (ctx.aggregate ? '' : btn('new', '+ Create', 'primary')),
    );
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
        '<b>' +
        e(money(d.monthly_net, d.currency)) +
        ' / mo est.</b></header>' +
        terraformStatus(d) +
        diagram(d, t, machines, stackState(d)) +
        '<div id="nodePanel"></div>';
      if (!ctx.aggregate)
        html +=
          '<footer><div class="row">' +
          btn('edit', 'Edit & plan', 'primary') +
          (t ? btn('editDesign', 'Designer') : '') +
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
          (t?.id === 'hetzner-vps' && d.nodes === 1 && d.consumer === 'core' ? btn('snapshots', 'Snapshots') : '') +
          removalControl(d) +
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
    } else html += ctx.aggregate ? '<section>Select a project to design infrastructure.</section>' : library();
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
    offline = false;
    types = [];
    draftVersion = 0;
    mode = 'create';
    step = 0;
    filter = '';
    view = 'diagram';
    profiles = (await read('list_profiles')).items.filter((x) => x.credential_revision > 0);
    sources = (await read('sources')).items;
    const chosen = edit ? current().d : null;
    draft = chosen
      ? { ...structuredClone(chosen), pools: undefined }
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
      (source?.repo ? ['Structure', 'Instances', 'Review'] : ['Structure', 'Instances', 'Designer', 'Review'])
        .map(
          (t, i) =>
            '<span class="' +
            ((step === 2 && !source?.repo ? 3 : step) === i ? 'current' : '') +
            '">' +
            (i + 1) +
            ' · ' +
            t +
            '</span>',
        )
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
          connectionPicker(accounts);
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
          : '<p>Add a matching connection in Settings to plan.</p>';
        html += poolPanel(accounts);
        if (!source.repo)
          html += btn(
            'startDraft',
            registry.drafts[source.id] ? 'Resume draft' : 'Design without credentials',
            '',
            templates.indexOf(source),
          );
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
        (source.repo ? btn('review', 'Review →', 'primary') : btn('designer', 'Designer →', 'primary')) +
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
        (draft.kind === 'kubespray' && !source.repo
          ? table(
              ['Pool', 'Destination', 'Instances', 'GPUs', 'Monthly compute'],
              pools(draft).map((pool, i) => {
                const [count, item] = costs[i],
                  plane = pool.role === 'control_plane';
                const values = [
                  plane ? 'Control plane' : poolName(pool.slot),
                  plane ? 'Kubernetes' : destination(pool.consumer || draft.consumer),
                  count + ' × ' + item.sku,
                  count * (item.gpu_count || 0),
                  money(item.monthly_net == null ? null : count * Number(item.monthly_net), item.currency),
                ];
                return '<tr>' + values.map((v) => '<td>' + e(v) + '</td>').join('') + '</tr>';
              }),
            )
          : '') +
        (draft.design ? designNote(draft.design) + codePreview() : '') +
        '<p>' +
        e(source.name || source.repo) +
        ' · ' +
        e(draft.profile) +
        ' · ' +
        e(draft.location) +
        '</p><small>' +
        e(version) +
        ' Save the definition and calculate changes. Provisioning requires separate approval.</small><footer>' +
        (draft.design ? btn('designer', '← Designer') : btn('instances', '← Instances')) +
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
    if (!profile)
      throw Error(
        profiles.length ? 'Choose a region or zone before sizing.' : 'Connect a cloud profile in Settings first.',
      );
    draft.location = profile.location;
    draft.provider = profile.provider;
    if (refresh || !profile.type_count || profile.status === 'Stale') {
      await write('refresh_catalog', { profile: draft.profile });
      profile.status = 'Current';
    }
    images = source.repo ? [] : (await read('images', { profile: draft.profile })).items || [];
    if (draft.image && !images.some((x) => x.id === draft.image))
      images.unshift({ id: draft.image, label: draft.image });
    types = (await read('list_server_types', { profile: draft.profile })).items.map((row) =>
      !source.repo && row.bootstrap_issue ? { ...row, enabled: false, availability: row.bootstrap_issue } : row,
    );
    if (!types.length) throw Error('The selected region has no catalog entries.');
    step = 1;
    renderWizard();
  }
  async function checkpoints() {
    const { d, p } = current();
    const available = p.output.machines.some((m) => m.labels?.['xgpu-environment'] === d.name);
    const { rate, currency, items } = await read('snapshots', { environment: d.name });
    const gb = d.pools[0].type.disk_gb;
    header('Snapshots · ' + d.name, btn('back', 'Overview'));
    show(
      '<section><h3>Hetzner · root disk</h3><p>' + e(rate + ' ' + currency) + ' net / GB per month' +
      (gb ? ' · up to ' + e((Number(rate) * gb).toFixed(4) + ' ' + currency) + ' per month for ' + e(gb) + ' GB' : '') +
      '</p><p>Charged by compressed size and retention time. Each shutdown with a snapshot keeps another paid copy. Delete unused images in Hetzner.</p>' +
      '<p class="notice">Drain jobs first. Snapshots contain files and local credentials. Attached volumes are unsupported. Restore always re-enrolls the agent.</p>' +
      (available ? btn('checkpoint', 'Plan snapshot & removal', 'danger') : '') + '</section>' +
      '<section><h3>Recorded images</h3>' +
      table(['Created', 'Image', 'Compressed GB', 'Est. / month', 'Restore'], items.map((i) =>
        '<tr><td>' + e(i.created.slice(0, 19).replace('T', ' ')) + '</td><td>' + e(i.image) + '</td><td>' +
        e(i.size ?? '—') + '</td><td>' + e(i.monthly ? Number(i.monthly).toFixed(4) + ' ' + currency : '—') +
        '</td><td>' + (i.eligible && !available ? btn('restoreFull', 'Full setup', '', i.id) +
        btn('restoreFast', 'Skip bootstrap', '', i.id) : 'Unavailable') + '</td></tr>')) +
      '<small>Newest first. Availability is checked again by Terraform during planning.</small></section>');
  }
  function src(s) {
    return s.repo
      ? { repo: s.repo, branch: s.branch, directory: s.directory, stack: s.stack }
      : { template: s.id || s.template, stack: s.stack || 'main' };
  }
  async function launch(intent, params = {}) {
    const plan = intent === 'plan' && !params.snapshot_run,
      d = plan ? draft : current().d;
    const previous = plan
      ? source
      : current().p.output.runs.find((r) => r.environment === d.name && (!params.stack || r.stack === params.stack)) ||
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
    if (params.recovery) {
      if (body.repo) throw Error('Review the original template before removing this stack.');
      body.template = params.recovery.template;
    }
    if (plan) Object.assign(body, specFields(d));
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
    const active = ['REMOVAL_QUEUED', 'REMOVAL_PLANNING', 'QUEUED', 'PLANNING', 'APPROVED', 'APPLYING', 'CONFIGURING'].includes(data.status);
    const approve =
      (run.needs_core || run.needs_route || run.needs_image) && run.status === 'REVIEW'
        ? '<small>Plan only. ' +
          (run.needs_core ? 'Configure Core sync on Infra (XGPU_CORE_URL and XGPU_CORE_TOKEN). ' : '') +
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
        (run.partial_removal ? '<p class="muted">Partial removal · Review each deletion against the provider. Only tracked resources can be removed. Approval also acknowledges the failed apply.</p>' : '') +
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

  const connectionName = (p) => p.profile.split('@')[0];
  const connectionNames = (list) => [...new Set(list.map(connectionName))];
  function locationOptions(list, name) {
    const rows = list.filter((p) => connectionName(p) === name);
    return [...(rows.length > 1 ? [['', 'Choose a location']] : []), ...rows.map((p) => [p.profile, p.location])];
  }
  function connectionPicker(list) {
    const known = list.find((p) => p.profile === draft.profile);
    const names = connectionNames(list);
    const active = known ? connectionName(known) : names[0];
    return (
      pick(
        'connectionName',
        'Connection',
        names.map((n) => [n, n]),
        active,
      ) + pick('profile', 'Region or zone', locationOptions(list, active), draft.profile)
    );
  }
  document.addEventListener('change', (ev) => {
    if (['needCpu', 'needRam', 'needGpu', 'needModel'].includes(ev.target.id) && el('poolResults'))
      el('poolResults').innerHTML = '';
    if (ev.target.id === 'connectionName') {
      const rows = locationOptions(profiles, ev.target.value);
      el('profile').innerHTML = options(rows, rows[0]?.[0]);
    }
  });
  let rankedOffers = [];
  function poolPanel(accounts) {
    const provider = source.provider;
    if (!provider || !accounts.length || draft.revision) return '';
    const names = connectionNames(accounts);
    const number = (id, label, min) => input(id, label, min, 'type="number" step="1" min="' + min + '"');
    return (
      '<section><header><h3>Find a placement</h3>' +
      tag(provider + ' · ' + names.length + ' connections') +
      '</header>' +
      '<small>Compare the main pool across project and inherited connections. One environment uses one location.</small>' +
      '<div class="grid">' +
      number('needCpu', 'Minimum vCPU', 1) +
      number('needRam', 'RAM · GiB', 1) +
      number('needGpu', 'GPUs', 0) +
      input('needModel', 'Instance or GPU model', '', 'placeholder="Optional" maxlength="100"') +
      '</div>' +
      '<div class="row">' +
      btn('comparePool', 'Compare locations', 'primary') +
      names.map((n) => btn('syncPool', 'Sync ' + n, '', n)).join('') +
      '</div><div id="poolResults"></div></section>'
    );
  }
  async function comparePool() {
    const constraints = { provider: source.provider, search: el('needModel').value.trim() };
    for (const [id, key] of [
      ['needCpu', 'min_cpu'],
      ['needRam', 'min_ram_gib'],
      ['needGpu', 'min_gpu'],
    ]) {
      if (!el(id).reportValidity() || el(id).value === '') throw Error('Enter minimum CPU, RAM and GPU counts.');
      constraints[key] = Number(el(id).value);
    }
    const result = await read('pool_offers', constraints);
    rankedOffers = result.items;
    const seen = new Set();
    el('poolResults').innerHTML =
      '<p>' +
      result.current +
      ' / ' +
      result.locations +
      ' locations current · ' +
      result.matches +
      ' priced matches</p>' +
      '<small>Lowest monthly estimate per location and currency. Prices exclude storage and networking. Catalog listings do not reserve capacity.</small>' +
      (rankedOffers.length
        ? table(
            ['Connection', 'Location', 'Instance', 'GPU', 'Per node / mo', ''],
            rankedOffers.map((x, i) => {
              const best = !seen.has(x.currency);
              seen.add(x.currency);
              return (
                '<tr><td>' +
                e(connectionName(x)) +
                ' ' +
                tag(x.scope) +
                '</td><td>' +
                e(x.location) +
                '<br>' +
                e(x.availability) +
                '</td><td>' +
                e(skuLabel(x)) +
                '</td><td>' +
                e(x.gpu_count ? x.gpu_count + ' × ' + (x.gpu_model || 'GPU') : '—') +
                '</td><td>' +
                e(money(x.monthly_net, x.currency)) +
                '</td><td>' +
                btn('applyOffer', best ? 'Use lowest ' + x.currency : 'Use', best ? 'primary' : '', i) +
                '</td></tr>'
              );
            }),
          )
        : '<p>Sync a connection or relax the requirements. Only current, priced, unrestricted SKUs are compared.</p>');
  }
  async function syncPool(name) {
    await write('sync_connection', { connection: name });
    if (el('poolResults')) {
      profiles = (await read('list_profiles')).items.filter((p) => p.credential_revision > 0);
      await comparePool();
    } else await settings();
    status('Catalog subscription updated. Regional feeds refresh in the background.');
  }
  async function applyOffer(i) {
    const offer = rankedOffers[i];
    if (!offer || offer.provider !== source.provider) throw Error('Compare locations again.');
    const selector = el('connectionName');
    selector.value = connectionName(offer);
    selector.dispatchEvent(new Event('change', { bubbles: true }));
    el('profile').value = offer.profile;
    if (el('profile').value !== offer.profile) throw Error('Connection changed. Refresh the workspace.');
    if (draft.profile !== offer.profile) {
      draft.control_plane_sku = '';
      for (const p of draft.extra_pools || []) p.sku = '';
      draft.image = source.provider === 'hetzner' ? 'ubuntu-24.04' : '';
    }
    draft.sku = offer.sku;
    await actions.size();
    if (!types.some((t) => t.sku === offer.sku && t.enabled !== false))
      throw Error('Instance no longer available. Select another type.');
  }
  async function limits(i) {
    const profile = el('catalogLocation' + i).value;
    const data = await read('account_limits', { profile });
    el('quota' + i).innerHTML =
      '<small>' +
      e(profile) +
      ' · ' +
      data.items.length +
      ' / ' +
      data.total +
      ' metrics</small>' +
      table(
        ['Quota', 'Used', 'Limit', 'Free'],
        data.items.map(
          (q) =>
            '<tr>' +
            [q.metric, q.used, q.limit, q.remaining].map((v) => '<td>' + e(v ?? '—') + '</td>').join('') +
            '</tr>',
        ),
      );
  }
  function cloudConnections() {
    return connectionNames(profiles)
      .map((name, i) => {
        const rows = profiles.filter((p) => connectionName(p) === name);
        const first = rows[0];
        return (
          '<article><header><h3>' +
          e(name) +
          '</h3>' +
          tag(first.scope || 'project') +
          '</header><small>' +
          e(first.provider) +
          ' · ' +
          rows.length +
          ' locations · ' +
          rows.filter((p) => p.status === 'Current').length +
          ' current</small>' +
          (first.credential_revision ? btn('syncPool', 'Sync all locations', 'primary', name) : '') +
          pick(
            'catalogLocation' + i,
            'Catalog region or zone',
            rows.map((p) => [p.profile, p.location + (p.type_count ? ' · ' + p.type_count + ' types' : '')]),
            first.profile,
          ) +
          btn('connect', 'Refresh selected catalog', '', i) +
          btn('limits', 'Quotas', '', i) +
          '<div id="quota' +
          i +
          '"></div>' +
          '</article>'
        );
      })
      .join('');
  }
  async function settings() {
    header('Cloud connections', btn('refresh', 'Refresh'));
    profiles = (await read('list_profiles')).items;
    const settings = await read('get_runner_settings'),
      tags = await read('releases');
    show(
      '<div class="grid">' +
        (cloudConnections() ||
          '<article>Use the encrypted forms below for project or group keys. A matching project profile overrides the group profile.</article>') +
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
                (h.consumer !== 'unassigned' ? btn('release', 'Release assignment', 'danger') : '') +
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
      workers = scopedHosts().filter(
        (h) =>
          h.labels['xgpu-role'] === 'worker' &&
          Number(h.labels['xgpu-pool'] || 0) === Number(el('scalePool').value),
      );
    const removed = workers.filter((h) => Number(h.name.split('-').pop()) >= n);
    el('scaleNote').textContent = !el('workerCount').checkValidity()
      ? 'Choose a whole number within the limit.'
      : removed.length
        ? 'Drain before applying and stop any training agents. Workers to remove: ' +
          removed.map((h) => h.name).join(', ')
        : workers.length + ' in inventory → ' + n + ' requested. Review Terraform changes before applying.';
  }
  let ci, review;
  function github(repo, suffix, title) {
    const url = 'https://github.com/' + repo + suffix;
    return xgpu.openLink ? btn('externalLink', title + ' ↗', '', url) : '<small>' + e(url) + '</small>';
  }
  function mappedInfrastructure(data) {
    return (
      '<section><header><h3>Repository infrastructure</h3>' +
      tag(data.mappings.length + ' mapped') +
      '</header>' +
      (data.mappings
        .map((m) => {
          const d = m.definition;
          return (
            '<article><header><h3>' +
            e(m.environment) +
            '</h3>' +
            tag(m.origin) +
            '</header><small>' +
            e(m.repo + ' / ' + m.directory) +
            '</small>' +
            '<p>' +
            e(m.stacks.join(' · ')) +
            '</p>' +
            (d
              ? '<p>' +
                e([d.provider, d.location, d.kind, d.nodes + ' nodes'].join(' · ')) +
                ' · ' +
                e(money(d.monthly_net, d.currency)) +
                ' / mo est.</p>'
              : '<p class="muted">Repository only · no saved environment in Infra</p>') +
            '<div class="row">' +
            (m.ref ? github(m.repo, '/tree/' + m.ref + '/' + m.directory, 'Open HCL') : '') +
            (m.pr ? github(m.repo, '/pull/' + m.pr, 'PR #' + m.pr) : '') +
            '</div>' +
            (m.plans.length
              ? '<details><summary>Terraform history · ' +
                m.plans.length +
                '</summary>' +
                m.plans
                  .map(
                    (p) =>
                      '<h3>' +
                      e(p.created + ' UTC · ' + p.intent + ' · ' + p.status) +
                      '</h3><small>' +
                      e(p.stack + ' · definition v' + p.revision) +
                      '</small><pre>' +
                      e(p.preview || 'No plan available') +
                      '</pre>',
                  )
                  .join('') +
                '</details>'
              : '') +
            '</article>'
          );
        })
        .join('') ||
        '<p class="muted">No approved source, generated pull request or verified infrastructure directory.</p>') +
      '</section>'
    );
  }
  function scanReport(run) {
    const findings = run.evidence?.findings;
    if (!findings) return '<small>—</small>';
    const titles = { 'AWS-0107': 'Unrestricted network ingress', 'AWS-0164': 'Automatic public IP assignment' };
    return (
      '<details><summary>' +
      e(
        findings.length
          ? ['CRITICAL', 'HIGH']
              .map((k) => [k, findings.filter((x) => x.severity === k).length])
              .filter((x) => x[1])
              .map(([k, n]) => n + ' ' + k)
              .join(' · ')
          : 'No reported findings',
      ) +
      '</summary>' +
      findings
        .map(
          (item) =>
            '<p>' +
            e(item.id + ' · ' + item.severity) +
            '</p><small>' +
            e(titles[item.id] || 'See check in workflow log') +
            '</small>',
        )
        .join('') +
      (run.evidence.truncated ? '<small>First 100 findings</small>' : '') +
      '</details>'
    );
  }
  async function scopeGitops() {
    header('GitOps · project repositories', btn('refresh', 'Refresh'));
    const rows = await xgpu.readScope();
    show(
      rows
        .map(
          (row) =>
            '<section><header><h3>' +
            e(row.group + ' / ' + row.project) +
            '</h3>' +
            (row.output?.repository ? github(row.output.repository.repo, '', row.output.repository.repo) : '') +
            '</header>' +
            (row.output ? mappedInfrastructure(row.output) : '<p>Unable to load project.</p>') +
            '</section>',
        )
        .join(''),
    );
  }
  let ciDraft;
  function pipelineOptions() {
    const versions = ci.registry.versions;
    const selected = ciDraft.pipeline;
    const profile = versions[selected.version];
    const trigger = (key, label, text) =>
      '<article><small>' +
      label +
      '</small>' +
      (profile.manual.includes(key.replace('_', '-'))
        ? pick(
            key,
            'Trigger',
            [
              ['auto', text],
              ['manual', 'Run manually'],
            ],
            selected[key],
          )
        : '<h3>' + text + '</h3>') +
      '</article>';
    el('ciOptions').innerHTML =
      '<div class="grid">' +
      pick(
        'ciVersion',
        'Pipeline template',
        Object.entries(versions).map(([v, p]) => [v, p.label + ' · v' + v]),
        selected.version,
      ) +
      (selected.gate ? pick('ciGate', 'Trivy findings', Object.entries(profile.gates), selected.gate) : '') +
      '</div><div class="grid"><article><small>01 · PRE-MERGE</small><h3>Pull request</h3><small>Terraform validation' +
      (selected.gate ? ' + Trivy' : '') +
      '</small></article>' +
      trigger('post_merge', '02 · POST-MERGE', 'Push to ' + e(ci.repository?.branch || 'main')) +
      trigger('release', '03 · RELEASE', 'Version tag') +
      '</div>';
    el('ciVersion').onchange = () => {
      const version = el('ciVersion').value;
      ciDraft.pipeline = {
        version,
        gate: Object.keys(versions[version].gates)[0] || '',
        post_merge: 'auto',
        release: 'auto',
      };
      pipelineOptions();
    };
    for (const [id, key] of [
      ['ciGate', 'gate'],
      ['post_merge', 'post_merge'],
      ['release', 'release'],
    ]) {
      if (el(id))
        el(id).onchange = () => {
          ciDraft.pipeline[key] = el(id).value;
        };
    }
  }
  async function gitops(preserve = false) {
    ci = await read('ci_reports');
    const repo = ci.repository;
    header('GitOps & CI', btn('refresh', 'Refresh') + (repo?.connected ? btn('syncCI', 'Sync GitHub') : ''));
    const sources = [
      ...ci.environments.map((n) => ['env/' + n, n]),
      ...ci.templates.map((t) => ['example/' + t, 'Example · ' + t]),
    ];
    if (preserve !== true || !ciDraft || ciDraft.revision !== ci.registry.revision)
      ciDraft = { pipeline: { ...ci.registry.selection }, source: sources[0]?.[0], revision: ci.registry.revision };
    const unique = (key) => [...new Set(ci.runs.map((r) => r[key]))].map((v) => [v, v]);
    show(
      '<section><header><h3>' +
        (repo ? github(repo.repo, '', repo.repo) : 'No repository connected') +
        '</h3>' +
        tag(repo ? repo.scope + ' · ' + repo.branch : 'Preview only') +
        '</header><p class="muted">' +
        (repo?.connected
          ? 'Review changes before opening a draft pull request.'
          : repo
            ? 'Callback reports enabled. Configure a repository token for publication and sync.'
            : 'An operator can bind a dedicated repository or allow projects to share a group repository.') +
        '</p>' +
        '<div id="ciOptions"></div><footer><div class="row">' +
        pick('ciSource', 'Environment or template', sources, ciDraft.source) +
        btn('reviewCI', 'Review files', 'primary') +
        '</div>' +
        btn('savePipeline', 'Save project defaults') +
        '</footer><small>Defaults apply to future previews. Existing workflows change only after a pull request is merged.</small>' +
        ci.changes.map((c) => '<small>' + e(c.environment) + ' · PR #' + e(c.pr) + '</small>').join('') +
        '</section>' +
        mappedInfrastructure(ci) +
        '<section><header><h3>Pipeline reports</h3><div class="row">' +
        pick('ciEnv', 'Environment', [['', 'All'], ...unique('environment')], '') +
        pick('ciStage', 'Stage', [['', 'All'], ...unique('stage')], '') +
        '</div></header><div id="ciTable"></div></section>',
    );
    pipelineOptions();
    el('ciSource').onchange = () => {
      ciDraft.source = el('ciSource').value;
    };
    el('ciEnv').onchange = el('ciStage').onchange = ciTable;
    ciTable();
  }
  function ciTable() {
    const runs = ci.runs.filter(
      (r) =>
        (!el('ciEnv').value || el('ciEnv').value === r.environment) &&
        (!el('ciStage').value || el('ciStage').value === r.stage),
    );
    const completed = runs.filter((r) => r.finished);
    const metric = (label, value) =>
      '<article><small>' + label + '</small><strong>' + value + '</strong></article>';
    el('ciTable').innerHTML = runs.length
      ? '<div class="grid">' +
        metric('Attempts', runs.length) +
        metric('Passed', completed.filter((r) => r.status === 'success').length) +
        metric('Failed', completed.filter((r) => ['failure', 'timed_out'].includes(r.status)).length) +
        metric('In progress', runs.length - completed.length) +
        '</div>' +
        table(
          ['Environment', 'Stage', 'Result', 'Trivy', 'PR / SHA', 'Elapsed', 'Updated · UTC', 'Run'],
          runs.map(
            (r, i) =>
              '<tr><td>' +
              e(r.environment) +
              '</td><td>' +
              e(r.stage) +
              '</td><td>' +
              tag(r.status) +
              '</td><td>' +
              scanReport(r) +
              '</td><td>' +
              (r.pr ? github(ci.repository.repo, '/pull/' + r.pr, '#' + r.pr) : '') +
              e(r.revision.slice(0, 8)) +
              '</td><td>' +
              e(r.finished ? r.duration + 's' : '—') +
              '</td><td>' +
              e(r.updated) +
              '</td><td>' +
              github(ci.repository.repo, '/actions/runs/' + r.run_id, '#' + r.run_id + ' / ' + r.attempt) +
              '</td></tr>',
          ),
        ) +
        '<small>Latest 100 reported attempts · elapsed includes queue time</small><div id="ciUrl"></div>'
      : '<p>No matching runs reported.</p>';
  }
  async function reviewCI() {
    const source = el('ciSource').value;
    const pipeline = JSON.stringify(ciDraft.pipeline);
    review = { ...(await read('preview_pipeline', { source, pipeline })), source, pipeline };
    header('Review · ' + review.root, btn('gitops', '← Reports'));
    const paths = Object.keys(review.files).sort();
    show(
      '<section><header><h3>Pipeline v' +
        e(review.version) +
        ' · ' +
        paths.length +
        ' files</h3>' +
        tag(review.example ? 'Example only' : 'Saved environment') +
        '</header><p>Terraform validation' +
        (ciDraft.pipeline.gate ? ' · Trivy ' + e(ciDraft.pipeline.gate) : '') +
        ' · Post-merge ' +
        e(ciDraft.pipeline.post_merge) +
        ' · Release ' +
        e(ciDraft.pipeline.release) +
        ' · No cloud apply</p>' +
        pick(
          'ciPath',
          'File',
          paths.map((p) => [p, p]),
          paths.find((p) => p.endsWith('-pre-merge.yml')),
        ) +
        '<pre id="ciCode"></pre><footer><small>' +
        e(ci.repository?.repo || 'Preview') +
        ' · ' +
        e(review.digest.slice(0, 12)) +
        '</small>' +
        (!review.example && ci.repository?.connected ? btn('publishCI', 'Open draft PR', 'primary') : '') +
        '</footer></section>',
    );
    const file = () => {
      el('ciCode').textContent = review.files[el('ciPath').value];
    };
    el('ciPath').onchange = file;
    file();
  }
  const actions = {
    gitops: () => gitops(true),
    savePipeline: async () => {
      await write('save_pipeline_defaults', {
        pipeline: JSON.stringify(ciDraft.pipeline),
        revision: ciDraft.revision,
      });
      const source = ciDraft.source;
      await gitops();
      if ([...el('ciSource').options].some((o) => o.value === source)) {
        ciDraft.source = source;
        el('ciSource').value = source;
      }
      status('Project defaults saved · revision ' + ci.registry.revision);
    },
    reviewCI,
    externalLink: (url) => xgpu.openLink(url),
    syncCI: async () => {
      await write('sync_pipeline', {});
      await gitops();
    },
    publishCI: async () => {
      await write('publish_pipeline', { source: review.source, digest: review.digest, pipeline: review.pipeline });
      await gitops();
    },

    startDraft: async (v) => {
      if (ctx.aggregate) return;
      if (mode !== 'create') await wizard();
      await actions.template(v);
      const old = registry.drafts[source.id];
      draftVersion = old?.revision || 0;
      draft.name = old?.name || '';
      draft.location = 'Select region';
      draft.design = old ? structuredClone(old.design) : defaultDesign(draft);
      draft.count = old?.pools[0].count || 1;
      draft.consumer = old?.pools[0].consumer || 'core';
      draft.extra_pools = (old?.pools || []).slice(1).map((p) => ({ ...p, sku: '' }));
      draft.control_plane_count = old?.planes ?? draft.control_plane_count;
      offline = true;
      types = [];
      part = 'network';
      step = 1.5;
      designPage();
    },
    saveDraft: async () => {
      readInspector();
      if (draft.name && !/^[a-z][a-z0-9-]{0,47}$/.test(draft.name))
        throw Error('Use a lowercase draft name with up to 48 letters, digits or hyphens.');
      const payload = draftPayload();
      await write('save_design_draft', payload);
      registry = await read('list_workloads');
      draftVersion = registry.drafts[source.id].revision;
      status('Project draft saved · revision ' + draftVersion);
    },
    setup: async () => {
      readInspector();
      offline = false;
      step = 0;
      view = 'diagram';
      renderWizard();
    },
    designer: () => {
      collect();
      draft.design ??= defaultDesign(draft);
      part = 'network';
      step = 1.5;
      designPage();
    },
    editDesign: async () => {
      await wizard(true);
      actions.designer();
    },
    part: (id) => {
      readInspector();
      part = id;
      designPage();
    },
    addPool: () => {
      readInspector();
      const slot = [1, 2, 3, 4, 5].find((i) => !draft.extra_pools?.some((p) => p.slot === i));
      if (!slot) return;
      (draft.extra_pools ??= []).push({ slot, sku: draft.sku, count: 1, consumer: 'core' });
      draft.extra_pools.sort((a, b) => a.slot - b.slot);
      part = 'pool' + slot;
      draft.design.layout = {};
      designPage();
      el('poolSize').scrollIntoView({ block: 'nearest' });
    },
    deletePool: () => {
      if (draft.design.skip_collector)
        draft.design.skip_collector = draft.design.skip_collector.filter((v) => v !== selectedPool().slot);
      draft.extra_pools = draft.extra_pools.filter((p) => 'pool' + p.slot !== part);
      draft.design.layout = {};
      part = 'worker';
      designPage();
    },
    resetLayout: () => {
      draft.design.layout = {};
      designPage();
    },
    dependency: dependencies,
    dependencies: async () => {
      readInspector();
      if (offline) dependencyGraph = await read('draft_graph', draftPayload());
      else await generated();
      dependencies();
    },
    designCode: async () => {
      readInspector();
      if (!offline) await generated();
      if (!source.files) source.files = (await read('list_templates', { template: source.id })).files;
      show(
        '<header><h3>Terraform · ' +
          e(source.id) +
          '</h3>' +
          btn('resumeDesign', '← Diagram') +
          '</header>' +
          (offline ? '' : codePreview()) +
          Object.entries(source.files)
            .filter(([k]) => k.endsWith('.tf'))
            .map(
              ([name, value]) => '<details><summary>' + e(name) + '</summary><pre>' + e(value) + '</pre></details>',
            )
            .join(''),
      );
    },
    resumeDesign: designPage,
    host: nodeView,
    closePanel: () => {
      el('nodePanel').innerHTML = '';
      document.querySelectorAll('.fleet button').forEach((b) => b.classList.remove('active'));
    },
    nodeRun: (action) => {
      if (!scopedHosts().includes(chosenHost)) throw Error('Select the node again.');
      return launch(action, { node_uid: chosenHost.external_uid });
    },
    release: () =>
      panel(
        'Release ' + chosenHost.name,
        '<p>Stop all workloads and agents before releasing this worker. Change its destination in Designer before reconciling the cluster.</p>' +
          btn('releaseConfirmed', 'Workloads stopped · release', 'danger'),
      ),
    releaseConfirmed: async () => {
      if (!scopedHosts().includes(chosenHost)) throw Error('Refresh the worker.');
      await write('release_worker', {
        external_uid: chosenHost.external_uid,
        resource_version: chosenHost.resource_version,
        drained: true,
      });
      await load();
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
    scale: (v = 0) => {
      const d = current().d,
        all = workerPools(d),
        pool = all.find((p) => p.slot === Number(v)) || all[0];
      const max = 200 - all.reduce((n, p) => (p.slot === pool.slot ? n : n + p.count), d.control_plane_count);
      panel(
        'Scale worker pool',
        pick(
          'scalePool',
          'Pool',
          all.map((p) => [p.slot, poolName(p.slot) + ' · ' + p.sku + ' · ' + destination(p.consumer)]),
          pool.slot,
        ) +
          input('workerCount', 'Workers', pool.count, 'type="number" required min="1" step="1" max="' + max + '"') +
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
      draft = structuredClone(d);
      const slot = Number(el('scalePool').value);
      (slot ? draft.extra_pools.find((p) => p.slot === slot) : draft).count = Number(el('workerCount').value);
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
      offline = false;
      source = templates[v];
      Object.assign(draft, {
        design: undefined,
        extra_pools: [],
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
      offline = false;
      source = sources[v];
      Object.assign(draft, {
        design: undefined,
        extra_pools: [],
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
      if (step === 1.5) readInspector();
      else collect();
      if (draft.design) await generated();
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
            (!source.repo &&
            workerPools(draft).some((p) => p.consumer === 'core' && types.find((x) => x.sku === p.sku)?.gpu_count)
              ? config.tower && config.worker_image_ready
                ? ' · One Tower agent per training GPU worker.'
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
    snapshots: checkpoints,
    checkpoint: () => launch('destroy', { checkpoint: 'save' }),
    restoreFull: (snapshot_run) => launch('plan', { checkpoint: 'restore', snapshot_run }),
    restoreFast: (snapshot_run) => launch('plan', { checkpoint: 'fast', snapshot_run }),
    destroy: (stack) => {
      const r = current().d.terraform?.find((x) => x.stack === stack);
      return launch('destroy', r ? { stack: r.stack, ...(r.recovery ? { recovery: r.recovery } : {}) } : {});
    },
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
    syncPool,
    comparePool,
    applyOffer,
    limits,
    connect: async (i) => {
      const profile = el('catalogLocation' + i).value;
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
    if (k === 'scalePool') actions.scale(ev.target.value);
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
