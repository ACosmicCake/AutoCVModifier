// Jobs: the list on the left, and one job with everything that belongs to it on the right.
import { $, $$, actions, api, busy, confirmDialog, copy, date, debounce, dialog, fail, html, plural, store, toast } from './ui.js';
import { STAGES, apply, go, guardLeaving, jobById, jobFields, poll, refresh, state, tailor } from './app.js';
import { cvEditor } from './cv-editor.js';

const filters = { stage: '', text: '', source: '', sort: store.get('sort', 'newest'), found: null };
const selected = new Set();
let current = { id: null, tab: 'description', job: null, signature: '', dirty: false };

// --- List -------------------------------------------------------------------------------------------
export function renderJobs() {
    $('#job-tools').innerHTML = html`
        <input type="search" id="job-search" placeholder="Search jobs" aria-label="Search jobs">
        <select id="job-source" aria-label="Site"></select>
        <select id="job-sort" aria-label="Sort">${[['newest', 'Newest'], ['fit', 'Best fit'], ['title', 'Title'], ['company', 'Company']].map(([v, l]) =>
            html`<option value="${v}" ${filters.sort === v && 'selected'}>${l}</option>`)}</select>`;
    // Titles match as you type; descriptions are searched on the server a moment later.
    const searchDescriptions = debounce(async (text) => {
        const { ids } = await api(`/api/jobs/search?q=${encodeURIComponent(text)}`).catch(() => ({ ids: [] }));
        if (filters.text !== text) return;
        filters.found = new Set(ids);
        renderList();
    }, 250);
    $('#job-search').oninput = (event) => {
        filters.text = event.target.value.trim();
        filters.found = null;
        renderList();
        if (filters.text) searchDescriptions(filters.text);
    };
    $('#job-source').onchange = (event) => { filters.source = event.target.value; renderList(); };
    $('#job-sort').onchange = (event) => { filters.sort = event.target.value; store.set('sort', filters.sort); renderList(); };
    $('#job-list').addEventListener('change', (event) => {
        const id = Number(event.target.value);
        if (event.target.checked) selected.add(id); else selected.delete(id);
        event.target.closest('.job').classList.toggle('picked', event.target.checked);
        renderSelection();
    });
}

function visibleJobs(stage = filters.stage) {
    const text = filters.text.toLowerCase();
    const jobs = state.jobs.filter((job) => (!stage || job.stage === stage) && (!filters.source || job.source === filters.source) &&
        (!text || filters.found?.has(job.id) || `${job.title} ${job.company} ${job.location}`.toLowerCase().includes(text)));
    if (filters.sort === 'newest') return jobs;
    if (filters.sort === 'fit') return jobs.sort((a, b) => (b.fit_score ?? -1) - (a.fit_score ?? -1));
    return jobs.sort((a, b) => (a[filters.sort] || '~').localeCompare(b[filters.sort] || '~'));
}

/** What a job is doing right now, if anything. */
function activityLabel(job) {
    if (job.tailoring) return 'Tailoring';
    return { queued: 'Waiting to fill', running: 'Filling form' }[job.application?.status];
}

const badge = (job) => activityLabel(job)
    ? html`<span class="badge busy"><span class="spin"></span>${activityLabel(job)}</span>`
    : html`<span class="badge ${job.stage}">${STAGES[job.stage]}</span>`;

