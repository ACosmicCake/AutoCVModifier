// Entry point: shared state, navigation, and keeping the screens up to date with background work.
import { $, $$, actions, api, dialog, fail, html, plural, store, toast } from './ui.js';
import { renderJobs, showJob, updateJobs } from './jobs.js';
import { renderMe, updateMe } from './me.js';
import { renderToday } from './today.js';

export const state = {
    jobs: [], following: 0, baseCv: null, missing: [], providers: {}, profile: {},
    activity: { tasks: [], applications: [], worker: { awaiting_review: [] }, autopilot: { enabled: false, searches: [] } },
};

export const STAGES = {
    saved: 'Saved', cv_ready: 'CV ready', review: 'To review', applied: 'Applied',
    interview: 'Interview', offer: 'Offer', rejected: 'Rejected',
};
export const jobById = (id) => state.jobs.find((job) => job.id === Number(id));
export const go = (hash) => { location.hash = hash; };

// --- Navigation ---------------------------------------------------------------------------
export const route = () => {
    const [path, query] = location.hash.replace(/^#\/?/, '').split('?');
    const [screen, ...rest] = path.split('/');
    return { screen: ['today', 'jobs', 'me'].includes(screen) ? screen : 'today', rest, stage: new URLSearchParams(query).get('stage') };
};

// A screen with unsaved edits registers a guard, asked before leaving it.
let leaveGuard = null;
let currentHash = location.hash;
export const guardLeaving = (guard) => { leaveGuard = guard; };

async function navigate() {
    if (location.hash === currentHash) return;
    const target = location.hash;
    if (leaveGuard) {
        history.replaceState(null, '', currentHash || '#/today');
        if (!(await leaveGuard())) return;
        leaveGuard = null;
        history.pushState(null, '', target);
    }
    currentHash = location.hash;
    render();
}

function render() {
    const { screen, rest, stage } = route();
    document.body.dataset.screen = screen;
    $$('[data-nav]').forEach((link) => {
        if (link.dataset.nav === screen) link.setAttribute('aria-current', 'page');
        else link.removeAttribute('aria-current');
    });
    if (screen === 'jobs') showJob(rest[0], rest[1], stage);
    else if (screen === 'me') renderMe(rest[0]);
    else renderToday();
}

function updateBadge() {
    const waiting = state.jobs.filter((job) => job.stage === 'review').length;
    $('#today-count').textContent = waiting || '';
    document.title = waiting ? `(${waiting}) CV Tailor` : 'CV Tailor';
}

// --- Data ---------------------------------------------------------------------------------
export async function refresh() {
    const data = await api('/api/workspace');
    Object.assign(state, { jobs: data.jobs, baseCv: data.base_cv, missing: data.missing, providers: data.providers, following: data.following });
    updateBadge();
    if (route().screen === 'jobs') updateJobs();
    else if (route().screen === 'today') renderToday();
    else updateMe();
}

const active = (application) => ['queued', 'running', 'needs_attention', 'ready_for_review'].includes(application.status);
export const working = () => state.activity.tasks.some((t) => t.status === 'running') || state.activity.applications.some(active) ||
    (state.activity.autopilot.enabled && new Date(state.activity.autopilot.next_run_at) - Date.now() < 60e3); // about to start

let lastActivity = null;
let pollTimer;

/** Announces what finished since the last look. */
function announce(before, after) {
    for (const task of after.tasks) {
        const old = before.tasks.find((t) => t.id === task.id);
        if (task.status === 'running' || (old && old.status !== 'running')) continue;
        if (task.status === 'cancelled') toast(`Stopped: ${task.label}`);
        else if (task.kind === 'find' && task.status === 'done') {
            const found = task.result.jobs.length;
            const skipped = task.result.skipped_by_rules;
            toast((found ? `Saved ${plural(found, 'new job')}.` : 'No new jobs this time.') +
                (skipped ? ` ${plural(skipped, 'job')} skipped by your rules.` : ''),
                  { type: found ? 'success' : 'info', href: found && '#/jobs', link: 'See them' });
        } else if (task.kind === 'companies' && task.status === 'done') {
            const { found } = task.result;
            toast(found ? `Found ${plural(found, 'company', 'companies')} with a careers page the app can search.` : 'No new companies found.', { type: 'success', href: found && '#/me/companies', link: 'Choose' });
        } else if (task.kind === 'autopilot' && task.status === 'done') {
            toast(`Autopilot: ${task.result.message}`, { type: 'success', href: '#/today', link: 'Today' });
        } else if (task.status === 'failed') toast(task.message, { type: 'error' });
        else {
            const done = task.items.filter((i) => i.status === 'done');
            const failed = task.items.length - done.length;
            const cvs = done.filter((i) => i.message === 'CV ready');
            if (cvs.length) toast(cvs.length === 1 ? `CV ready for ${cvs[0].title}` : `${cvs.length} CVs ready`,
                                  { type: 'success', href: cvs.length === 1 ? `#/jobs/${cvs[0].job_id}/cv` : '#/jobs' });
            if (failed) toast(`${plural(failed, 'job')} didn't work: ${task.message}`, { type: 'error' });
        }
    }
    for (const application of after.applications) {
        const old = before.applications.find((a) => a.id === application.id);
        if (!old || old.status === application.status) continue;
        const href = application.job_id && `#/jobs/${application.job_id}/application`;
        const title = application.job_title || 'Application';
        if (application.status === 'needs_attention') toast(`${title} needs you`, { href, link: 'Open' });
        if (application.status === 'ready_for_review') toast(`${title} is filled in and ready to check`, { type: 'success', href, link: 'Check it' });
        if (application.status === 'submitted') toast(`Application sent: ${title}`, { type: 'success', href });
        if (application.status === 'failed') toast(`${title}: ${application.message}`, { type: 'error', href });
    }
}

export async function poll() {
    clearTimeout(pollTimer);
    try {
        const before = state.activity;
        const after = await api('/api/activity');
        const signature = JSON.stringify([after.tasks, after.applications, after.autopilot]);
        const changed = lastActivity !== null && signature !== lastActivity;
        if (lastActivity !== null) announce(before, after);
        state.activity = after;
        lastActivity = signature;
        if (changed) await refresh();
        $('#offline').hidden = true;
    } catch {
        $('#offline').hidden = false;
    }
    clearTimeout(pollTimer);
    pollTimer = setTimeout(poll, document.hidden ? 15000 : working() ? 1500 : 8000);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

/** Sends profile changes one at a time, so quick edits can't overwrite each other. */
let saving = Promise.resolve();
export function saveProfile(changes) {
    const request = saving.then(async () => {
        const data = await api('/api/profile', { method: 'PATCH', json: changes });
        state.profile = data.profile;
        state.missing = data.missing;
    });
    saving = request.catch(() => {});
    return request;
}

// --- Work that can start from anywhere ----------------------------------------------------------
export async function tailor(jobIds, thenApply = false) {
    if (!state.baseCv) {
        toast('Add your CV first, so there is something to tailor.');
        go('#/me/cv');
        return;
    }
    if (thenApply && needsDetails()) return;
    await api('/api/tasks/tailor', { method: 'POST', json: { job_ids: jobIds, then_apply: thenApply } });
    await Promise.all([poll(), refresh()]);
}

/** Sends the user to fill in missing details. Returns true if any are missing. */
export function needsDetails() {
    if (!state.missing.length) return false;
    toast(`Forms need your ${state.missing.map((m) => m.replace(/_/g, ' ')).join(', ')}. Add them, then apply.`);
    go('#/me/details');
    return true;
}

export async function apply(jobId) {
    if (needsDetails()) return;
    await api('/api/apply', { method: 'POST', json: { job_id: Number(jobId), auto_submit: state.profile.auto_submit, model: state.profile.model } });
    await Promise.all([poll(), refresh()]);
}

actions['cancel-task'] = async (el) => {
    el.disabled = true;
    await api(`/api/tasks/${el.dataset.id}/cancel`, { method: 'POST' });
    await poll();
};

const SITES = { company: 'Company websites', linkedin: 'LinkedIn', indeed: 'Indeed', glassdoor: 'Glassdoor', zip_recruiter: 'ZipRecruiter', google: 'Google' };

/** The form for a job search, used for one-off searches and for autopilot's. */
export function searchForm(last) {
    const option = (name, value, label) => html`<option value="${value}" ${last[name] === value && 'selected'}>${label}</option>`;
    return html`
            <label class="field">Job title or keywords<input name="search_term" value="${last.search_term}" placeholder="policy analyst" autofocus><span class="hint">On company websites, separate titles with commas: policy analyst, researcher</span></label>
            <label class="field">Location<input name="location" value="${last.location}" placeholder="New York, NY"></label>
            <div class="grid2">
                <label class="field">New jobs to save<input name="results_wanted" type="number" min="1" max="100" value="${last.results_wanted}"></label>
                <label class="field">Posted<select name="hours_old">${[['', 'Any time'], ['24', 'Last 24 hours'], ['72', 'Last 3 days'], ['168', 'Last week'], ['720', 'Last month']]
                    .map(([v, l]) => option('hours_old', v, l))}</select></label>
                <label class="field">Job type<select name="job_type">${[['', 'Any'], ['fulltime', 'Full-time'], ['parttime', 'Part-time'], ['contract', 'Contract'], ['internship', 'Internship']]
                    .map(([v, l]) => option('job_type', v, l))}</select></label>
            </div>
            <fieldset class="checks"><legend>Sites</legend>${Object.entries(SITES).map(([value, label]) => html`
                <label><input type="checkbox" name="site_names" value="${value}" ${last.site_names?.includes(value) && 'checked'}> ${label}${value === 'company' && html` <span class="muted">(${state.following ? `${state.following} followed` : 'none followed yet'})</span>`}</label>`)}</fieldset>
            <fieldset class="checks"><legend>Only show</legend>
                <label><input type="checkbox" name="is_remote" value="true" ${last.is_remote && 'checked'}> Remote</label>
                <label><input type="checkbox" name="easy_apply" value="true" ${last.easy_apply && 'checked'}> Easy Apply</label></fieldset>`;
}
export const newSearch = () => ({ site_names: [...(state.following ? ['company'] : []), 'linkedin', 'indeed'], results_wanted: '10' });
export const readSearch = (data) => ({ ...Object.fromEntries(data), site_names: data.getAll('site_names') });

actions['find-jobs'] = () => dialog({
        title: 'Find jobs',
        ok: 'Search',
        body: searchForm(store.get('search', newSearch())),
        async onSubmit(data) {
            const search = readSearch(data);
            await api('/api/tasks/find-jobs', { method: 'POST', json: search });
            store.set('search', search);
            toast('Searching. You can keep working; new jobs appear in your list.');
            await poll();
            if (route().screen === 'today') renderToday();
        },
    });

actions['run-autopilot'] = async () => { await api('/api/autopilot/run', { method: 'POST' }); await poll(); };

actions['paste-job'] = async () => {
    const read = await dialog({
        title: 'Paste a job',
        ok: 'Continue',
        body: html`<p class="muted">Paste the link to a job, or its full description.</p>
            <label class="field">Link or description<textarea name="text" rows="9" autofocus></textarea></label>`,
        async onSubmit(data, form) {
            const text = data.get('text').trim();
            if (!text) throw new Error('Paste a link or a description first.');
            const isLink = /^https?:\/\/\S+$/i.test(text);
            const button = $('[type=submit]', form);
            button.textContent = 'Reading…';
            try {
                return (await api('/api/jobs/read', { method: 'POST', json: isLink ? { url: text } : { text } })).job;
            } finally {
                button.textContent = 'Continue';
            }
        },
    });
    if (!read) return;
    const saved = await dialog({
        title: 'Check the details',
        ok: 'Save job',
        body: jobFields(read),
        onSubmit: async (data) => (await api('/api/jobs', { method: 'POST', json: Object.fromEntries(data) })).job,
    });
    if (!saved) return;
    await refresh();
    go(`#/jobs/${saved.id}`);
};

export const jobFields = (job) => html`
    <label class="field">Job title<input name="title" value="${job.title}"></label>
    <div class="grid2"><label class="field">Company<input name="company" value="${job.company}"></label>
    <label class="field">Location<input name="location" value="${job.location}"></label></div>
    <label class="field">Link to the job or application form<input name="url" type="url" value="${job.url}" placeholder="https://"></label>
    <label class="field">Description<textarea name="description" rows="9">${job.description}</textarea></label>`;

// --- Start --------------------------------------------------------------------------------------
async function start() {
    renderJobs();
    try {
        const [, profile] = await Promise.all([refresh(), api('/api/profile')]);
        state.profile = profile.profile;
        await poll();
    } catch (error) {
        fail(error);
    }
    addEventListener('hashchange', navigate);
    if (!location.hash) history.replaceState(null, '', '#/today');
    currentHash = location.hash;
    render();
}
start();
