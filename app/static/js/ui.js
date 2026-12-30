// Small shared helpers: safe HTML, requests, toasts, dialogs and click handling.

class Raw {
    constructor(text) { this.text = text; }
    toString() { return this.text; }
}

export const raw = (text) => new Raw(text);

const escape = (value) => String(value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');

function part(value) {
    if (value === null || value === undefined || value === false) return '';
    if (value instanceof Raw) return value.text;
    if (Array.isArray(value)) return value.map(part).join('');
    return escape(value);
}

/** Template tag that escapes every value unless it is itself html`...`. */
export function html(strings, ...values) {
    return new Raw(strings.reduce((out, text, i) => out + text + (i < values.length ? part(values[i]) : ''), ''));
}

export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

/** Calls the API. Resolves to the data, or throws an Error whose message can be shown. */
export async function api(url, { method = 'GET', json, form } = {}) {
    let response;
    try {
        response = await fetch(url, {
            method,
            headers: json === undefined ? undefined : { 'Content-Type': 'application/json' },
            body: json === undefined ? form : JSON.stringify(json),
        });
    } catch {
        throw new Error("Can't reach the app. Check that it's still running.");
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || 'Something went wrong. Try again.');
    return data;
}

export function toast(message, { type = 'info', href, link = 'View' } = {}) {
    if (href && href === location.hash) return; // already looking at it
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.innerHTML = html`<span>${message}</span>${href && html`<a href="${href}">${link}</a>`}<button type="button" aria-label="Dismiss">&times;</button>`;
    const close = () => el.remove();
    el.querySelector('button').onclick = close;
    el.querySelector('a')?.addEventListener('click', close);
    $('#toasts').append(el);
    setTimeout(close, type === 'error' ? 10000 : 6000);
}

export const fail = (error) => toast(error.message, { type: 'error' });

/** Runs work while the button shows it's busy. Errors become a toast; returns undefined then. */
export async function busy(button, label, work) {
    const before = button?.innerHTML;
    if (button) {
        button.disabled = true;
        button.innerHTML = html`<span class="spin"></span>${label}`;
    }
    try {
        return await work();
    } catch (error) {
        fail(error);
    } finally {
        if (button?.isConnected) {
            button.disabled = false;
            button.innerHTML = before;
        }
    }
}

/** Opens a dialog. `body` is html; resolves to the submitted FormData, or null if dismissed. */
export function dialog({ title, body = '', ok = 'OK', danger = false, onSubmit }) {
    return new Promise((resolve) => {
        const el = document.createElement('dialog');
        el.innerHTML = html`<form method="dialog" novalidate>
            <h2>${title}</h2>${body}
            <p class="form-error" role="alert"></p>
            <div class="dialog-actions"><button type="button" class="btn" data-close>Cancel</button>
            <button type="submit" class="btn ${danger ? 'danger' : 'primary'}">${ok}</button></div></form>`;
        document.body.append(el);
        let result = null;
        const form = $('form', el);
        form.addEventListener('submit', async (event) => {
            event.preventDefault();
            const data = new FormData(form);
            const submit = $('[type=submit]', form);
            $('.form-error', form).textContent = '';
            submit.disabled = true;
            try {
                result = onSubmit ? (await onSubmit(data, form)) ?? data : data;
                el.close();
            } catch (error) {
                $('.form-error', form).textContent = error.message;
            } finally {
                submit.disabled = false;
            }
        });
        $('[data-close]', el).onclick = () => el.close();
        el.addEventListener('close', () => { el.remove(); resolve(result); });
        el.showModal();
    });
}

export const confirmDialog = (title, text, ok, danger = false) =>
    dialog({ title, body: html`<p>${text}</p>`, ok, danger }).then(Boolean);

// One click handler for the page: <button data-act="name"> runs actions[name].
export const actions = {};
document.addEventListener('click', (event) => {
    const el = event.target.closest('[data-act]');
    if (!el || el.disabled) return;
    if (el.tagName !== 'INPUT') event.preventDefault();
    Promise.resolve(actions[el.dataset.act]?.(el, event)).catch(fail);
});

export function debounce(fn, wait) {
    let timer;
    return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), wait); };
}

export async function copy(text) {
    try {
        await navigator.clipboard.writeText(text);
        toast('Copied', { type: 'success' });
    } catch {
        toast("Couldn't copy. Select the text and copy it yourself.", { type: 'error' });
    }
}

export const store = {
    get(key, fallback) { try { return JSON.parse(localStorage.getItem(`cvtailor.${key}`)) ?? fallback; } catch { return fallback; } },
    set(key, value) { try { localStorage.setItem(`cvtailor.${key}`, JSON.stringify(value)); } catch { /* storage unavailable */ } },
};

export const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** A nearby time in words: "today at 14:00", "tomorrow at 09:30". */
export function when(value) {
    const time = new Date(value);
    if (time <= Date.now() + 60e3) return 'in a moment';
    const days = Math.round((new Date(time).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400e3);
    const clock = time.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
    return `${days === 0 ? 'today' : days === 1 ? 'tomorrow' : date(time.toISOString())} at ${clock}`;
}

export function date(value) {
    const parsed = value && new Date(String(value).replace(' ', 'T'));
    if (!parsed || isNaN(parsed)) return '';
    const sameYear = parsed.getFullYear() === new Date().getFullYear();
    return parsed.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: sameYear ? undefined : 'numeric' });
}
