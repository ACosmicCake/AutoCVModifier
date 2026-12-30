// Edits a CV in ordinary fields. Changes are written straight into the `cv` object passed in.
import { $, $$, html } from './ui.js';

const line = (key, label) => ({ key, label });
const text = (key, label) => ({ key, label, type: 'text' });
const lines = (key, label) => ({ key, label, type: 'lines' });

const SECTIONS = [
    { key: 'PersonalInformation', label: 'Contact', fields: [line('Name', 'Name'), line('PhoneNumber', 'Phone'), line('EmailAddress', 'Email'), line('WebsiteOrLinkedInURL', 'Website or LinkedIn')] },
    { key: 'SummaryOrObjective', label: 'Summary', fields: [text('Statement', 'Summary')] },
    { key: 'ProfessionalExperience', label: 'Experience', item: 'role', fields: [line('JobTitle', 'Job title'), line('CompanyName', 'Company'), line('EmploymentDates', 'Dates'), line('Location', 'Location'),
        lines('ResponsibilitiesAndAchievements', 'What you did, one point per line')] },
    { key: 'Education', label: 'Education', item: 'entry', fields: [line('InstitutionName', 'School'), line('DegreeEarned', 'Degree'), line('MajorOrFieldOfStudy', 'Subject'), line('GraduationDateOrExpected', 'Graduated'), line('Location', 'Location'),
        lines('HonorsAndAwardsOrRelevantCoursework', 'Honours or coursework, one per line')] },
    { key: 'Projects', label: 'Projects', item: 'project', fields: [line('ProjectName', 'Name'), line('DatesOrDuration', 'Dates'), text('Description', 'Description'), lines('KeyContributionsOrTechnologiesUsed', 'Highlights, one per line')] },
    { key: 'Skills', label: 'Skills', item: 'group', fields: [line('SkillCategory', 'Group'), lines('Skill', 'Skills, one per line')] },
    { key: 'Certifications', label: 'Certifications', item: 'certification', fields: [line('CertificationName', 'Name'), line('IssuingOrganization', 'Issued by'), line('DateObtained', 'Date')] },
    { key: 'AwardsAndRecognition', label: 'Awards', item: 'award', fields: [line('AwardName', 'Name'), line('AwardingBody', 'Given by'), line('Date', 'Date')] },
    { key: 'VolunteerExperience', label: 'Volunteering', item: 'entry', fields: [line('Role', 'Role'), line('OrganizationName', 'Organisation'), line('Dates', 'Dates'), text('Description', 'Description')] },
];

const asText = (value) => (Array.isArray(value) ? value.join('\n') : value ?? '');

function field({ key, label, type }, value, path) {
    const content = asText(value);
    const name = `${path}.${key}`;
    return type ? html`<label class="field wide">${label}<textarea data-path="${name}" data-type="${type}" rows="${Math.min(14, Math.max(2, content.split('\n').reduce((n, l) => n + Math.ceil((l.length || 1) / 90), 0)))}">${content}</textarea></label>`
        : html`<label class="field">${label}<input data-path="${name}" value="${content}"></label>`;
}

export function cvEditor(el, data, onChange) {
    const cv = data.CV ??= {};

    function draw() {
        el.innerHTML = html`${SECTIONS.map((section) => {
            const value = cv[section.key];
            if (!section.item) {
                // Some models return a summary as plain text rather than an object.
                const object = value && typeof value === 'object' ? value : { [section.fields[0].key]: value || '' };
                return html`<fieldset class="cv-section"><legend>${section.label}</legend><div class="grid2">${section.fields.map((f) => field(f, object[f.key], section.key))}</div></fieldset>`;
            }
            const items = Array.isArray(value) ? value : [];
            return html`<fieldset class="cv-section"><legend>${section.label}</legend>
                ${items.map((item, i) => html`<div class="cv-item"><div class="grid2">${section.fields.map((f) => field(f, item?.[f.key], `${section.key}.${i}`))}</div>
                    <div class="under">${i > 0 && html`<button type="button" class="link" data-cv="up" data-section="${section.key}" data-i="${i}">Move up</button>`}
                    <button type="button" class="link danger-text" data-cv="remove" data-section="${section.key}" data-i="${i}">Remove</button></div></div>`)}
                <button type="button" class="link" data-cv="add" data-section="${section.key}">Add ${section.item}</button></fieldset>`;
        })}`;
    }

    el.addEventListener('input', (event) => {
        const { path, type } = event.target.dataset;
        if (!path) return;
        const value = type === 'lines' ? event.target.value.split('\n').map((l) => l.trim()).filter(Boolean) : event.target.value;
        const [section, a, b] = path.split('.');
        if (b === undefined) {
            if (!cv[section] || typeof cv[section] !== 'object') cv[section] = {};
            cv[section][a] = value;
        } else cv[section][Number(a)][b] = value;
        onChange();
    });
    el.addEventListener('click', (event) => {
        const button = event.target.closest('[data-cv]');
        if (!button) return;
        const { cv: what, section, i } = button.dataset;
        const items = cv[section] = Array.isArray(cv[section]) ? cv[section] : [];
        const index = Number(i);
        if (what === 'add') items.push({});
        if (what === 'remove') items.splice(index, 1);
        if (what === 'up') items.splice(index - 1, 0, ...items.splice(index, 1));
        onChange();
        draw();
        if (what === 'add') $$('.cv-item', el).find((_, n, all) => $(`[data-path^="${section}.${items.length - 1}."]`, all[n]))?.querySelector('input')?.focus();
    });
    draw();
}