function renderList() {
    const jobs = visibleJobs();
    const stages = Object.entries(STAGES).filter(([key]) => ['saved', 'cv_ready', 'review', 'applied'].includes(key) || key === filters.stage || visibleJobs(key).length);
    $('#job-stages').innerHTML = html`${[['', 'All'], ...stages].map(([key, label]) => html`
        <button type="button" data-act="filter-stage" data-stage="${key}" aria-pressed="${String(filters.stage === key)}">${label} <span>${visibleJobs(key).length}</span></button>`)}`;

    const sources = [...new Set(state.jobs.map((job) => job.source))].sort();
    $('#job-source').innerHTML = html`<option value="">All sites</option>${sources.map((s) =>
        html`<option value="${s}" ${s === filters.source && 'selected'}>${s.replace(/_/g, ' ')}</option>`)}`;

    const list = $('#job-list');
    const scroll = list.scrollTop;
    list.innerHTML = jobs.length ? html`${jobs.map((job) => html`<li class="job ${selected.has(job.id) && 'picked'} ${job.id === current.id && 'current'}">
            <label class="pick"><input type="checkbox" value="${job.id}" ${selected.has(job.id) && 'checked'} aria-label="Select ${job.title}"></label>
            <a href="#/jobs/${job.id}" ${job.id === current.id && html`aria-current="true"`}><strong>${job.title}</strong>
                <span class="muted">${[job.company, job.location].filter((v) => v && v !== 'N/A').join(' · ') || 'No company yet'}</span>
                <span class="meta">${badge(job)}${job.fit_score !== null && html`<span class="muted">${job.fit_score}% fit</span>`}<span class="muted">${job.applied_at ? `Applied ${date(job.applied_at)}` : date(job.date_scraped)}</span></span></a></li>`)}`
        : html`<li class="empty">${state.jobs.length ? 'No jobs match.' : 'No jobs yet.'}
            <button type="button" class="link" data-act="${state.jobs.length ? 'clear-filters' : 'find-jobs'}">${state.jobs.length ? 'Show all jobs' : 'Find jobs'}</button></li>`;
    list.scrollTop = scroll;
    renderSelection();
}

function renderSelection() {
    for (const id of selected) if (!jobById(id)) selected.delete(id);
    const bar = $('#selection');
    bar.hidden = !selected.size;
    const jobs = visibleJobs();
    const all = jobs.length && jobs.every((job) => selected.has(job.id));
    bar.innerHTML = selected.size ? html`<div class="picked-count">${selected.size} selected
        ${!all && html`<button type="button" class="link" data-act="select-all">Select all ${jobs.length}</button>`}
        <button type="button" class="link" data-act="select-none">Clear</button></div>
        <button type="button" class="btn small" data-act="bulk-tailor">Tailor CVs</button>
        <button type="button" class="btn small" data-act="bulk-apply">Apply</button>
        <button type="button" class="btn small danger-text" data-act="bulk-delete">Delete</button>` : '';
}

actions['filter-stage'] = (el) => { filters.stage = el.dataset.stage; renderList(); $('#job-list').scrollTop = 0; };
actions['clear-filters'] = () => {
    Object.assign(filters, { stage: '', text: '', source: '', found: null });
    $('#job-search').value = '';
    renderList();
};
actions['select-all'] = () => { visibleJobs().forEach((job) => selected.add(job.id)); renderList(); };
actions['select-none'] = () => { selected.clear(); renderList(); };

actions['bulk-tailor'] = async (el) => {
    const ids = [...selected];
    const redo = ids.filter((id) => jobById(id).has_cv).length;
    if (redo && state.baseCv && !(await confirmDialog(`Tailor ${plural(ids.length, 'CV')}?`,
        `${plural(redo, 'job')} already ${redo === 1 ? 'has' : 'have'} a CV. A new version will be added and the old one kept.`, 'Tailor'))) return;
    await busy(el, 'Starting', async () => { await tailor(ids); selected.clear(); });
    renderList();
};
actions['bulk-apply'] = async (el) => {
    const ids = [...selected].filter((id) => ['saved', 'cv_ready'].includes(jobById(id).stage));
    if (!ids.length) { toast("You've already started or finished applying to these."); return; }
    const without = ids.filter((id) => !jobById(id).has_cv).length;
    const text = (without ? `${plural(without, 'job')} will get a tailored CV first. ` : '') + (state.profile.auto_submit
        ? 'Complete forms are sent without your review, because "Submit without asking me" is on.'
        : 'The forms are filled in and then wait for you to check. Nothing is sent yet.');
    if (!(await confirmDialog(`Apply to ${plural(ids.length, 'job')}?`, text, 'Fill in the forms'))) return;
    await busy(el, 'Starting', async () => { await tailor(ids, true); selected.clear(); });
    renderList();
};
actions['bulk-delete'] = () => deleteJobs([...selected]);

async function deleteJobs(ids) {
    const what = ids.length === 1 ? `"${jobById(ids[0]).title}"` : plural(ids.length, 'job');
    if (!(await confirmDialog(`Delete ${what}?`, 'The CVs, letters and answers saved with it are deleted too. This can\'t be undone.', 'Delete', true))) return;
    await api('/api/jobs/delete', { method: 'POST', json: { job_ids: ids } });
    ids.forEach((id) => selected.delete(id));
    if (ids.includes(current.id)) { current.dirty = false; guardLeaving(null); go('#/jobs'); }
    await refresh();
}

