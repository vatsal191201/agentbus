'use strict';
const root = document.documentElement;
const theme = document.querySelector('#theme');
try { const saved = localStorage.getItem('agentbus-theme'); if (saved) root.dataset.theme = saved; } catch (_) {}
theme?.addEventListener('click', () => {
  const dark = root.dataset.theme ? root.dataset.theme === 'dark' : !matchMedia('(prefers-color-scheme: light)').matches;
  root.dataset.theme = dark ? 'light' : 'dark';
  theme.setAttribute('aria-label', `Switch to ${dark ? 'dark' : 'light'} theme`);
  try { localStorage.setItem('agentbus-theme', root.dataset.theme); } catch (_) {}
});
const elapsed = (seconds) => `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
let timer;
let source;
let stopped = false;
async function refreshJobs() {
  if (stopped) return;
  try {
    const response = await fetch('/api/status', {cache: 'no-store'});
    if (!response.ok) throw new Error('Session unavailable. Reopen the private URL.');
    const data = await response.json();
    for (const [key, value] of Object.entries(data.counts)) {
      const node = document.querySelector(`[data-count="${key}"]`);
      if (node) node.textContent = String(value).padStart(2, '0');
    }
    let changed = false;
    for (const job of data.jobs) {
      const row = document.querySelector(`[data-job="${job.job_id}"]`);
      if (!row || row.querySelector('.state')?.textContent !== job.status) changed = true;
      const time = row?.querySelector('.elapsed');
      if (time) time.textContent = elapsed(job.elapsed_s);
    }
    for (const [agent, load] of Object.entries(data.load)) {
      const meter = document.querySelector(`[data-load="${agent}"]`);
      if (meter) {
        meter.textContent = `${load.active} / ${load.cap}`;
        const block = meter.closest('.load-block');
        block.querySelectorAll('.ticks span').forEach((tick, i) => tick.classList.toggle('on', i < load.active));
      }
      const queued = document.querySelector(`[data-queued="${agent}"]`);
      if (queued) queued.textContent = `${load.queued} queued`;
    }
    if (changed) {
      const htmlResponse = await fetch('/', {cache: 'no-store'});
      if (!htmlResponse.ok) throw new Error('Refresh unavailable');
      const page = new DOMParser().parseFromString(await htmlResponse.text(), 'text/html');
      const fresh = page.querySelector('#jobs-list');
      if (fresh) document.querySelector('#jobs-list').replaceWith(fresh);
    }
    document.querySelector('#refresh-status').textContent = 'Live updates';
  } catch (error) {
    document.querySelector('#refresh-status').textContent = error.message;
  } finally {
    if (!stopped) timer = setTimeout(refreshJobs, 3000);
  }
}
if (document.body.dataset.view === 'jobs') timer = setTimeout(refreshJobs, 3000);
const log = document.querySelector('#log[data-events]');
if (log) {
  source = new EventSource(log.dataset.events);
  source.addEventListener('update', event => {
    const data = JSON.parse(event.data);
    log.textContent = data.log || 'No output yet.';
    document.querySelector('#elapsed').textContent = elapsed(data.elapsed_s);
    document.querySelectorAll('[data-second]').forEach(tick => tick.classList.toggle('on', data.elapsed_s >= Number(tick.dataset.second)));
    document.querySelector('#job-state').textContent = data.status;
    document.querySelector('#stream-status').textContent = 'Live';
  });
  source.addEventListener('complete', () => {
    source.close();
    document.querySelector('#stream-status').textContent = 'Complete';
    // Fetch the completed answer once, only if this document showed an active job.
    if (document.querySelector('.metadata form')) location.reload();
  });
  source.onerror = () => { document.querySelector('#stream-status').textContent = 'Reconnecting'; };
}
window.addEventListener('pagehide', () => { stopped = true; clearTimeout(timer); source?.close(); });
