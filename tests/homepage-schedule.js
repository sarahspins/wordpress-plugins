const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

let currentTime = '2026-12-22T16:00:00Z'; // 10:00 AM in Chicago
class Clock extends Date { constructor(...args) { super(...(args.length ? args : [currentTime])); } static now() { return new Date(currentTime).getTime(); } }
function element() {
    return { value: '', textContent: '', innerHTML: '', hidden: false, classList: { toggle() {}, remove() {}, add() {} }, setAttribute() {}, addEventListener() {}, appendChild() {}, querySelector() { return element(); } };
}
const content = element();
const date = element();
const title = element(); title.textContent = 'Today on the Ice';
const elements = { '[data-calendar-content]': content, '[data-calendar-status]': element(), '[data-calendar-date]': element(), '[data-calendar-rink]': element(), '[data-calendar-today]': element(), '[data-week-nav]': element(), '[data-week-range]': element(), '[data-week-previous]': element(), '[data-week-next]': element(), '[data-homepage-date]': date, '[data-homepage-title]': title };
const event = (title, start, end) => ({ title, startMinutes: start, endMinutes: end, startLabel: String(start), endLabel: String(end), rink: 'Gold', rinkKey: 'gold' });
const data = { weekStart: '2026-12-21', days: [{ date: '2026-12-22', gold: [event('Ended', 480, 540), event('Active', 570, 630), event('Inside', 800, 820), event('Beyond', 900, 930)], silver: [event('Also active', 585, 660)], notices: [] }, { date: '2026-12-23', gold: [event('Tomorrow first', 480, 540), event('Tomorrow later', 900, 960)], silver: [], notices: [] }] };
const initial = { textContent: JSON.stringify(data) };
const config = { homepage: true, initialView: 'day', initialDate: '2026-12-21', timezone: 'America/Chicago', staticBaseUrl: '/cache', refreshMs: 300000 };
const root = element();
root.getAttribute = key => key === 'data-config' ? JSON.stringify(config) : null;
root.querySelector = key => key === '[data-calendar-initial]' ? initial : (elements[key] || null);
root.querySelectorAll = () => [];
root.contains = () => true;
const timers = [];
const document = { readyState: 'complete', querySelectorAll: () => [root], createElement: element };
const context = { document, window: { setInterval: (fn, ms) => timers.push({ fn, ms }) }, Intl, Date: Clock, URLSearchParams, fetch: async () => ({ ok: true, json: async () => data }), console };
vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../ice-field-rink-displays/assets/schedule-calendar.js'), 'utf8'), context);

setImmediate(() => {
    assert.match(content.innerHTML, /Active/);
    assert.match(content.innerHTML, /Also active/);
    assert.match(content.innerHTML, /Inside/);
    assert.doesNotMatch(content.innerHTML, /Ended|Beyond/);
    assert.match(content.innerHTML, /height:240px/);
    assert.match(content.innerHTML, /height:14\.0px/); // 20-minute event stays within its actual slot
    assert.match(content.innerHTML, /top:0\.0px/); // earliest active start anchors the window
    assert.match(date.textContent, /December 22/);
    currentTime = '2026-12-22T17:01:00Z'; // both active sessions have ended
    timers.find(timer => timer.ms === 60000).fn();
    assert.doesNotMatch(content.innerHTML, /Also active|>Active</);
    assert.match(content.innerHTML, /Beyond/); // window now begins at 11:01 AM
    currentTime = '2026-12-22T21:30:00Z'; // 3:30 PM, after final event
    timers.find(timer => timer.ms === 60000).fn();
    assert.equal(title.textContent, 'TOMORROW ON THE ICE');
    assert.match(content.innerHTML, /No additional events today/);
    assert.match(content.innerHTML, /Tomorrow first/);
    assert.doesNotMatch(content.innerHTML, /Tomorrow later|Beyond/);
    assert.match(date.textContent, /December 23/);
    currentTime = '2026-12-23T14:30:00Z'; // tomorrow, 8:30 AM, during first event
    timers.find(timer => timer.ms === 60000).fn();
    setImmediate(() => {
        assert.equal(title.textContent, 'Today on the Ice');
        assert.match(content.innerHTML, /Tomorrow first/);
        assert.doesNotMatch(content.innerHTML, /No additional events today/);
        console.log('Homepage schedule: daytime, tomorrow preview, and rollover passed.');
    });
});