// --- One job ------------------------------------------------------------------------------------------
const TABS = { description: 'Description', cv: 'CV', letter: 'Cover letter', application: 'Application' };
const defaultTab = (job) => ({ saved: 'description', cv_ready: 'cv' }[job?.stage] || 'application');
const signatureOf = (id) => JSON.stringify([jobById(id), state.activity.applications.find((a) => a.job_id === Number(id))]);

export async function showJob(id, tab, stage) {
    if (stage) { filters.stage = stage; history.replaceState(null, '', '#/jobs'); }
    const job = id && jobById(id);
    document.body.classList.toggle('job-open', Boolean(job));
    if (!job) {
        current = { id: null, tab: 'description', job: null, signature: '', dirty: false };
        renderList();
        $('#job-detail').innerHTML = html`<div class="blank"><p>${id ? "That job isn't here any more." : 'Pick a job to see its CV, letter and application together.'}</p></div>`;
        return;
    }
    const sameJob = current.id === job.id && current.job;
    current = { id: job.id, tab: TABS[tab] ? tab : defaultTab(job), job: sameJob ? current.job : null, signature: signatureOf(id), dirty: false };
    guardLeaving(null);
    renderList();
    $('.job.current')?.scrollIntoView({ block: 'nearest' });
    if (sameJob) renderDetail();
    await loadJob();
}

async function loadJob() {
    const { id } = current;
    try {
        const { job } = await api(`/api/jobs/${id}/details`);
        if (current.id !== id) return;
        current.job = job;
        renderDetail();
    } catch (error) { fail(error); }
}

/** Called after the job list changes. Reloads the open job only if something about it changed. */
export function updateJobs() {
    renderList();
    if (!current.id) return;
    if (!jobById(current.id)) { showJob(current.id); return; }
    const signature = signatureOf(current.id);
    if (signature === current.signature) return;
    current.signature = signature;
    loadJob();
}

function nextStep(job) {
    const application = job.application;
    const button = (label, act, primary = true) => html`<button type="button" class="btn ${primary && 'primary'}" data-act="${act}">${label}</button>`;
    const waiting = (label) => html`<span class="badge busy"><span class="spin"></span>${label}</span>`;
    if (job.tailoring) return waiting('Tailoring your CV');
    if (['queued', 'running'].includes(application?.status)) return waiting(application.status === 'queued' ? 'Waiting to fill the form' : 'Filling the form');
    if (job.stage === 'saved') return button('Tailor my CV', 'tailor');
    if (job.stage === 'cv_ready') return job.apply_url ? button('Apply', 'apply') : button('Mark as applied', 'mark-applied');
    if (job.stage === 'review' && current.tab !== 'application') return button(application.status === 'needs_attention' ? "See what's needed" : 'Check and submit', 'open-application');
    if (job.stage === 'applied' && current.tab !== 'application') return button('Add an update', 'open-application', false);
    return '';
}

const NOTES = {
    ai_trap: 'This posting has text meant to catch AI tools:', reader_test: 'This posting asks applicants for something unusual:',
    no_ai: 'This employer has a rule about using AI:',
};

