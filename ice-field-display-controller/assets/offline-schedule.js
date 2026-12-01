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

    function showFallback() {
        frame.parentElement.hidden = true;
        panel.hidden = false;
        content.replaceChildren();
        if (!snapshot?.day || snapshot.day.date !== today(snapshot.timezone)) {
            status.textContent = attempted ? 'Schedule temporarily unavailable.' : 'Connecting to the schedule…';
            if (attempted) append(content, 'p', 'Please check with the front desk.');
            return;
        }
        const updated = new Date(snapshot.updated);
        const time = Number.isFinite(updated.getTime()) ? updated.toLocaleString('en-US', {
            timeZone: snapshot.timezone, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'
        }) : '';
        status.textContent = 'Schedule may be out of date' + (time ? ' · Last updated ' + time : '');
        if (snapshot.day.closureLabel) {
            append(content, 'h2', snapshot.day.closureLabel);
            return;
        }
        for (const rink of rinks) {
            const column = document.createElement('section');
            content.append(column);
            append(column, 'h2', rink === 'gold' ? 'Gold Rink' : 'Silver Rink');
            const events = (Array.isArray(snapshot.day[rink]) ? snapshot.day[rink] : []).filter(event =>
                event && Date.parse(event.end) > Date.now());
            if (!events.length) append(column, 'p', 'No remaining events in the saved schedule.');
            const pages = Math.ceil(events.length / 10);
            const page = pages ? Math.floor(Date.now() / 15000) % pages : 0;
            if (pages > 1) append(column, 'p', 'Page ' + (page + 1) + ' of ' + pages);
            for (const event of events.slice(page * 10, (page + 1) * 10)) {
                const row = document.createElement('article');
                column.append(row);
                append(row, 'span', [event.startLabel, event.endLabel].filter(Boolean).join(' – '));
                append(row, 'strong', event.title || 'Rink event');
            }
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
    refreshSnapshot();
    checkConnection();
    window.setInterval(checkConnection, 30000);
    window.setInterval(refreshSnapshot, 60000);
    window.setInterval(() => { if (!online) showFallback(); }, 15000);
})();
