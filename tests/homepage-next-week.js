const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function element() {
    return { value: '', textContent: '', innerHTML: '', hidden: false, classList: { toggle() {}, remove() {}, add() {} }, setAttribute() {}, addEventListener() {}, appendChild() {}, querySelector() { return element(); } };
}
const content = element(), title = element(), date = element();
title.textContent = 'Today on the Ice';
const elements = { '[data-calendar-content]': content, '[data-calendar-status]': element(), '[data-calendar-date]': element(), '[data-calendar-rink]': element(), '[data-calendar-today]': element(), '[data-week-nav]': element(), '[data-week-range]': element(), '[data-week-previous]': element(), '[data-week-next]': element(), '[data-homepage-date]': date, '[data-homepage-title]': title };
const event = (name, start, end) => ({ title: name, startMinutes: start, endMinutes: end, startLabel: '8 AM', endLabel: '9 AM', rink: 'Gold', rinkKey: 'gold' });
const today = { weekStart: '2026-12-21', days: [{ date: '2026-12-27', gold: [event('Finished', 480, 540)], silver: [], notices: [] }] };
const tomorrow = { weekStart: '2026-12-28', days: [{ date: '2026-12-28', gold: [event('Next week', 480, 540)], silver: [], notices: [] }] };
const root = element();
root.getAttribute = key => key === 'data-config' ? JSON.stringify({ homepage: true, initialView: 'day', timezone: 'America/Chicago', staticBaseUrl: '/cache' }) : null;
root.querySelector = key => key === '[data-calendar-initial]' ? { textContent: JSON.stringify(today) } : (elements[key] || null);
root.querySelectorAll = () => []; root.contains = () => true;
class Clock extends Date { constructor(...args) { super(...(args.length ? args : ['2026-12-28T04:00:00Z'])); } static now() { return new Date('2026-12-28T04:00:00Z').getTime(); } }
let fetchedNext = false;
const document = { readyState: 'complete', querySelectorAll: () => [root], createElement: element };
const context = { document, window: { setInterval() {} }, Intl, Date: Clock, URLSearchParams, console,
    fetch: async url => { const next = String(url).includes('2026-12-28'); if (next) fetchedNext = true; return { ok: true, json: async () => next ? tomorrow : today }; }
};
vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../ice-field-rink-displays/assets/schedule-calendar.js'), 'utf8'), context);
setImmediate(() => setImmediate(() => {
    assert.equal(fetchedNext, true);
    assert.equal(title.textContent, 'TOMORROW ON THE ICE');
    assert.match(content.innerHTML, /No additional events today/);
    assert.match(content.innerHTML, /Next week/);
    assert.match(date.textContent, /December 28/);
    console.log('Homepage schedule: Sunday-to-Monday preview passed.');
}));