function renderDetail() {
    const { job, tab } = current;
    if (!job) return;
    const detail = $('#job-detail');
    const head = html`<header class="detail-head">
        <a class="back" href="#/jobs">&larr; All jobs</a>
        <div class="title-row"><div class="grow"><h1>${job.title}</h1>
            <p class="muted">${[job.company, job.location].filter((v) => v && v !== 'N/A').join(' · ') || 'No company yet'}
            ${job.url && html` · <a href="${job.url}" target="_blank" rel="noopener">View posting</a>`}</p></div>
            <div class="next">${nextStep(job)}
            <details class="menu"><summary class="btn" aria-label="More actions">More</summary><div>
                <button type="button" data-act="edit-job">Edit details</button>
                ${job.has_cv && html`<button type="button" data-act="tailor">Tailor a new CV</button>`}
                <button type="button" data-act="${job.applied ? 'mark-not-applied' : 'mark-applied'}">${job.applied ? 'Mark as not applied' : 'Mark as applied'}</button>
                <button type="button" class="danger-text" data-act="delete-job">Delete job</button></div></details></div></div>
        ${job.fit_reason && html`<p class="fit">${job.fit_score !== null && html`<strong>${job.fit_score}% fit.</strong>`} ${job.fit_reason}</p>`}
        ${job.posting_notes.length > 0 && html`<div class="note">${job.posting_notes.map((n) => html`<p><strong>${NOTES[n.kind]}</strong> “${n.quote}”</p>`)}
            <p>The AI ignores this. ${job.posting_notes.some((n) => n.kind !== 'ai_trap') ? 'Decide yourself whether to do what it asks before you send anything.' : ''} This application always waits for you.</p></div>`}
        ${job.rule_violation && ['saved', 'cv_ready'].includes(job.stage) && html`<p class="note">Your job rules skip this one: ${job.rule_violation}. <a href="#/me/rules">Change rules</a></p>`}
        <nav class="tabs" aria-label="Job">${Object.entries(TABS).map(([key, label]) =>
            html`<a href="#/jobs/${job.id}/${key}" ${key === tab && html`aria-current="page"`}>${label}</a>`)}</nav></header>`;

    // Never replace something the user is in the middle of editing.
    const typing = $('#tab')?.contains(document.activeElement) && /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
    const sameView = $('#tab')?.dataset.view === `${job.id}/${tab}`;
    if (sameView && (current.dirty || typing || $('#cv-form'))) {
        $('.detail-head', detail).outerHTML = head;
        return;
    }
    const open = sameView ? $$('details[data-key][open]', $('#tab')).map((el) => el.dataset.key) : [];
    const scroll = sameView ? detail.scrollTop : 0;
    detail.innerHTML = html`${head}<div id="tab" data-view="${job.id}/${tab}"></div>`;
    ({ description: descriptionTab, cv: cvTab, letter: letterTab, application: applicationTab })[tab]($('#tab'), job);
    open.forEach((key) => $(`details[data-key="${key}"]`, detail)?.setAttribute('open', ''));
    detail.scrollTop = scroll;
}
document.addEventListener('click', (event) => {
    $$('details.menu[open]').forEach((menu) => { if (!menu.contains(event.target) || event.target.closest('.menu > div')) menu.open = false; });
});

const run = (el, label, work) => busy(el, label, work);
actions.tailor = (el) => run(el, 'Starting', () => tailor([current.id]));
actions.apply = (el) => run(el, 'Starting', async () => { await apply(current.id); if (jobById(current.id)?.application) go(`#/jobs/${current.id}/application`); });
actions['open-application'] = () => go(`#/jobs/${current.id}/application`);
actions['delete-job'] = () => deleteJobs([current.id]);
const update = async (changes) => {
    const { job } = await api(`/api/jobs/${current.id}`, { method: 'PATCH', json: changes });
    current.job = job;
    await refresh();
    renderDetail();
};
actions['mark-applied'] = async (el) => { await run(el, 'Saving', () => update({ applied: true })); go(`#/jobs/${current.id}/application`); };
actions['mark-not-applied'] = (el) => run(el, 'Saving', () => update({ applied: false }));
actions['edit-job'] = () => dialog({
    title: 'Edit details', ok: 'Save', body: jobFields(current.job),
    onSubmit: (data) => update(Object.fromEntries(data)),
});

