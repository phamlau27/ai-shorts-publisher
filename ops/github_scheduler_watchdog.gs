/**
 * Independent scheduler watchdog for phamlau27/ai-shorts-publisher.
 * Copy into a PRIVATE Google Apps Script project (script.google.com).
 * Set Script property GITHUB_WATCHDOG_TOKEN to a fine-grained GitHub PAT
 * limited to this repository, Actions: Read and write. Never commit a PAT.
 * Run checkConnection() first (read-only), then installWatchdog() once.
 * installWatchdog does not dispatch an upload; future checks can dispatch
 * a bounded batch of already-approved due jobs only after approximately five minutes without a worker run.
 * Run stopWatchdog() to turn off the backup.
 */
const WORKFLOW_API = 'https://api.github.com/repos/phamlau27/ai-shorts-publisher/actions/workflows/cloud-schedule.yml';
const STALE_MS = 4 * 60 * 1000;
function props_() { return PropertiesService.getScriptProperties(); }
function request_(url, method, payload) {
  const token = props_().getProperty('GITHUB_WATCHDOG_TOKEN');
  if (!token) throw new Error('Missing GITHUB_WATCHDOG_TOKEN script property');
  const options = {
    method: method, muteHttpExceptions: true, followRedirects: false,
    headers: { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json' }
  };
  if (payload) { options.contentType = 'application/json'; options.payload = JSON.stringify(payload); }
  const result = UrlFetchApp.fetch(url, options);
  const status = result.getResponseCode();
  if (status < 200 || status >= 300) throw new Error('GitHub API HTTP ' + status);
  return result;
}
function runs_() {
  const response = request_(WORKFLOW_API + '/runs?branch=main&per_page=30', 'get');
  const data = JSON.parse(response.getContentText());
  if (!Array.isArray(data.workflow_runs)) throw new Error('Invalid GitHub run list');
  return data.workflow_runs;
}
function shouldDispatch_(runs, now, last) {
  if (Number.isFinite(last) && now - last < STALE_MS) return false;
  // Skip all pending/running runs of this workflow, including read-only checks.
  if (runs.some(r => r.status !== 'completed')) return false;
  const runtime = runs.filter(r => r.event === 'schedule' || r.event === 'workflow_dispatch');
  if (runtime.some(r => !Number.isFinite(Date.parse(r.created_at)))) return false;
  return !runtime.some(r => now - Date.parse(r.created_at) < STALE_MS);
}
function checkConnection() {
  const workflow = JSON.parse(request_(WORKFLOW_API, 'get').getContentText());
  if (workflow.state !== 'active') throw new Error('Workflow is not active');
  const runs = runs_();
  console.log('READ-ONLY CONNECTION PASS | recent worker runs: ' + runs.length);
}
function watchdogTick() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return;
  try {
    const p = props_();
    if (p.getProperty('WATCHDOG_ENABLED') !== 'true') return;
    const now = Date.now();
    const runs = runs_();
    if (!shouldDispatch_(runs, now, Number(p.getProperty('WATCHDOG_LAST_ATTEMPT') || 'NaN'))) {
      console.log('Worker recent or busy; no fallback dispatch');
      return;
    }
    // Reserve cooldown before POST; a timeout must not immediately retry.
    p.setProperty('WATCHDOG_LAST_ATTEMPT', String(now));
    request_(WORKFLOW_API + '/dispatches', 'post', {ref:'main',inputs:{run_due:'true'}});
    console.log('Primary scheduler dispatch accepted; upload outcome is recorded by GitHub worker');
  } finally { lock.releaseLock(); }
}
function stopWatchdog() {
  props_().setProperty('WATCHDOG_ENABLED', 'false');
  ScriptApp.getProjectTriggers().filter(t => t.getHandlerFunction() === 'watchdogTick')
    .forEach(t => ScriptApp.deleteTrigger(t));
  console.log('Backup watchdog stopped');
}
function installWatchdog() {
  checkConnection();
  stopWatchdog();
  ScriptApp.newTrigger('watchdogTick').timeBased().everyMinutes(5).create();
  props_().setProperty('WATCHDOG_ENABLED','true');
  console.log('Primary scheduler installed. No dispatch during installation.');
}
