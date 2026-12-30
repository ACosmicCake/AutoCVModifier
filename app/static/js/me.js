// Me: your CV, the details forms ask for, saved answers, job rules and automation. Everything saves as you go.
import { $, $$, actions, api, busy, confirmDialog, date, dialog, fail, html, plural, toast, when } from './ui.js';
import { newSearch, poll, readSearch, refresh, route, saveProfile, searchForm, state } from './app.js';

const SECTIONS = { cv: 'Your CV', details: 'Details for forms', answers: 'Saved answers', rules: 'Job rules', companies: 'Companies', autopilot: 'Autopilot', automation: 'Automation' };
const DECLINE = "I don't wish to answer";

const input = (name, label, { type = 'text', placeholder = '', hint } = {}) => html`<label class="field">${label}
    <input name="${name}" type="${type}" value="${state.profile[name]}" placeholder="${placeholder}">${hint && html`<span class="hint">${hint}</span>`}</label>`;
const select = (name, label, options) => {
    const value = state.profile[name] ?? '';
    const known = options.some((o) => (Array.isArray(o) ? o[0] : o) === value);
    return html`<label class="field">${label}<select name="${name}">${(known || !value ? options : [...options, value]).map((o) => {
        const [v, l] = Array.isArray(o) ? o : [o, o];
        return html`<option value="${v}" ${v === value && 'selected'}>${l}</option>`;
    })}</select></label>`;
};
const toggle = (name, label, hint) => html`<label class="toggle"><input type="checkbox" name="${name}" ${state.profile[name] && 'checked'}>
    <span>${label}${hint && html`<span class="hint">${hint}</span>`}</span></label>`;
const group = (title, content, note) => html`<section><h2>${title}</h2>${note && html`<p class="muted">${note}</p>`}${content}</section>`;
const grid = (...fields) => html`<div class="grid2">${fields}</div>`;