// --- Description ---------------------------------------------------------------------------------------
/** Scraped descriptions are lightly formatted Markdown; show the common parts as text. */
const plain = (text) => text.replace(/\\([-.+&*_#()!|])/g, '$1').replace(/\*\*(.+?)\*\*/g, '$1').replace(/^#{1,6}\s+/gm, '').replace(/^\s*[*+]\s+/gm, '• ').replace(/\n{3,}/g, '\n\n').trim();

function descriptionTab(el, job) {
    el.innerHTML = job.description?.trim() ? html`<div class="prose">${plain(job.description)}</div>`
        : html`<p class="muted">This job has no description, so there's nothing to tailor to yet. <button type="button" class="link" data-act="edit-job">Add one</button></p>`;
}

// --- CV ----------------------------------------------------------------------------------------------------
function cvTab(el, job) {
    if (!job.cvs.length) {
        el.innerHTML = job.tailoring ? html`<p class="muted">Writing your CV for this job. It appears here when it's done.</p>`
            : html`<p class="muted">No CV yet. ${state.baseCv ? html`"Tailor my CV" adapts <a href="#/me/cv">${state.baseCv.filename}</a> to this job.`
                : html`<a href="#/me/cv">Add your CV</a> first, then tailor it to this job.`}</p>`;
        return;
    }
    const [newest] = job.cvs;
    el.innerHTML = html`<div class="bar">
            ${job.cvs.length > 1 && html`<select id="cv-version" aria-label="Version">${job.cvs.map((cv, i) =>
                html`<option value="${cv.id}">${i ? `Version ${job.cvs.length - i}` : 'Current version'}${cv.created_at ? `, ${date(cv.created_at)}` : ''}</option>`)}</select>`}
            <button type="button" class="btn" data-act="use-version" hidden>Use this version</button>
            <span class="grow"></span>
            <button type="button" class="btn" data-act="edit-cv">Edit</button>
            <a class="btn" id="cv-download" href="/api/cvs/${newest.id}/pdf?download">Download PDF</a></div>
        ${job.cv_warnings.length > 0 && html`<details class="note" open><summary>Check ${plural(job.cv_warnings.length, 'thing')} that ${job.cv_warnings.length === 1 ? "isn't" : "aren't"} in your own CV</summary>
            <ul>${job.cv_warnings.map((w) => html`<li>${w}</li>`)}</ul></details>`}
        <iframe id="cv-frame" title="CV preview" src="/api/cvs/${newest.id}/pdf#toolbar=0&navpanes=0&view=FitH"></iframe>`;
    $('#cv-version')?.addEventListener('change', (event) => {
        const id = event.target.value;
        $('#cv-frame').src = `/api/cvs/${id}/pdf#toolbar=0&navpanes=0&view=FitH`;
        $('#cv-download').href = `/api/cvs/${id}/pdf?download`;
        $('[data-act=use-version]').hidden = Number(id) === newest.id;
        $('[data-act=edit-cv]').hidden = Number(id) !== newest.id;
    });
}

const saveCv = async (json) => {
    const { job } = await api(`/api/jobs/${current.id}/cv`, { method: 'PUT', json });
    current.job = job;
    setDirty(false);
    current.signature = '';
    $('#tab').dataset.view = '';
    renderDetail();
    toast('CV saved', { type: 'success' });
};
actions['use-version'] = (el) => run(el, 'Saving', () => saveCv({ version: Number($('#cv-version').value) }));

function setDirty(dirty) {
    current.dirty = dirty;
    guardLeaving(dirty ? async () => {
        const leave = await confirmDialog('Leave without saving?', 'Your changes to this CV will be lost.', "Don't save", true);
        if (leave) current.dirty = false;
        return leave;
    } : null);
}
addEventListener('beforeunload', (event) => { if (current.dirty) event.preventDefault(); });

actions['edit-cv'] = () => {
    const cv = structuredClone(current.job.cv);
    const el = $('#tab');
    el.innerHTML = html`<div class="bar sticky"><span class="muted grow">Saving adds a new version. The current one is kept.</span>
        <button type="button" class="btn" data-act="cancel-cv">Cancel</button><button type="button" class="btn primary" data-act="save-cv">Save CV</button></div><div id="cv-form"></div>`;
    cvEditor($('#cv-form'), cv, () => { if (!current.dirty) setDirty(true); });
    actions['save-cv'] = (button) => run(button, 'Saving', () => saveCv({ cv }));
};
actions['cancel-cv'] = async () => {
    if (current.dirty && !(await confirmDialog('Discard your changes?', 'The CV goes back to how it was.', 'Discard', true))) return;
    setDirty(false);
    $('#tab').dataset.view = '';
    renderDetail();
};

// --- Cover letter ----------------------------------------------------------------------------------------------
const NEEDS_CV = html`<p class="muted">This is written from the job's tailored CV, so tailor that first.</p>`;

function letterTab(el, job) {
    if (!job.has_cv && !job.cover_letter) { el.innerHTML = NEEDS_CV; return; }
    el.innerHTML = html`<div class="bar"><span class="muted grow" id="letter-status">${job.cover_letter ? 'Attached when a form asks for a letter' : 'Write your own, or start from a draft'}</span>
            <button type="button" class="btn ${!job.cover_letter && 'primary'}" data-act="write-letter">${job.cover_letter ? 'Rewrite' : 'Write a draft'}</button>
            ${job.cover_letter && html`<button type="button" class="btn" data-act="copy-letter">Copy</button>
            <a class="btn" href="/api/jobs/${job.id}/cover-letter.pdf">Download PDF</a>`}</div>
        <textarea id="letter" rows="22" aria-label="Cover letter" placeholder="Dear hiring team,">${job.cover_letter}</textarea>`;
    const id = job.id;
    const save = async () => {
        const text = $('#letter')?.value ?? job.cover_letter;
        if (current.id !== id || text.trim() === current.job.cover_letter) return;
        try {
            current.job.cover_letter = (await api(`/api/jobs/${id}/cover-letter`, { method: 'PUT', json: { cover_letter: text } })).cover_letter;
            if ($('#letter-status')) $('#letter-status').textContent = 'Saved';
        } catch (error) { fail(error); }
    };
    const soon = debounce(save, 700);
    $('#letter').oninput = () => { $('#letter-status').textContent = 'Saving…'; soon(); };
    $('#letter').onblur = save;
}
actions['copy-letter'] = () => copy($('#letter').value);
actions['write-letter'] = async (el) => {
    if (current.job.cover_letter && !(await confirmDialog('Rewrite this letter?', 'The new draft replaces the letter you have now.', 'Rewrite', true))) return;
    const { id } = current;
    await run(el, 'Writing', async () => {
        const { cover_letter } = await api(`/api/jobs/${id}/cover-letter`, { method: 'POST' });
        if (current.id !== id) { toast(`Letter ready for ${jobById(id)?.title}`, { type: 'success', href: `#/jobs/${id}/letter` }); return; }
        current.job.cover_letter = cover_letter;
        if (current.tab === 'letter') letterTab($('#tab'), current.job);
    });
};

// --- Application ----------------------------------------------------------------------------------------------------
const editable = (f) => ['text', 'textarea', 'number', 'url', 'email', 'tel', 'date', 'select', 'radio', 'combobox'].includes(f.kind);
const needsCheck = (f) => ['missing', 'error'].includes(f.status) || (f.source === 'ai' && f.kind !== 'checkbox');
const label = (f) => (f.label || 'Unlabelled question').replace(/\s*\*\s*$/, '');
const SOURCES = { profile: 'your details', file: 'your files', ai: 'written by AI', rule: 'your settings', you: 'changed by you', prefilled: 'already filled in' };

function applicationTab(el, job) {
    const application = job.application;
    const live = application && ['queued', 'running', 'needs_attention', 'ready_for_review'].includes(application.status);
    el.innerHTML = html`${job.applied && !live ? appliedView(job) : application && application.status !== 'cancelled' ? applicationView(application) : notStarted(job)}
        ${application?.fields.length > 0 && allAnswers(application, live)}${questionsView(job)}`;
    $('#outcome')?.addEventListener('change', (event) => update({ outcome: event.target.value }).then(() => toast('Saved', { type: 'success' })).catch(fail));
    $('#notes')?.addEventListener('change', (event) => api(`/api/jobs/${job.id}`, { method: 'PATCH', json: { notes: event.target.value } })
        .then(() => { job.notes = event.target.value; $('#notes-status').textContent = 'Saved'; }).catch(fail));
    $$('.answer textarea', el).forEach((box) => { box.oninput = () => { box.closest('.answer').querySelector('[data-act=change-answer]').hidden = false; }; });
    $('#question')?.addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); $('[data-act=ask]').click(); } });
    $$('.saved-question textarea', el).forEach((box, i) => {
        box.onchange = () => { job.questions[i].answer = box.value; api(`/api/jobs/${job.id}/questions`, { method: 'PUT', json: { questions: job.questions } }).catch(fail); };
    });
}

