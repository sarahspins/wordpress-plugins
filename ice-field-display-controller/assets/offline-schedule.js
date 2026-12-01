(() => {
    'use strict';

    const frame = document.querySelector('.web-frame iframe[data-source]');
    const panel = document.querySelector('.offline-schedule');
    const status = panel.querySelector('[data-schedule-status]');
    const content = panel.querySelector('[data-schedule-content]');
    const source = new URL(frame.dataset.source, location.href);
    const names = [frame.title, source.pathname].join(' ').toLowerCase();
    const hasGold = /\bgold\b/.test(names);
    const hasSilver = /\bsilver\b/.test(names);
    const rinks = hasGold === hasSilver ? ['gold', 'silver'] : [hasGold ? 'gold' : 'silver'];
    let snapshot, online = false, checking = false, refreshing = false, attempted = false;

    function today(timezone) {
        const parts = new Intl.DateTimeFormat('en', {
            timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit'
        }).formatToParts(new Date());
        const date = Object.fromEntries(parts.map(part => [part.type, part.value]));
        return [date.year, date.month, date.day].join('-');
    }

    function append(parent, tag, value) {
        const node = document.createElement(tag);
        node.textContent = value;
        parent.append(node);
        return node;
    }

    function updateClock() {
        const timeZone = snapshot?.timezone || 'America/Chicago';
        const now = new Date();
        panel.querySelector('[data-schedule-clock]').textContent = now.toLocaleTimeString('en-US', {
            timeZone, hour: 'numeric', minute: '2-digit', hour12: true
        });
        panel.querySelector('[data-schedule-date]').textContent = now.toLocaleDateString('en-US', {
            timeZone, weekday: 'long', month: 'long', day: 'numeric'
        });
    }

    function renderGroup(column, heading, events, kind) {
        if (!events.length) return;
        const group = document.createElement('div');
        group.className = 'schedule-group ' + kind;
        column.append(group);
        append(group, 'h3', heading);
        for (const event of events) {
            const row = document.createElement('article');
            group.append(row);
            const times = append(row, 'div', '');
            append(times, 'strong', event.startLabel || '');
            if (event.endLabel) append(times, 'small', 'to ' + event.endLabel);
            append(row, 'strong', event.title || 'Rink event');
        }
    }

    function showFallback() {
        frame.parentElement.hidden = true;
        panel.hidden = false;
        content.replaceChildren();
        if (!snapshot?.day || snapshot.day.date !== today(snapshot.timezone)) {
            status.textContent = '';
            const message = document.createElement('section');
            message.className = 'schedule-message';
            content.append(message);
            append(message, 'h2', attempted ? 'Schedule temporarily unavailable' : 'Connecting to the schedule…');
            if (attempted) append(message, 'p', 'Please check with the front desk.');
            return;
        }
        const updated = new Date(snapshot.updated);
        const time = Number.isFinite(updated.getTime()) ? updated.toLocaleString('en-US', {
            timeZone: snapshot.timezone, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'
        }) : '';
        status.textContent = 'Schedule may be out of date' + (time ? ' · Last updated ' + time : '');
        if (snapshot.day.closureLabel) {
            const message = append(content, 'section', '');
            message.className = 'schedule-message';
            append(message, 'h2', snapshot.day.closureLabel);
            return;
        }
        for (const rink of rinks) {
            const column = document.createElement('section');
            content.append(column);
            const body = append(column, 'div', '');
            body.className = 'schedule-rink';
            append(body, 'h2', rink === 'gold' ? 'Gold Rink' : 'Silver Rink');
            const now = Date.now();
            const events = (Array.isArray(snapshot.day[rink]) ? snapshot.day[rink] : []).filter(event =>
                event && Date.parse(event.end) > now && Number.isFinite(Date.parse(event.start))
                && !(String(event.eventTypeId) === 'c' && Number(event.startMinutes) === 0))
                .sort((a, b) => Date.parse(a.start) - Date.parse(b.start));
            if (!events.length) append(body, 'p', 'No remaining events in the saved schedule.');
            const active = events.filter(event => Date.parse(event.start) <= now);
            const upcoming = events.filter(event => Date.parse(event.start) > now);
            const next = upcoming.filter(event => event.start === upcoming[0].start);
            const later = upcoming.slice(next.length);
            renderGroup(body, 'On Ice Now', active, 'is-now');
            renderGroup(body, 'Up Next', next, 'is-next');
            const pageSize = Math.max(1, 7 - active.length - next.length);
            const pages = Math.ceil(later.length / pageSize);
            const page = pages ? Math.floor(now / 15000) % pages : 0;
            renderGroup(body, pages > 1 ? 'Later · ' + (page + 1) + ' of ' + pages : 'Later',
                later.slice(page * pageSize, (page + 1) * pageSize), 'is-later');
        }
    }

    async function refreshSnapshot() {
        if (refreshing) return;
        refreshing = true;
        try {
            const response = await fetch('/api/schedule/snapshot', {cache: 'no-store'});
            if (response.ok) snapshot = await response.json();
        } catch (_) {
            // The browser can keep using the previous same-day snapshot.
        } finally {
            refreshing = false;
            if (!online) showFallback();
        }
    }

    async function checkConnection() {
        if (checking) return;
        checking = true;
        try {
            const response = await fetch(source, {
                mode: 'no-cors', cache: 'no-store', credentials: 'omit',
                signal: AbortSignal.timeout(6000)
            });
            if (response.type !== 'opaque' && !response.ok) throw new Error('Schedule unavailable');
            if (!online) frame.src = source.href;
            online = true;
        } catch (_) {
            online = false;
            attempted = true;
            showFallback();
        } finally {
            checking = false;
        }
    }

    frame.addEventListener('load', () => {
        if (!online || !frame.hasAttribute('src')) return;
        panel.hidden = true;
        frame.parentElement.hidden = false;
    });
    window.addEventListener('offline', () => {
        online = false;
        attempted = true;
        showFallback();
    });
    window.addEventListener('online', checkConnection);
    showFallback();
    updateClock();
    refreshSnapshot();
    checkConnection();
    window.setInterval(checkConnection, 30000);
    window.setInterval(refreshSnapshot, 60000);
    window.setInterval(() => { if (!panel.hidden) updateClock(); }, 1000);
    window.setInterval(() => { if (!online) showFallback(); }, 15000);
})();