const views = {
    cv: () => html`${state.baseCv ? html`<div class="row boxed"><div class="grow"><strong>${state.baseCv.filename}</strong><span class="muted">Added ${date(state.baseCv.updated_at)}. Every tailored CV starts from this one.</span></div></div>`
            : html`<p>Add your full CV once. For each job, the app makes a version of it that fits.</p>`}
        <label class="drop" id="drop"><input type="file" id="cv-file" accept=".pdf,.docx,.txt,.json" class="visually-hidden">
            <span><strong>${state.baseCv ? 'Replace it' : 'Choose your CV'}</strong> or drop a file here</span><span class="muted">PDF, Word, text or JSON</span></label>
        <details class="more" data-key="cv-text"><summary>${state.baseCv ? 'See or change the text' : 'Paste the text instead'}</summary>
            <p class="muted">This is exactly what the AI reads. Fix anything the file import got wrong.</p>
            <textarea id="cv-text" rows="18" aria-label="CV text"></textarea><button type="button" class="btn primary" data-act="save-cv-text">Save text</button></details>`,

    details: () => html`<p class="muted">Used to fill in application forms, and kept only on this computer. <button type="button" class="link" data-act="fill-details">Fill in blanks from my CV</button></p>
        ${group('Contact', grid(input('first_name', 'First name (required)'), input('last_name', 'Last name (required)'), input('preferred_name', 'Preferred name'), input('pronouns', 'Pronouns'),
            input('email', 'Email (required)', { type: 'email' }), input('phone', 'Phone (required)', { type: 'tel' }), input('address_line1', 'Street address'), input('city', 'City (required)'),
            input('state', 'State or region'), input('postal_code', 'Postal code'), input('country', 'Country')))}
        ${group('Links', grid(input('linkedin_url', 'LinkedIn'), input('github_url', 'GitHub'), input('portfolio_url', 'Portfolio or website'), input('other_url', 'Other link')))}
        ${group('Work and education', grid(input('current_company', 'Current company'), input('current_title', 'Current job title'), input('years_experience', 'Years of experience'),
            input('salary_expectation', 'Salary expectation'), input('highest_degree', 'Highest degree'), input('school', 'School'), input('graduation_year', 'Graduation year'), input('earliest_start_date', 'Earliest start')))}
        ${group('Eligibility', grid(select('authorized_to_work', 'Allowed to work where the job is?', ['Yes', 'No']), select('requires_sponsorship', 'Need visa sponsorship?', ['No', 'Yes']),
            select('willing_to_relocate', 'Willing to relocate?', ['Yes', 'No']), input('how_did_you_hear', '"How did you hear about us?"')))}
        ${group('Equal opportunity questions', grid(
            select('gender', 'Gender', [DECLINE, 'Male', 'Female', 'Non-binary']),
            select('race_ethnicity', 'Race or ethnicity', [DECLINE, 'American Indian or Alaska Native', 'Asian', 'Black or African American', 'Native Hawaiian or Other Pacific Islander', 'White', 'Two or More Races']),
            select('hispanic_latino', 'Hispanic or Latino?', [DECLINE, 'Yes', 'No']),
            select('veteran_status', 'Veteran status', [DECLINE, 'I am not a protected veteran', 'I identify as one or more of the classifications of protected veteran']),
            select('disability_status', 'Disability', [DECLINE, 'No, I do not have a disability', 'Yes, I have a disability (or previously had one)'])), 'Optional on every form. Declining is fine.')}`,

    answers: () => html`${group('Answers to whole questions', html`<ul class="pairs" id="custom_answers">${state.profile.custom_answers.map((a) => pair('custom_answers', a.question, a.answer))}</ul>
            <button type="button" class="btn" data-act="add-pair" data-list="custom_answers">Add an answer</button>`, 'Used word for word when a form asks the same thing.')}
        ${group('Answers by keyword', html`<ul class="pairs short" id="answer_rules">${state.profile.answer_rules.map((a) => pair('answer_rules', a.keyword, a.answer))}</ul>
            <div class="bar"><button type="button" class="btn" data-act="add-pair" data-list="answer_rules">Add a keyword</button>
            <label class="btn">Import from EasyApplyJobsBot<input type="file" id="import-answers" accept=".yaml,.yml,.txt" class="visually-hidden"></label></div>`,
            'Used for any short question containing the keyword. "Python" with "3" answers "How many years of Python?"')}
        ${group('Anything else that is true about you', html`<textarea name="additional_info" rows="4" aria-label="Other facts" placeholder="Fluent in Spanish. Open to hybrid work.">${state.profile.additional_info}</textarea>`, 'The AI may use these facts when it writes an answer.')}`,

    rules: () => html`<p class="muted">Jobs that break a rule aren't saved when you search, and aren't applied to. Separate words with commas.</p>
        ${grid(input('blacklist_companies', 'Never these companies', { placeholder: 'Acme, Initech' }), input('blacklist_title_keywords', 'Skip titles containing', { placeholder: 'senior, manager' }),
            input('required_title_keywords', 'Only titles containing', { placeholder: 'analyst, researcher' }), input('blocked_description_keywords', 'Skip descriptions mentioning', { placeholder: 'security clearance' }),
            input('daily_application_limit', 'Most applications in one day', { type: 'number', hint: '0 means no limit' }))}`,

    companies: () => html`<p class="muted">The app reads these companies' own careers pages. Tick "Company websites" when you find jobs or set up autopilot, and it checks all of them.</p>
        <div class="ask"><input id="company" aria-label="Company name or careers link" placeholder="Company name, or a link to its careers page"><button type="button" class="btn primary" data-act="add-company">Follow</button></div>
        <div id="companies"><p class="muted">Loading…</p></div>`,

    autopilot: () => {
        const a = state.activity.autopilot;
        const limit = Number(state.profile.daily_application_limit);
        return html`<div class="status ${a.enabled && 'on'}"><div class="grow"><strong>${a.running ? 'Running now' : a.enabled ? `On. Looks again ${when(a.next_run_at)}` : 'Off'}</strong>
                <span class="muted">${a.last_result || 'Finds jobs, compares them with your CV, and applies to the ones that fit.'}</span></div>
                ${a.enabled && !a.running && html`<button type="button" class="btn" data-act="run-autopilot">Run now</button>`}
                <button type="button" class="btn ${!a.enabled && 'primary'}" data-act="switch-autopilot">${a.enabled ? 'Turn off' : 'Turn on'}</button></div>
            ${group('What to look for', html`<ul class="rows searches">${a.searches.map((s, i) => html`<li class="row"><div class="grow"><strong>${s.search_term}</strong>
                <span class="muted">${[s.location || 'Anywhere', s.is_remote && 'remote', s.site_names.map((n) => (n === 'company' ? 'company websites' : n.replace('_', ' '))).join(', '), `up to ${s.results_wanted} new jobs`].filter(Boolean).join(' · ')}</span></div>
                <button type="button" class="btn small" data-act="edit-search" data-i="${i}">Edit</button><button type="button" class="btn small" data-act="remove-search" data-i="${i}">Remove</button></li>`)}</ul>
                <button type="button" class="btn" data-act="edit-search">Add a search</button>`)}
            ${group('How often, and how picky', html`<div class="grid2">
                <label class="field">Look for jobs<select data-autopilot="every_hours">${[[6, 'Every 6 hours'], [12, 'Twice a day'], [24, 'Once a day'], [72, 'Every 3 days'], [168, 'Once a week']].map(([v, l]) => html`<option value="${v}" ${a.every_hours === v && 'selected'}>${l}</option>`)}</select></label>
                <label class="field">Only apply when the fit is<select data-autopilot="min_fit">${[[85, '85% or more: very close matches'], [70, '70% or more: good matches'], [55, '55% or more: include stretches']].map(([v, l]) => html`<option value="${v}" ${a.min_fit === v && 'selected'}>${l}</option>`)}</select></label>
                <label class="field">Most applications each time<input type="number" min="1" max="25" data-autopilot="per_run" value="${a.per_run}"><span class="hint">${limit ? html`Your daily limit of ${limit} also counts. ` : ''}<a href="#/me/rules">Job rules</a> apply too.</span></label></div>`)}
            ${group('Before it sends anything', toggle('auto_submit', 'Submit without asking me', "Off: forms are filled in and wait for you on Today. On: complete forms are sent straight away, to real employers and in your name. Forms with an unanswered or uncertain question still wait. This also applies when you press Apply yourself."))}
            <p class="muted">Autopilot works while the app is running on this computer. If it was closed at the planned time, it runs soon after you open it. CAPTCHAs, sign-ins and Indeed Apply always wait for you.</p>`;
    },

    automation: () => html`${group('Applying', html`
            ${toggle('auto_submit', 'Submit without asking me', 'Complete forms are sent straight away. Forms with unanswered required questions still wait for you.')}
            ${toggle('generate_cover_letter', 'Write a cover letter when a form asks for one', "If you've saved a letter for the job, that one is used.")}
            ${toggle('follow_companies', 'Follow companies when I apply', 'Off means "Follow this company" boxes are unticked.')}
            ${toggle('allow_linkedin_easy_apply', 'Fill in LinkedIn Easy Apply forms', "LinkedIn's rules forbid automated tools, and it can restrict accounts that use them. Keep the daily limit low if you turn this on.")}`)}
        ${group('Site sign-ins', html`<button type="button" class="btn" data-act="open-browser">Open the browser</button>`, "Sign in to sites like Workday or LinkedIn once, in the app's own Chrome window. It remembers you. Passwords are never stored by the app.")}
        ${group('Writing', html`<div class="grid2"><label class="field">AI model<select id="model"></select><span class="hint" id="model-hint"></span></label>
            <label class="field" id="custom-model" hidden>Model id from OpenRouter<input id="model-id" placeholder="provider/model"></label></div>
            ${toggle('include_summary', 'Start tailored CVs with a summary')}`)}`,
};