const notStarted = (job) => {
    if (!job.has_cv) return html`<p class="muted">Tailor a CV first. Then the app can fill in the application form for you.</p>`;
    if (!job.apply_url) return html`<p class="muted">There's no link to an application form. <button type="button" class="link" data-act="edit-job">Add one</button> to have it filled in, or apply yourself and mark it as applied.</p>`;
    return html`<p>"Apply" opens the employer's form in a Chrome window, uploads your CV and fills in the answers.
        ${state.profile.auto_submit ? html`<strong>Complete forms are sent without asking you.</strong> <a href="#/me/automation">Change this</a>` : "You check everything here before it's sent."}</p>`;
};

const appliedView = (job) => html`<div class="grid2 applied"><label class="field">What happened?<select id="outcome">
        ${[['', 'Waiting to hear back'], ['interview', 'Interview'], ['offer', 'Offer'], ['rejected', 'Rejected']].map(([v, l]) =>
            html`<option value="${v}" ${(job.outcome || '') === v && 'selected'}>${l}</option>`)}</select></label>
        <p class="field">Applied<span class="value">${date(job.applied_at) || 'Date not recorded'}</span></p></div>
    <label class="field">Notes <span class="muted" id="notes-status"></span><textarea id="notes" rows="4" placeholder="Contacts, interview dates, follow-ups">${job.notes}</textarea></label>`;

