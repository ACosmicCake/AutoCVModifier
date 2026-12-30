// Today: what needs you, what is running, and what to pick up next.
import { $, html, plural, when } from './ui.js';
import { jobById, state } from './app.js';

const row = ({ title, detail, action, href, act, id, primary }) => html`<li class="row"><div class="grow"><strong>${title}</strong>
    ${detail && html`<span class="muted">${detail}</span>`}</div>
    ${href ? html`<a class="btn ${primary && 'primary'}" href="${href}">${action}</a>`
        : act && html`<button type="button" class="btn ${primary && 'primary'}" data-act="${act}" data-id="${id}">${action}</button>`}</li>`;

const recent = (a) => Date.now() - new Date(String(a.updated_at).replace(' ', 'T')) < 3 * 86400e3;

const section = (title, rows) => rows.length ? html`<section><h2>${title}</h2><ul class="rows">${rows}</ul></section>` : '';

function setupRows() {
    const rows = [];
    if (!state.providers.google && !state.providers.openrouter) {
        rows.push(row({ title: 'Connect an AI model', detail: 'Add GOOGLE_API_KEY or OPENROUTER_API_KEY to the .env file, then restart the app.' }));
    }
    if (!state.baseCv) rows.push(row({ title: 'Add your CV', detail: 'You only do this once. Every tailored CV starts from it.', action: 'Add CV', href: '#/me/cv', primary: true }));
    if (state.missing.length) {
        rows.push(row({ title: 'Fill in your details', detail: `Application forms need your ${state.missing.map((m) => m.replace(/_/g, ' ')).join(', ')}.`,
                        action: 'Add details', href: '#/me/details', primary: Boolean(state.baseCv) }));
    }
    if (!state.jobs.length) rows.push(row({ title: 'Add some jobs', detail: 'Search the job sites, or paste one you found.', action: 'Find jobs', act: 'find-jobs' }));
    return rows;
}

function taskRow(task) {
    const done = task.items.filter((i) => i.status === 'done' || i.status === 'failed').length;
    const detail = task.cancelling ? 'Stopping after the current step'
        : task.items.length > 1 ? `${done} of ${task.items.length} done`
        : task.message || (task.kind === 'find' ? 'This can take a few minutes' : 'Usually under a minute');
    return row({ title: task.label, detail, action: 'Stop', act: !task.cancelling && 'cancel-task', id: task.id });
}

/** One line about autopilot: what it did last and when it looks again. */
function autopilotRow(autopilot) {
    if (autopilot.running) return ''; // shown under Working now
    if (!autopilot.enabled) {
        return row({ title: 'Autopilot is off', detail: 'It can look for jobs on a schedule and apply to the ones that fit you.', action: 'Set up', href: '#/me/autopilot' });
    }
    return row({ title: `Autopilot looks again ${when(autopilot.next_run_at)}`, detail: autopilot.last_result, action: 'Run now', act: 'run-autopilot' });
}

export function renderToday() {
    const { tasks, applications, autopilot } = state.activity;
    const name = (a) => [a.job_title, a.job_company].filter(Boolean).join(', ') || a.url;
    const byStage = (stage) => state.jobs.filter((job) => job.stage === stage);

    // The newest application per job is the one that counts.
    const latest = applications.filter((a, i) => !a.job_id || applications.findIndex((b) => b.job_id === a.job_id) === i);
    const needsYou = latest.filter((a) => ['needs_attention', 'ready_for_review'].includes(a.status)).map((a) => row({
        title: name(a), detail: a.message?.startsWith('Form filled.') ? 'The form is filled in. Nothing has been sent.' : a.message, href: `#/jobs/${a.job_id}/application`,
        action: a.status === 'needs_attention' ? 'Open' : 'Check it', primary: true,
    }));
    const failed = latest.filter((a) => a.status === 'failed' && recent(a) && jobById(a.job_id)?.stage === 'cv_ready').map((a) => row({
        title: name(a), detail: a.message, href: `#/jobs/${a.job_id}/application`, action: 'See why',
    }));
    const running = [
        ...tasks.filter((t) => t.status === 'running').map(taskRow),
        ...latest.filter((a) => ['queued', 'running'].includes(a.status)).map((a) => row({
            title: name(a), detail: a.status === 'queued' ? 'Waiting for its turn' : a.message, href: `#/jobs/${a.job_id}/application`, action: 'Watch',
        })),
    ];
    const next = [];
    const ready = byStage('cv_ready').length;
    const saved = byStage('saved').length;
    const interviews = byStage('interview').length;
    if (!state.following && state.jobs.length) next.push(row({ title: 'Search companies directly', detail: 'Follow employers you like, and the app checks their own careers pages.', action: 'Choose', href: '#/me/companies' }));
    if (interviews) next.push(row({ title: plural(interviews, 'interview'), detail: 'Open one to see the CV and letter you sent.', action: 'Show', href: '#/jobs?stage=interview' }));
    if (ready) next.push(row({ title: `${plural(ready, 'job')} with a CV, not applied yet`, action: 'Show', href: '#/jobs?stage=cv_ready' }));
    if (saved) next.push(row({ title: `${plural(saved, 'saved job')} without a CV`, action: 'Show', href: '#/jobs?stage=saved' }));

    const setup = setupRows();
    const main = $('#simple');
    main.innerHTML = html`<div class="page"><h1>Today</h1>
        ${section('Set up', setup)}${section('Needs you', needsYou)}${section('Working now', running)}
        ${section("Didn't go through", failed)}${!setup.length && section('Autopilot', [autopilotRow(autopilot)].filter(Boolean))}${section('Pick up next', next)}
        ${!setup.length && !needsYou.length && !running.length && !failed.length && !next.length && !autopilot.enabled &&
            html`<p class="muted">You're all caught up. <button type="button" class="link" data-act="find-jobs">Find more jobs</button></p>`}</div>`;
}