const pair = (list, first = '', second = '') => html`<li data-list="${list}"><input aria-label="${list === 'answer_rules' ? 'Keyword' : 'Question'}" placeholder="${list === 'answer_rules' ? 'Keyword' : 'Question'}" value="${first}">
    ${list === 'answer_rules' ? html`<input aria-label="Answer" placeholder="Answer" value="${second}">` : html`<textarea aria-label="Answer" placeholder="Answer" rows="2">${second}</textarea>`}
    <button type="button" class="link danger-text" data-act="remove-pair">Remove</button></li>`;

export function renderMe(name, stay = false) {
    const section = SECTIONS[name] ? name : 'cv';
    $('#simple').innerHTML = html`<div class="page me"><nav class="side" aria-label="Me">${Object.entries(SECTIONS).map(([key, label]) =>
            html`<a href="#/me/${key}" ${key === section && html`aria-current="page"`}>${label}${(key === 'cv' && !state.baseCv || key === 'details' && state.missing.length > 0) && html`<span class="dot" title="Needs filling in"></span>`}</a>`)}</nav>
        <div class="grow"><h1>${SECTIONS[section]} <span class="saved muted" id="saved" role="status"></span></h1><form id="me-form" novalidate>${views[section]()}</form></div></div>`;
    if (!stay) $('#main').scrollTop = 0;
    const form = $('#me-form');
    form.onsubmit = (event) => event.preventDefault();
    form.onchange = (event) => onChange(event.target);
    if (section === 'cv') setUpCv();
    if (section === 'automation') setUpModels();
    if (section === 'companies') setUpCompanies();
    $('#import-answers')?.addEventListener('change', importAnswers);
}