function applicationView(a) {
    const action = (name, text, cls = '') => html`<button type="button" class="btn ${cls}" data-act="application" data-do="${name}">${text}</button>`;
    const checks = a.fields.filter(needsCheck);
    const buttons = {
        queued: [action('cancel', 'Cancel')],
        running: [action('cancel', 'Stop')],
        needs_attention: [action('continue', 'Continue', 'primary'), action('mark_submitted', 'I sent it myself'), action('cancel', 'Stop')],
        ready_for_review: a.tab_open ? [action('submit', 'Submit application', 'primary'), action('show', 'Show the form'), action('mark_submitted', 'I sent it myself'), action('cancel', 'Discard')]
            : [action('retry', 'Fill it in again', 'primary'), action('mark_submitted', 'I sent it myself'), action('cancel', 'Discard')],
        failed: [action('retry', 'Try again', 'primary'), action('mark_submitted', 'I applied myself')],
    }[a.status] || [];
    const heading = { queued: 'Waiting for its turn', running: 'Filling in the form', needs_attention: 'This needs you',
                      ready_for_review: a.tab_open ? 'Ready for you to check' : 'The form was closed', failed: "This didn't go through" }[a.status] || 'Application';
    // The engine's message is about the browser window; here the same can be done on this page.
    const message = a.status === 'ready_for_review' && a.tab_open && a.message.startsWith('Form filled.')
        ? `Nothing has been sent. ${checks.length ? 'Check the answers below, then submit.' : 'Every answer came from your own details.'}` : a.message;
    return html`<div class="panel ${['needs_attention', 'failed'].includes(a.status) && 'warn'}"><h2>${heading}</h2><p>${message}</p><div class="bar">${buttons}</div></div>
        ${a.status === 'ready_for_review' && a.tab_open && checks.length > 0 && html`<section><h2>Check these first</h2><ul class="answers">${checks.map((f) => answer(f, true))}</ul></section>`}`;
}

const answer = (f, canEdit) => html`<li class="answer ${['missing', 'error'].includes(f.status) && 'missing'}" data-id="${f.id}">
    <div class="q">${label(f)}${f.required && html`<span class="muted"> (required)</span>`}</div>
    ${canEdit && editable(f) ? html`<textarea rows="${Math.min(8, Math.ceil(String(f.value || '').length / 75) || 1)}" aria-label="${label(f)}">${f.value}</textarea>` : html`<div class="value">${f.value || 'Left blank'}</div>`}
    <div class="under"><span class="muted">${f.detail || (f.status === 'missing' ? 'Needs an answer' : SOURCES[f.source] || f.source || '')}${f.confidence === 'low' && f.status === 'filled' && ', not sure about this one'}</span>
        ${canEdit && editable(f) && html`<button type="button" class="btn small primary" data-act="change-answer" hidden>Update the form</button>`}
        ${editable(f) && f.source === 'ai' && html`<button type="button" class="link" data-act="keep-answer">Use this answer next time</button>`}</div></li>`;

