'use strict';
const $ = id => document.getElementById(id);
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const size = value => value == null ? '—' : value + ' GiB';
const duration = secs => secs < 60 ? Math.floor(secs) + 's' :
  Math.floor(secs/60) + 'm ' + Math.floor(secs%60) + 's';
let paused, busy = false, sequence = 0;

function card(title, value, unit, info, history, max, color) {
  const box = el('div', undefined, 'card');
  const row = el('div', undefined, 'row');
  row.append(el('b', value == null ? '—' : value + unit));
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 100 36');
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.setAttribute('aria-hidden', 'true');
  const line = document.createElementNS(svg.namespaceURI, 'polyline');
  line.setAttribute('points', history.map((v,i) => [i*100/Math.max(1,history.length-1),34-32*v/max].join(',')).join(' '));
  line.setAttribute('stroke', color);
  line.setAttribute('stroke-width','2.5');
  line.setAttribute('stroke-linejoin','round');
  line.setAttribute('fill','none');
  if (history.length > 1 && !history.includes(null)) svg.append(line);
  row.append(svg);
  box.append(el('span', title), row, el('small', info));
  return box;
}

function renderMetrics(m) {
  if (!m.at) return;
  const series = i => m.history.map(row => row[i]);
  $('cards').replaceChildren(
    card('CPU', m.cpu, '%', m.cores + ' cores · load ' + m.load, series(0),100,'#158161'),
    card('GPU', m.gpu, '%', 'Device utilization', series(1),100,'#4872cd'),
    card('Memory', m.ram, '', 'of ' + size(m.total) + ' · estimated', series(2),m.total || 1,'#7754b6'),
    card('Swap', m.swap, '', 'GiB on disk', series(3),Math.max(1,...series(3))*1.2,'#ac7333')
  );
  $('meta').replaceChildren(...['Memory pressure · ' + m.pressure, 'System · ' + size(m.system) + ' free',
    'Queue volume · ' + size(m.disk) + ' free'].map(v=>el('span',v)));
  $('processes').replaceChildren(...m.processes.map(p => {
    const row = el('tr'), name = el('td', p.name);
    if (p.count > 1) name.append(el('small','×' + p.count));
    row.append(name,el('td',p.cpu+'%'),el('td', p.mb < 1024 ? p.mb+'M' : (p.mb/1024).toFixed(1)+'G'));
    return row;
  }));
  $('helpers').replaceChildren(...m.helpers.map(p => {
    const item = el('div',undefined,'helper');
    item.append(el('span',p.name + (p.adopted?' · parent PID 1':'')),el('b',p.count + ' · ' + p.quiet + ' quiet'));
    return item;
  }));
}

function jobRow(j, now, metrics, next) {
  const row = el('div',undefined,'job'), text = el('div');
  const when = j.ended ? new Date(j.ended*1000).toLocaleString([], {month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}) :
    j.started ? 'Running' : j.status === 'held' ? 'On hold' : 'Waiting';
  text.append(el('b', j.project + ' · ' + j.label), el('small', j.agent + ' · ' + when +
    ' · ' + duration((j.ended || now) - (j.started || j.submitted))));
  if (j.reason && (j.started || j === next)) text.append(el('p',j.reason));
  if (j.started_under_warning) text.append(el('p','Started during a memory warning after 10s of stable readings.'));
  if (j.started && !j.ended) {
    const p = metrics.active?.find(item => item.name === j.project + ' · ' + j.agent);
    if (p) text.append(el('p', p.cpu + '% CPU · ' + p.mb + ' MiB RSS · ' + p.count + ' processes'));
  }
  row.append(text);
  const controls = el('div',undefined,'controls');
  function add(action, label) {
    const btn = el('button', label, action === 'cancel' ? 'danger' : '');
    btn.onclick = () => control(action, j);
    controls.append(btn);
  }
  if (j.ended || j.status === 'stopping') {
    controls.append(el('span', j.status + (j.status === 'failed'?' · exit '+j.code:''),
      j.status === 'succeeded'?'tag':'tag bad'));
  } else {
    if (j.status === 'queued') { add('first', 'Run next'); add('hold','Hold'); }
    if (j.status === 'held') add('release','Release');
    add('cancel','Cancel');
  }
  row.append(controls);
  return row;
}

function render({paused: isPaused, jobs, now, metrics}) {
  paused = isPaused;
  const running = jobs.filter(j => j.started && !j.ended);
  const waiting = jobs.filter(j => !j.started && !j.ended);
  const history = jobs.filter(j => j.ended).slice(0,10);
  // Only the waiting runner has the live admission decision and its sample history.
  const next = !paused && !running.length && waiting.find(j => j.status === 'queued');
  const blockers = !paused && !running.length && !next ? metrics.blockers || [] : [];
  $('pause').disabled = false;
  $('pause').textContent = paused ? 'Resume queue' : 'Pause queue';
  $('summary').textContent = paused ? 'Paused · Active builds can finish.' :
    running.length ? 'One build running · ' + waiting.length + ' waiting' :
    next ? (next.reason ? 'New builds deferred' : 'Checking the next build') :
    waiting.length ? 'All waiting builds are on hold' :
    blockers.length ? 'Host checks pending' : 'Ready for the next build';
  $('capacity').textContent = running.length + ' / 1';
  $('count').textContent = waiting.length;
  const empty = el('div',undefined,'empty');
  empty.append(el('strong',paused ? 'Queue paused' : 'No active build'),
    el('p',paused ? 'Resume to allow new starts.' : 'Submit from a terminal with mbq run --label "Build" -- <command>'));
  for (const [id, rows, blank] of [['current',running,empty],['waiting',waiting,el('p','No builds waiting.','empty')],
    ['history',history,el('p','Completed builds will appear here.','empty')]]) {
    $(id).replaceChildren(...(rows.length ? rows.map(j => jobRow(j,now,metrics,next)) : [blank]));
  }
  renderMetrics(metrics);
  const stale = metrics.at && now-metrics.at > 30;
  $('live').textContent = stale ? 'Stale metrics' : metrics.at ? 'Live · '+new Date(metrics.at*1000).toLocaleTimeString() : 'Sampling…';
  $('live').className = stale ? 'bad' : '';
  $('notice').hidden = !blockers.length;
  $('notice').textContent = blockers.map(reason => reason === 'Memory pressure warning' ?
    'Memory warning. The next build needs 10s of stable CPU, memory and swap readings.' : reason).join(' · ');
}

async function refresh() {
  if (busy) return;
  const id = ++sequence;
  try {
    const res = await fetch('/api', {signal: AbortSignal.timeout(8000)});
    if (!res.ok) throw Error();
    const data = await res.json();
    if (id === sequence) render(data);
  } catch {
    if (id !== sequence) return;
    $('live').className = 'bad';
    $('live').textContent = 'Disconnected';
    $('pause').disabled = true;
    $('notice').hidden = false;
    $('notice').textContent = 'Showing the last response. Reconnecting…';
  }
}
async function control(action, job) {
  if (busy || (action === 'cancel' && !confirm('Cancel ' + job.project + ' · ' + job.label + '?'))) return;
  busy = true;
  ++sequence;
  try {
    const res = await fetch('/control', {method:'POST',headers:{'Content-Type':'application/json','X-Queue-Control':'1'},
      body:JSON.stringify({action, id:job?.id || ''}),signal:AbortSignal.timeout(8000)});
    if (!res.ok) throw Error();
  } catch { alert('Could not confirm the change. Check the latest queue state.'); }
  finally { busy = false; refresh(); }
}
$('pause').onclick = () => control(paused ? 'resume' : 'pause');
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 2500);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