async function save(changes) {
    const status = $('#saved');
    status.textContent = 'Saving…';
    try {
        await saveProfile(changes);
        status.textContent = 'Saved';
    } catch (error) {
        status.textContent = '';
        fail(error);
    }
}

function onChange(el) {
    if (el.dataset.autopilot) { saveAutopilot({ [el.dataset.autopilot]: el.value }); return; }
    if (el.closest('.pairs')) { savePairs(el.closest('.pairs').id); return; }
    if (!el.name) return;
    const { name } = el;
    save({ [name]: el.type === 'checkbox' ? el.checked : el.value }).then(() => {
        // Show what was actually stored, such as a link completed with https://
        if (el.isConnected && el.type !== 'checkbox' && document.activeElement !== el) el.value = state.profile[name] ?? '';
        if (route().rest[0] === 'details') $('.side [href="#/me/details"] .dot')?.toggleAttribute('hidden', !state.missing.length);
    });
}

// --- Companies ----------------------------------------------------------------------------------------
let companies = [];
// Very large boards are only counted up to a point.
const openings = (c) => ((c.provider === 'workday' && c.open_jobs >= 60) || (c.provider === 'smartrecruiters' && c.open_jobs >= 100) ? `${c.open_jobs} or more openings` : plural(c.open_jobs, 'opening'));
const companyRow = (c, buttons) => html`<li class="row"><div class="grow"><strong>${c.name}</strong>
    <span class="muted">${c.last_error || (c.open_jobs === null ? 'Not checked yet' : openings(c))} · <a href="${c.url}" target="_blank" rel="noopener">${c.system} page</a></span></div>${buttons}</li>`;
const setStatus = (c, status, text) => html`<button type="button" class="btn small" data-act="set-company" data-id="${c.id}" data-status="${status}">${text}</button>`;