function allAnswers(a, live) {
    const hidden = live && a.status === 'ready_for_review' && a.tab_open ? a.fields.filter((f) => !needsCheck(f)) : a.fields;
    return html`${hidden.length > 0 && html`<details data-key="answers" class="more"><summary>${live ? 'Other answers' : 'What was sent'} (${hidden.length})</summary>
            <ul class="answers">${hidden.map((f) => answer(f, live && a.tab_open && a.status === 'ready_for_review'))}</ul></details>`}
        <details data-key="log" class="more"><summary>What the app did</summary><ol class="log">${a.log.map((l) => html`<li><span class="muted">${l.t}</span> ${l.msg}</li>`)}</ol>
            ${a.screenshot && html`<a href="/api/applications/${a.id}/screenshot" target="_blank" rel="noopener">See a picture of the form</a>`}</details>`;
}

actions.application = async (el) => {
    const { id } = current.job.application;
    const what = el.dataset.do;
    if (what === 'cancel' && current.job.application.status !== 'queued' &&
        !(await confirmDialog('Discard this form?', 'Its browser tab closes and the answers in it are lost. Your CV and letter are kept.', 'Discard', true))) return;
    if (what === 'submit') {
        const missing = current.job.application.fields.filter((f) => f.required && ['missing', 'error'].includes(f.status));
        const text = missing.length ? `${plural(missing.length, 'required question')} may still be unanswered: ${label(missing[0])}.` : `Your CV and answers go to ${current.job.company || 'the employer'}.`;
        if (!(await confirmDialog('Send this application?', text, 'Send it'))) return;
    }
    await busy(el, 'Working', async () => {
        await api(`/api/applications/${id}/action`, { method: 'POST', json: { action: what } });
        await Promise.all([poll(), refresh()]);
        current.signature = '';
        updateJobs();
    });
};
actions['change-answer'] = (el) => busy(el, 'Updating', async () => {
    const box = el.closest('.answer');
    await api(`/api/applications/${current.job.application.id}/answer`, { method: 'PUT', json: { field_id: box.dataset.id, value: $('textarea', box).value } });
    el.hidden = true;
    document.activeElement?.blur();
    await poll();
});
actions['keep-answer'] = async (el) => {
    const box = el.closest('.answer');
    const field = current.job.application.fields.find((f) => f.id === box.dataset.id);
    await api('/api/profile/answers', { method: 'POST', json: { question: label(field), answer: $('textarea', box)?.value || field.value } });
    state.profile = (await api('/api/profile')).profile;
    el.outerHTML = html`<span class="muted">Saved to your answers</span>`;
};

// --- Questions the user asks for help with ----------------------------------------------------------------------------
const questionsView = (job) => job.has_cv && html`<section class="questions"><h2>Need an answer to a question?</h2>
    <p class="muted">For forms you fill in yourself, or to prepare for an interview.</p>
    <div class="ask"><input id="question" aria-label="Question" placeholder="Why do you want to work here?"><button type="button" class="btn" data-act="ask">Write an answer</button></div>
    <ul class="answers">${job.questions.map((q, i) => html`<li class="answer saved-question"><div class="q">${q.question}</div>
        <textarea rows="${Math.min(10, Math.ceil(q.answer.length / 75) || 1)}" aria-label="Answer">${q.answer}</textarea>
        <div class="under"><button type="button" class="link" data-act="copy-question" data-i="${i}">Copy</button><button type="button" class="link" data-act="remove-question" data-i="${i}">Remove</button></div></li>`)}</ul></section>`;

actions.ask = async (el) => {
    const question = $('#question').value.trim();
    if (!question) { $('#question').focus(); return; }
    const { id } = current;
    await busy(el, 'Writing', async () => {
        const { questions } = await api(`/api/jobs/${id}/questions`, { method: 'POST', json: { question } });
        if (current.id !== id) return;
        current.job.questions = questions;
        if (current.tab === 'application') { $('#question').blur(); applicationTab($('#tab'), current.job); }
    });
};
actions['copy-question'] = (el) => copy(current.job.questions[el.dataset.i].answer);
actions['remove-question'] = async (el) => {
    const questions = current.job.questions.filter((_, i) => i !== Number(el.dataset.i));
    current.job.questions = (await api(`/api/jobs/${current.id}/questions`, { method: 'PUT', json: { questions } })).questions;
    applicationTab($('#tab'), current.job);
};