function drawCompanies() {
    const box = $('#companies');
    if (!box) return;
    const following = companies.filter((c) => c.status === 'following');
    const suggested = companies.filter((c) => c.status === 'suggested');
    const looking = state.activity.tasks.find((t) => t.kind === 'companies' && t.status === 'running');
    box.innerHTML = html`${following.length > 0 && group(`Following ${following.length}`, html`<ul class="rows">${following.map((c) => companyRow(c, setStatus(c, 'ignored', 'Unfollow')))}</ul>`)}
        ${suggested.length > 0 && group('From your job list', html`<div class="bar"><button type="button" class="btn" data-act="follow-all">Follow all ${suggested.length}</button></div>
            <ul class="rows">${suggested.map((c) => companyRow(c, html`${setStatus(c, 'following', 'Follow')}${setStatus(c, 'ignored', 'Hide')}`))}</ul>`, 'Some were found by name only. Open the page if you want to check it is the right company.')}
        ${group('Find more', looking ? html`<p><span class="badge busy"><span class="spin"></span>${looking.message || 'Starting'}</span></p>`
            : html`<button type="button" class="btn" data-act="discover-companies">Look through my job list</button>`, 'Checks which companies in your saved jobs have a careers page the app can read.')}`;
}
async function setUpCompanies() {
    if (!$('#company')) return; // moved to another screen meanwhile
    $('#company').onkeydown = (event) => { if (event.key === 'Enter') { event.preventDefault(); $('[data-act=add-company]').click(); } };
    try { companies = (await api('/api/companies')).companies; drawCompanies(); } catch (error) { fail(error); }
}
actions['add-company'] = (el) => {
    const text = $('#company').value.trim();
    if (!text) { $('#company').focus(); return undefined; }
    return busy(el, 'Looking', async () => {
        const { company } = await api('/api/companies', { method: 'POST', json: { text } });
        toast(`Following ${company.name}: ${openings(company)}`, { type: 'success' });
        if ($('#company')) { $('#company').value = ''; await setUpCompanies(); }
        await refresh();
    });
};
const setCompanies = async (ids, status) => {
    companies = (await api('/api/companies', { method: 'PATCH', json: { ids, status } })).companies;
    drawCompanies();
    await refresh();
};
actions['set-company'] = (el) => setCompanies([Number(el.dataset.id)], el.dataset.status);
actions['follow-all'] = () => setCompanies(companies.filter((c) => c.status === 'suggested').map((c) => c.id), 'following');
actions['discover-companies'] = async () => { await api('/api/tasks/discover-companies', { method: 'POST' }); await poll(); drawCompanies(); };

// --- Autopilot ------------------------------------------------------------------------------------
async function saveAutopilot(changes) {
    const { autopilot } = await api('/api/autopilot', { method: 'PATCH', json: changes });
    state.activity.autopilot = autopilot;
    if (route().rest[0] === 'autopilot') { renderMe('autopilot', true); $('#saved').textContent = 'Saved'; }
    poll(); // it may start right away
}
actions['edit-search'] = (el) => {
    const searches = [...state.activity.autopilot.searches];
    const i = el.dataset.i === undefined ? searches.length : Number(el.dataset.i);
    const old = searches[i];
    return dialog({
        title: old ? 'Edit search' : 'Add a search', ok: 'Save',
        body: searchForm(old ? { ...old, hours_old: String(old.hours_old || ''), job_type: old.job_type || '' } : { ...newSearch(), hours_old: '72' }),
        async onSubmit(data) {
            searches[i] = readSearch(data);
            if (!searches[i].search_term.trim()) throw new Error('What kind of job should it look for?');
            await saveAutopilot({ searches });
        },
    });
};
actions['remove-search'] = (el) => saveAutopilot({ searches: state.activity.autopilot.searches.filter((_, i) => i !== Number(el.dataset.i)) });
actions['switch-autopilot'] = async (el) => {
    const a = state.activity.autopilot;
    if (!a.enabled && a.searches.length) {
        const how = state.profile.auto_submit ? `Up to ${a.per_run} complete applications are sent each time without asking you first.`
            : `Up to ${a.per_run} forms are filled in each time and wait for you to check. Nothing is sent without you.`;
        if (!(await confirmDialog('Turn on autopilot?', `The first search starts within a minute. ${how}`, 'Turn on'))) return;
    }
    await busy(el, 'Saving', () => saveAutopilot({ enabled: !a.enabled }));
};
/** Called when something changes in the background. */
export function updateMe() {
    if (route().rest[0] === 'companies') { setUpCompanies(); return; }
    const editing = $('#me-form')?.contains(document.activeElement) && /^(INPUT|SELECT)$/.test(document.activeElement.tagName);
    if (route().rest[0] === 'autopilot' && !editing) renderMe('autopilot', true);
}

// --- Answers -------------------------------------------------------------------------------------
function savePairs(list) {
    const keys = list === 'answer_rules' ? ['keyword', 'answer'] : ['question', 'answer'];
    const items = $$(`#${list} li`).map((li) => Object.fromEntries($$('input, textarea', li).map((el, i) => [keys[i], el.value.trim()])));
    return save({ [list]: items });
}
actions['add-pair'] = (el) => {
    const { list } = el.dataset;
    $(`#${list}`).insertAdjacentHTML('beforeend', pair(list));
    $(`#${list} li:last-child input`).focus();
};
actions['remove-pair'] = (el) => { const { list } = el.closest('li').dataset; el.closest('li').remove(); return savePairs(list); };

async function importAnswers(event) {
    const form = new FormData();
    form.append('file', event.target.files[0]);
    try {
        const data = await api('/api/profile/import-answers', { method: 'POST', form });
        state.profile = data.profile;
        renderMe('answers');
        toast(`Added ${plural(data.added, 'answer')}. Check them: the bot's file comes with sample answers.`, { type: 'success' });
    } catch (error) { fail(error); }
}

// --- CV ----------------------------------------------------------------------------------------------
async function uploadCv(form) {
    state.baseCv = (await api('/api/base-cv', { method: 'PUT', form })).base_cv;
    await refresh();
    renderMe('cv');
    toast('Your CV is saved', { type: 'success', href: state.missing.length ? '#/me/details' : '#/jobs', link: state.missing.length ? 'Next: your details' : 'Go to jobs' });
}

function setUpCv() {
    const drop = $('#drop');
    const send = async (file) => {
        if (!file) return;
        const form = new FormData();
        form.append('cv_file', file);
        drop.classList.add('loading');
        try { await uploadCv(form); } catch (error) { fail(error); } finally { drop.classList.remove('loading'); }
    };
    $('#cv-file').onchange = (event) => { event.stopPropagation(); send(event.target.files[0]); };
    drop.ondragover = (event) => { event.preventDefault(); drop.classList.add('over'); };
    drop.ondragleave = () => drop.classList.remove('over');
    drop.ondrop = (event) => { event.preventDefault(); drop.classList.remove('over'); send(event.dataTransfer.files[0]); };
    if (state.baseCv) api('/api/base-cv').then((data) => { if ($('#cv-text')) $('#cv-text').value = data.base_cv.content; }).catch(fail);
}
actions['save-cv-text'] = (el) => busy(el, 'Saving', () => {
    const form = new FormData();
    form.append('cv_text', $('#cv-text').value);
    if (state.baseCv) form.append('filename', state.baseCv.filename);
    return uploadCv(form);
});

actions['fill-details'] = async (el) => {
    const newest = state.jobs.find((job) => job.has_cv);
    if (!state.baseCv && !newest) { toast('Add your CV first.', { href: '#/me/cv', link: 'Add CV' }); return; }
    await busy(el, 'Reading', async () => {
        const { suggestions } = await api('/api/profile/from-cv', { method: 'POST', json: state.baseCv ? { base_cv: true } : { job_id: newest.id } });
        const blanks = Object.fromEntries(Object.entries(suggestions).filter(([key]) => !state.profile[key]));
        const count = Object.keys(blanks).length;
        if (!count) { toast('Nothing new found in your CV.'); return; }
        await saveProfile(blanks);
        renderMe('details');
        toast(`Filled in ${plural(count, 'blank')} from your CV. Check they're right.`, { type: 'success' });
    });
};

// --- Automation ----------------------------------------------------------------------------------------
async function setUpModels() {
    const data = await api('/api/models').catch(fail);
    const box = $('#model');
    if (!data || !box) return;
    const chosen = state.profile.model;
    const known = !chosen || data.models.some((m) => m.id === chosen);
    const label = (m) => `${m.label}${m.available ? '' : ' (no API key)'}`;
    box.innerHTML = html`<option value="">Default (${data.models.find((m) => m.id === data.default)?.label})</option>
        ${data.models.map((m) => html`<option value="${m.id}" ${m.id === chosen && 'selected'} ${!m.available && 'disabled'}>${label(m)}</option>`)}
        <option value="custom" ${!known && 'selected'}>Another model…</option>`;
    $('#model-id').value = known ? '' : chosen;
    $('#custom-model').hidden = known;
    box.onchange = () => {
        $('#custom-model').hidden = box.value !== 'custom';
        if (box.value === 'custom') $('#model-id').focus(); else save({ model: box.value });
    };
    $('#model-id').onchange = (event) => save({ model: event.target.value.trim() });
}
actions['open-browser'] = async () => {
    await api('/api/autoapply/browser', { method: 'POST' });
    toast('A Chrome window is opening. Sign in to the sites you use, then come back.');
    await poll();
};
