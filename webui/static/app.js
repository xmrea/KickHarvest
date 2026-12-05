// KickHarvest Web Client - Pure REST polling
// Modeled after Twitch Drops Miner UI

// ==================== i18n ====================
const i18n = {};
const ASSET_V = document.currentScript?.src.split('?')[1] || '';

async function loadLanguage(lang) {
    if (i18n[lang]) return i18n[lang];
    try {
        const url = `/static/i18n/${encodeURIComponent(lang)}.json${ASSET_V ? '?' + ASSET_V : ''}`;
        const r = await fetch(url);
        if (!r.ok) throw new Error('HTTP ' + r.status);
        i18n[lang] = await r.json();
        return i18n[lang];
    } catch (e) {
        console.warn('loadLanguage:', lang, e);
        if (lang !== 'en') return loadLanguage('en');
        return {};
    }
}

const state = {
    lang: 'en',
    dark_mode: true,
    proxy: '',
    auto_claim: true,
    followed_only: false,
    campaigns: {},
    campaign_queue: [],
    excluded_campaigns: [],
    followed_priority: [],
    followed_all: [],
    followed_live: [],
    followed_refreshing: false,
    followed_fetched: 0,
    followed_updated_at: null,
    watch_override: null,
    watch_mode: null,
    profile: null,
    lastLogKey: '',
    lastFilterKey: '',
    lastChannelsKey: '',
    lastHomeCampaignsKey: '',
    lastCampaignsKey: '',
    lastProfileKey: '',
};

const t = (key, r = {}) => {
    let s = i18n[state.lang]?.[key] || i18n.en?.[key] || key;
    Object.entries(r).forEach(([k, v]) => { s = s.replaceAll(`{${k}}`, v); });
    return s;
};

function applyI18n() {
    document.documentElement.lang = state.lang;
    document.documentElement.dir = 'ltr';
    document.querySelectorAll('[data-i18n]').forEach(el => {
        const k = el.getAttribute('data-i18n');
        const v = t(k);
        if (v) el.textContent = v;
    });
    document.querySelectorAll('[data-i18n-ph]').forEach(el => {
        const k = el.getAttribute('data-i18n-ph');
        const v = t(k);
        if (v) el.placeholder = v;
    });
}

// ==================== Image Helper ====================
const failedImgUrls = new Set();

function imgUrl(url) {
    if (!url) return '';
    if (url.startsWith('/api/')) return url;
    if (url.startsWith('http')) return '/api/image_proxy?url=' + encodeURIComponent(url);
    const clean = url.replace(/^\//, '');
    const base = clean.startsWith('drops/') ? 'https://ext.cdn.kick.com/' : 'https://files.kick.com/';
    return '/api/image_proxy?url=' + encodeURIComponent(base + clean);
}

function makeImg(src, alt, cls) {
    const proxied = imgUrl(src);
    if (!proxied || failedImgUrls.has(proxied)) return null;
    const img = document.createElement('img');
    img.alt = alt || '';
    if (cls) img.className = cls;
    // Stay hidden until loaded so broken/loading badge icons never leave an empty gap
    img.style.display = 'none';
    img.onload = () => { img.style.display = ''; };
    img.onerror = () => {
        failedImgUrls.add(proxied);
        img.remove();
    };
    img.src = proxied;
    if (img.complete && img.naturalWidth > 0) img.style.display = '';
    return img;
}

function el(tag, attrs = {}, text, cb) {
    const e = document.createElement(tag);
    Object.entries(attrs).forEach(([k, v]) => (k === 'class' ? (e.className = v) : e.setAttribute(k, v)));
    if (text != null) e.textContent = text;
    if (cb) cb(e);
    return e;
}

const ICONS = {
    up: '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 10l4-4 4 4"/></svg>',
    down: '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6l4 4 4-4"/></svg>',
    close: '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg>',
};

function makeIconBtn(iconName, cls, title, onClick, disabled = false) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = cls;
    btn.title = title;
    btn.disabled = disabled;
    btn.innerHTML = ICONS[iconName] || '';
    if (!disabled && onClick) btn.onclick = onClick;
    return btn;
}

// ==================== Tab Navigation ====================
document.querySelectorAll('.tab-button').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.tab-button').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
        btn.classList.add('active');
        document.getElementById(btn.dataset.tab + '-tab').classList.add('active');
        if (btn.dataset.tab === 'settings') {
            fetchFollowedAll();
        }
    });
});
document.getElementById('brand-home')?.addEventListener('click', () => {
    document.querySelector('.tab-button[data-tab="main"]')?.click();
    window.scrollTo({ top: 0, behavior: 'smooth' });
});

// ==================== Version ====================
async function fetchAndDisplayVersion() {
    try {
        const response = await fetch('/api/version');
        if (!response.ok) throw new Error('Failed to fetch version');
        const data = await response.json();
        const versionElement = document.getElementById('current-version');
        if (versionElement) {
            let versionText = data.current_version;
            if (data.latest_version && data.current_version === data.latest_version) {
                versionText += ' (latest)';
            }
            versionElement.textContent = versionText;
        }
        if (data.update_available && data.latest_version) {
            const updateIndicator = document.getElementById('footer-update-indicator');
            const latestVersionSpan = document.getElementById('latest-version');
            const updateLink = document.getElementById('footer-update-link');
            if (updateIndicator && latestVersionSpan && updateLink) {
                latestVersionSpan.textContent = data.latest_version;
                updateLink.href = data.download_url;
                updateIndicator.style.display = 'inline-block';
            }
        }
    } catch (error) {
        const versionElement = document.getElementById('current-version');
        if (versionElement && versionElement.textContent === 'Loading...') {
            versionElement.textContent = 'Unknown';
        }
    }
}
fetchAndDisplayVersion();

// ==================== Data Fetching ====================
async function fetchStatus() {
    try {
        const r = await fetch('/api/status');
        if (!r.ok) return;
        const d = await r.json();

        const prevQueue = (state.campaign_queue || []).join(',');
        const prevExcluded = (state.excluded_campaigns || []).join(',');
        const prevFollowedPri = (state.followed_priority || []).join(',');
        const prevFollowedOnly = Boolean(state.followed_only);
        const prevCamp = state.farmer?.campaign || '';
        const prevOverride = state.watch_override || '';

        state.farmer = d.farmer;
        state.followed_only = Boolean(d.followed_only);
        state.campaign_queue = d.campaign_queue || [];
        state.excluded_campaigns = d.excluded_campaigns || [];
        state.followed_priority = d.followed_priority || [];
        state.watch_override = d.watch_override || null;
        state.watch_mode = d.watch_mode || null;

        const followedOnlyEl = document.getElementById('followed-only');
        if (followedOnlyEl && followedOnlyEl.checked !== state.followed_only) {
            followedOnlyEl.checked = state.followed_only;
        }

        renderTargetFilter();
        const queueChanged = prevQueue !== state.campaign_queue.join(',');
        const excludedChanged = prevExcluded !== state.excluded_campaigns.join(',');
        const followedOnlyChanged = prevFollowedOnly !== state.followed_only;
        if (queueChanged || excludedChanged) renderInventory();
        if (followedOnlyChanged || (Object.keys(state.campaigns).length && (queueChanged || excludedChanged || prevCamp !== (state.farmer?.campaign || '')))) {
            renderProgress();
        }
        if (prevFollowedPri !== state.followed_priority.join(',')) {
            renderFollowedSettings();
        }

        const running = d.farmer?.status === 'RUNNING';
        document.getElementById('status-text').textContent = running ? t('header.running') : t('header.stopped');
        document.getElementById('status-text').className = running ? 'status-running' : 'status-stopped';

        const cs = document.getElementById('cookie-status');
        cs.textContent = d.authenticated ? t('main.cookies.valid') : t('main.cookies.invalid');
        cs.className = 'cookie-status ' + (d.authenticated ? 'valid' : 'invalid');

        renderChannels();

        const streamer = d.farmer?.current_streamer;
        const action = d.farmer?.current_action;
        const connEl = document.getElementById('connection-indicator');
        if (streamer) {
            connEl.textContent = '● ' + streamer;
            connEl.className = 'connected watching';
        } else if (running && action === 'Waiting') {
            connEl.textContent = t('header.waiting');
            connEl.className = 'waiting';
        } else if (running) {
            connEl.textContent = t('header.connected');
            connEl.className = 'connected';
        } else {
            connEl.textContent = t('header.stopped');
            connEl.className = 'disconnected';
        }

        if (prevOverride !== (state.watch_override || '')) {
            renderChannels();
        }
        if (d.farmer?.logs) renderLogs(d.farmer.logs);
    } catch (e) {
        console.warn('fetchStatus:', e);
    }
}

async function fetchCampaigns(force = false) {
    try {
        const r = await fetch('/api/campaigns');
        if (!r.ok) {
            if (r.status === 401) {
                state.campaigns = {};
                state.lastCampaignsKey = '';
                renderInventory();
                renderProgress();
                renderTargetFilter();
            }
            return;
        }
        const d = await r.json();
        const key = JSON.stringify(d.campaigns || []);
        if (!force && key === state.lastCampaignsKey) return;
        state.lastCampaignsKey = key;
        state.campaigns = {};
        (d.campaigns || []).forEach(c => { state.campaigns[c.id] = c; });
        renderInventory();
        renderProgress();
        renderTargetFilter();
    } catch (e) {
        console.warn('fetchCampaigns:', e);
    }
}

async function fetchProfile(force = false) {
    try {
        const r = await fetch('/api/profile');
        if (!r.ok) {
            if (r.status === 401) {
                state.profile = null;
                state.lastProfileKey = '';
                renderProfile();
            }
            return;
        }
        const p = await r.json();
        const key = JSON.stringify(p);
        if (!force && key === state.lastProfileKey) return;
        state.lastProfileKey = key;
        state.profile = p;
        renderProfile();
    } catch (e) {
        console.warn('fetchProfile:', e);
    }
}

async function fetchFollowedLive(force = false) {
    try {
        const url = force ? '/api/followed/live?refresh=1' : '/api/followed/live';
        const r = await fetch(url);
        if (!r.ok) return;
        const d = await r.json();
        state.followed_live = Array.isArray(d.channels) ? d.channels : [];
        if (Array.isArray(d.priority)) state.followed_priority = d.priority;
        renderChannels();
    } catch (e) {
        console.warn('fetchFollowedLive:', e);
    }
}

let followedPollTimer = null;
async function fetchFollowedAll() {
    try {
        const r = await fetch('/api/followed');
        if (!r.ok) return;
        const d = await r.json();
        state.followed_all = Array.isArray(d.channels) ? d.channels : [];
        if (Array.isArray(d.priority)) state.followed_priority = d.priority;
        state.followed_refreshing = Boolean(d.refreshing);
        state.followed_fetched = Number(d.fetched || 0);
        state.followed_updated_at = d.updated_at || null;
        renderFollowedSettings();

        clearTimeout(followedPollTimer);
        if (state.followed_refreshing) {
            followedPollTimer = setTimeout(fetchFollowedAll, 2500);
        }
    } catch (e) {
        console.warn('fetchFollowedAll:', e);
    }
}

async function refreshFollowedAll() {
    const btn = document.getElementById('followed-refresh-btn');
    if (btn) btn.disabled = true;
    try {
        const r = await fetch('/api/followed/refresh', { method: 'POST' });
        if (r.ok) {
            state.followed_refreshing = true;
            renderFollowedSettings();
            setTimeout(fetchFollowedAll, 1000);
        }
    } catch (e) {
        console.warn('refreshFollowedAll:', e);
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function followedOrderAction(action, slug = '', direction = '') {
    const prevPriority = [...(state.followed_priority || [])];
    let next = [...prevPriority];
    const s = String(slug || '').toLowerCase();

    if (action === 'add' && s) {
        if (!next.includes(s)) next.push(s);
    } else if (action === 'remove' && s) {
        next = next.filter(x => x !== s);
    } else if (action === 'move' && s) {
        const idx = next.indexOf(s);
        if (idx >= 0) {
            if (direction === 'up' && idx > 0) [next[idx - 1], next[idx]] = [next[idx], next[idx - 1]];
            else if (direction === 'down' && idx < next.length - 1) [next[idx + 1], next[idx]] = [next[idx], next[idx + 1]];
        }
    } else if (action === 'clear') {
        next = [];
    }

    state.followed_priority = next;
    renderFollowedSettings();

    try {
        const r = await fetch('/api/followed/order', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action, slug: s, direction }),
        });
        if (r.ok) {
            const res = await r.json();
            state.followed_priority = res.followed_priority || next;
            renderFollowedSettings();
            fetchFollowedLive(false);
        } else {
            state.followed_priority = prevPriority;
            renderFollowedSettings();
        }
    } catch (e) {
        state.followed_priority = prevPriority;
        renderFollowedSettings();
    }
}

async function watchChannel(username, stop = false) {
    const prevOverride = state.watch_override;
    state.watch_override = stop ? null : username;
    renderChannels();

    try {
        const r = await fetch('/api/watch_channel', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(stop ? { action: 'stop' } : { username }),
        });
        if (r.ok) {
            const res = await r.json();
            state.watch_override = res.watch_override || null;
            renderChannels();
            setTimeout(fetchStatus, 600);
        } else {
            state.watch_override = prevOverride;
            renderChannels();
        }
    } catch (e) {
        state.watch_override = prevOverride;
        renderChannels();
    }
}

// ==================== Target Pill & Queue / Exclude Actions ====================
function renderTargetFilter() {
    const pill = document.getElementById('target-games-pill');
    if (!pill) return;
    if (state.followed_only) {
        const key = `${state.lang}|followed_only`;
        if (key === state.lastFilterKey) return;
        state.lastFilterKey = key;
        pill.innerHTML = '';
        pill.style.display = 'none';
        return;
    }
    const excluded = new Set(state.excluded_campaigns || []);
    const queue = (state.campaign_queue || []).filter(cid => !excluded.has(cid));
    const head = queue[0] ? state.campaigns[queue[0]] : null;
    const key = `${state.lang}|${queue.join(',')}|${head?.name || ''}`;
    if (key === state.lastFilterKey) return;
    state.lastFilterKey = key;
    pill.innerHTML = '';
    if (!queue.length) { pill.style.display = 'none'; return; }
    pill.style.display = 'inline-flex';
    const campName = head ? head.name : queue[0];
    const label = queue.length > 1
        ? t('main.pill.queue', { count: queue.length, name: campName })
        : t('main.pill.locked', { name: campName });
    pill.appendChild(el('span', {}, label));
    pill.appendChild(makeIconBtn('close', 'pill-clear-btn', t('main.pill.clear_queue'), () => queueAction('clear')));
}

async function selectCampaignToMine(campaignId) {
    const prevQueue = [...(state.campaign_queue || [])];
    const prevExcluded = [...(state.excluded_campaigns || [])];

    if (campaignId) {
        state.campaign_queue = [campaignId, ...prevQueue.filter(q => q !== campaignId)];
        state.excluded_campaigns = prevExcluded.filter(x => x !== campaignId);
    } else {
        state.campaign_queue = [];
    }
    renderTargetFilter();
    renderInventory();
    renderProgress();

    try {
        const r = await fetch('/api/mine_campaign', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ campaign_id: campaignId || '' }),
        });
        if (r.ok) {
            const res = await r.json();
            state.campaign_queue = res.campaign_queue || [];
            if (Array.isArray(res.excluded_campaigns)) state.excluded_campaigns = res.excluded_campaigns;
            renderTargetFilter();
            renderInventory();
            renderProgress();
            setTimeout(() => { fetchStatus(); fetchCampaigns(true); }, 800);
        } else {
            state.campaign_queue = prevQueue;
            state.excluded_campaigns = prevExcluded;
            renderTargetFilter();
            renderInventory();
            renderProgress();
        }
    } catch (e) {
        state.campaign_queue = prevQueue;
        state.excluded_campaigns = prevExcluded;
        renderTargetFilter();
        renderInventory();
        renderProgress();
        console.warn('selectCampaignToMine:', e);
    }
}

async function queueAction(action, campaignId = '', direction = '') {
    const prevQueue = [...(state.campaign_queue || [])];
    const prevExcluded = [...(state.excluded_campaigns || [])];
    let nextQueue = [...prevQueue];
    let nextExcluded = [...prevExcluded];

    if (action === 'add' && campaignId) {
        if (!nextQueue.includes(campaignId)) nextQueue.push(campaignId);
        nextExcluded = nextExcluded.filter(x => x !== campaignId);
    } else if (action === 'remove' && campaignId) {
        nextQueue = nextQueue.filter(q => q !== campaignId);
    } else if (action === 'move' && campaignId) {
        const idx = nextQueue.indexOf(campaignId);
        if (idx >= 0) {
            if (direction === 'up' && idx > 0) [nextQueue[idx - 1], nextQueue[idx]] = [nextQueue[idx], nextQueue[idx - 1]];
            else if (direction === 'down' && idx < nextQueue.length - 1) [nextQueue[idx + 1], nextQueue[idx]] = [nextQueue[idx], nextQueue[idx + 1]];
        }
    } else if (action === 'clear') {
        nextQueue = [];
    }

    state.campaign_queue = nextQueue;
    state.excluded_campaigns = nextExcluded;
    renderTargetFilter();
    renderInventory();
    renderProgress();

    try {
        const r = await fetch('/api/queue', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action, campaign_id: campaignId, direction }),
        });
        if (r.ok) {
            const res = await r.json();
            state.campaign_queue = res.campaign_queue || [];
            if (Array.isArray(res.excluded_campaigns)) state.excluded_campaigns = res.excluded_campaigns;
            renderTargetFilter();
            renderInventory();
            renderProgress();
            setTimeout(() => { fetchStatus(); fetchCampaigns(true); }, 800);
        } else {
            state.campaign_queue = prevQueue;
            state.excluded_campaigns = prevExcluded;
            renderTargetFilter();
            renderInventory();
            renderProgress();
        }
    } catch (e) {
        state.campaign_queue = prevQueue;
        state.excluded_campaigns = prevExcluded;
        renderTargetFilter();
        renderInventory();
        renderProgress();
        console.warn('queueAction:', e);
    }
}

async function excludeCampaign(campaignId, exclude = true) {
    const prevExcluded = [...(state.excluded_campaigns || [])];
    const prevQueue = [...(state.campaign_queue || [])];

    if (exclude) {
        if (!prevExcluded.includes(campaignId)) state.excluded_campaigns = [...prevExcluded, campaignId];
        state.campaign_queue = prevQueue.filter(q => q !== campaignId);
    } else {
        state.excluded_campaigns = prevExcluded.filter(x => x !== campaignId);
    }
    renderTargetFilter();
    renderInventory();
    renderProgress();

    try {
        const r = await fetch('/api/exclude_campaign', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ campaign_id: campaignId, exclude }),
        });
        if (r.ok) {
            const res = await r.json();
            state.excluded_campaigns = res.excluded_campaigns || [];
            state.campaign_queue = res.campaign_queue || [];
            renderTargetFilter();
            renderInventory();
            renderProgress();
            setTimeout(fetchStatus, 600);
        } else {
            state.excluded_campaigns = prevExcluded;
            state.campaign_queue = prevQueue;
            renderTargetFilter();
            renderInventory();
            renderProgress();
        }
    } catch (e) {
        state.excluded_campaigns = prevExcluded;
        state.campaign_queue = prevQueue;
        renderTargetFilter();
        renderInventory();
        renderProgress();
        console.warn('excludeCampaign:', e);
    }
}

// ==================== Render: Profile ====================
function renderProfile() {
    const panel = document.getElementById('profile-panel');
    const box = document.getElementById('profile-card');
    if (!box || !panel) return;
    const p = state.profile;
    if (!p || p.level == null) {
        panel.style.display = 'none';
        return;
    }
    panel.style.display = 'block';
    box.innerHTML = '';

    const top = el('div', { class: 'profile-top' });
    if (p.badge_url) {
        const badgeImg = makeImg(p.badge_url, 'Level ' + p.level, 'profile-badge-img');
        if (badgeImg) top.appendChild(badgeImg);
    }
    const info = el('div', { class: 'profile-meta' });
    const titleRow = el('div', { class: 'profile-title-row' });
    if (p.username) {
        titleRow.appendChild(el('span', { class: 'profile-username' }, p.username));
    }
    titleRow.appendChild(el('span', { class: 'profile-level' }, t('main.profile.level', { level: p.level })));
    if (p.streak != null) {
        titleRow.appendChild(el('span', { class: 'profile-streak' }, '🔥 ' + t('main.profile.streak', { days: p.streak })));
    }
    info.appendChild(titleRow);

    const progXp = Number(p.progress_xp || 0);
    const toNext = Number(p.xp_to_next_level || 0);
    const levelTotal = progXp + toNext;
    const pct = levelTotal > 0 ? ((progXp / levelTotal) * 100) : 0;

    info.appendChild(el('div', { class: 'profile-xp-text' }, t('main.profile.xp', {
        current: progXp.toLocaleString(),
        total: levelTotal.toLocaleString(),
        pct: pct.toFixed(1),
    })));
    top.appendChild(info);
    box.appendChild(top);

    const bar = el('div', { class: 'xp-bar' });
    bar.appendChild(el('div', { class: 'xp-fill', style: `width:${Math.min(100, pct)}%` }));
    box.appendChild(bar);

    if (p.total_xp != null) {
        box.appendChild(el('div', { class: 'profile-total-xp' }, t('main.profile.total_xp', { total: Number(p.total_xp).toLocaleString() })));
    }

    const challenges = Array.isArray(p.challenges) ? p.challenges : [];
    if (challenges.length) {
        const chWrap = el('div', { class: 'daily-challenges-list' });
        challenges.forEach(ch => {
            const row = el('div', { class: 'daily-ch-row' });
            const left = el('div', { class: 'daily-ch-left' });
            if (ch.thumbnail_url) {
                const icon = makeImg(ch.thumbnail_url, ch.name, 'daily-ch-icon');
                if (icon) left.appendChild(icon);
            }
            const meta = el('div', { class: 'daily-ch-meta' });
            meta.appendChild(el('div', { class: 'daily-ch-name' }, ch.name));
            meta.appendChild(el('div', { class: 'daily-ch-sub' }, `${ch.progress || 0} / ${ch.threshold || 0} min`));
            left.appendChild(meta);
            row.appendChild(left);

            const status = String(ch.status || '').toLowerCase();
            if (status === 'claimed') {
                const label = ch.rarity ? `✓ ${ch.rarity}` : `✓ ${t('inv.claimed')}`;
                row.appendChild(el('span', { class: 'daily-ch-badge claimed' }, label));
            } else if ((ch.threshold || 0) > 0 && (ch.progress || 0) >= ch.threshold) {
                const btn = el('button', { class: 'mine-camp-btn active' }, t('inv.claim'));
                btn.onclick = async () => {
                    btn.disabled = true;
                    btn.textContent = '...';
                    const r = await fetch('/api/claim_challenge', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ challenge_id: ch.id }),
                    });
                    if (r.ok) fetchProfile(true);
                    else { btn.disabled = false; btn.textContent = t('inv.claim'); }
                };
                row.appendChild(btn);
            } else {
                const chPct = ch.threshold > 0 ? Math.min(100, Math.round(((ch.progress || 0) / ch.threshold) * 100)) : 0;
                row.appendChild(el('span', { class: 'daily-ch-badge' }, `${chPct}%`));
            }
            chWrap.appendChild(row);
        });
        box.appendChild(chWrap);
    }
}

// ==================== Settings Sync ====================
async function fetchSettings() {
    try {
        const r = await fetch('/api/settings');
        if (!r.ok) return;
        const d = await r.json();
        state.lang = d.language || 'en';
        state.dark_mode = d.dark_mode !== false;
        state.proxy = d.proxy || '';
        state.auto_claim = d.auto_claim !== false;
        state.followed_only = Boolean(d.followed_only);
        state.excluded_campaigns = Array.isArray(d.excluded_campaigns) ? d.excluded_campaigns : [];
        state.followed_priority = Array.isArray(d.followed_priority) ? d.followed_priority : [];

        document.body.classList.toggle('dark-mode', state.dark_mode);
        document.getElementById('dark-mode').checked = state.dark_mode;

        const langSelect = document.getElementById('language');
        if (langSelect) {
            const valid = [...langSelect.options].some(o => o.value === state.lang);
            if (!valid) state.lang = 'en';
            langSelect.value = state.lang;
        }
        const proxyInput = document.getElementById('proxy-input');
        if (proxyInput) proxyInput.value = state.proxy;
        const autoClaimCheckbox = document.getElementById('auto-claim');
        if (autoClaimCheckbox) autoClaimCheckbox.checked = state.auto_claim;
        const followedOnlyCheckbox = document.getElementById('followed-only');
        if (followedOnlyCheckbox) followedOnlyCheckbox.checked = state.followed_only;

        await loadLanguage(state.lang);
        applyI18n();
    } catch (e) {
        console.warn('fetchSettings:', e);
    }
}

async function saveSettings(partial) {
    try {
        const r = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(partial),
        });
        if (r.ok) {
            const d = await r.json();
            Object.assign(state, {
                lang: d.settings.language || state.lang,
                dark_mode: d.settings.dark_mode !== false,
                proxy: d.settings.proxy || '',
                auto_claim: d.settings.auto_claim !== false,
                followed_only: Boolean(d.settings.followed_only),
            });
        }
        return r.ok;
    } catch (e) {
        return false;
    }
}

// ==================== Render: Channels (Main) ====================
function renderChannels() {
    const container = document.getElementById('channels-list');
    if (!container) return;

    const activeStreamer = state.farmer?.current_streamer || '';
    const activeCampaign = state.farmer?.campaign || '';
    const override = state.watch_override || '';
    const liveFollowed = state.followed_live || [];

    const key = `${state.lang}|${activeStreamer}|${activeCampaign}|${override}|${JSON.stringify(liveFollowed)}`;
    if (key === state.lastChannelsKey) return;
    state.lastChannelsKey = key;

    container.innerHTML = '';

    if (activeStreamer) {
        const isManualOverride = override && override.toLowerCase() === activeStreamer.toLowerCase();
        const liveDiv = el('div', { class: 'channel-item watching online' });
        const row = el('div', { class: 'channel-live-row' });
        row.appendChild(el('span', { class: 'channel-name' }, '● ' + activeStreamer));

        const actions = el('div', { class: 'channel-live-actions' });
        actions.appendChild(el('span', { class: 'channel-live-badge' }, t('main.channels.watching')));
        if (isManualOverride) {
            const leaveBtn = el('button', { class: 'watch-btn leave', type: 'button' }, t('main.channels.leave'));
            leaveBtn.onclick = () => watchChannel('', true);
            actions.appendChild(leaveBtn);
        }
        row.appendChild(actions);
        liveDiv.appendChild(row);
        if (activeCampaign) {
            liveDiv.appendChild(el('div', { class: 'channel-campaign-sub' }, activeCampaign));
        }
        container.appendChild(liveDiv);
    }

    if (liveFollowed.length) {
        container.appendChild(el('div', { class: 'channels-section-label' }, t('main.channels.followed_live', { count: liveFollowed.length })));
        liveFollowed.forEach(ch => {
            const slug = ch.slug || '';
            const isOverride = override && override.toLowerCase() === slug.toLowerCase();
            const item = el('div', { class: 'channel-item online' });
            const row = el('div', { class: 'followed-live-row' });

            const left = el('div', { class: 'followed-live-left' });
            if (ch.profile_picture) {
                const av = makeImg(ch.profile_picture, ch.username || slug, 'followed-avatar');
                if (av) left.appendChild(av);
            }
            const meta = el('div', { class: 'followed-live-meta' });
            const nameLine = el('div', { class: 'followed-live-name' });
            nameLine.appendChild(el('span', {}, '● ' + (ch.username || slug)));
            if (ch.viewer_count != null) {
                nameLine.appendChild(el('span', { class: 'followed-viewers' }, `${Number(ch.viewer_count).toLocaleString()} ${t('main.channels.viewers')}`));
            }
            meta.appendChild(nameLine);
            if (ch.category_name) {
                meta.appendChild(el('div', { class: 'followed-live-cat' }, ch.category_name));
            }
            left.appendChild(meta);
            row.appendChild(left);

            const btn = el(
                'button',
                { class: 'watch-btn' + (isOverride ? ' leave' : ''), type: 'button' },
                isOverride ? t('main.channels.leave') : t('main.channels.watch')
            );
            btn.onclick = () => watchChannel(slug, isOverride);
            row.appendChild(btn);

            item.appendChild(row);
            container.appendChild(item);
        });
    } else if (!activeStreamer) {
        container.appendChild(el('p', { class: 'empty-message' }, t('main.channels.no_channels')));
    }
}

// ==================== Render: Followed Priority (Settings) ====================
function renderFollowedSettings() {
    const rankedBox = document.getElementById('followed-ranked-list');
    const allBox = document.getElementById('followed-all-list');
    const statusEl = document.getElementById('followed-refresh-status');
    if (!rankedBox || !allBox) return;

    if (statusEl) {
        if (state.followed_refreshing) {
            statusEl.style.display = 'block';
            statusEl.textContent = t('set.followed.refreshing', { count: state.followed_fetched || 0 });
        } else if (state.followed_updated_at) {
            statusEl.style.display = 'block';
            statusEl.textContent = t('set.followed.count', { count: state.followed_all.length });
        } else {
            statusEl.style.display = 'none';
        }
    }

    const q = (document.getElementById('followed-search-input')?.value || '').trim().toLowerCase();
    const bySlug = {};
    (state.followed_all || []).forEach(ch => {
        if (ch && ch.slug) bySlug[ch.slug.toLowerCase()] = ch;
    });
    const priority = state.followed_priority || [];

    rankedBox.innerHTML = '';
    if (!priority.length) {
        rankedBox.appendChild(el('div', { class: 'followed-empty-box' }, t('set.followed.ranked_empty')));
    } else {
        priority.forEach((slug, idx) => {
            const ch = bySlug[slug.toLowerCase()] || { slug, username: slug };
            const row = el('div', { class: 'followed-item' });
            const left = el('div', { class: 'followed-item-left' });
            left.appendChild(el('span', { class: 'followed-rank-num' }, `#${idx + 1}`));
            if (ch.is_live) left.appendChild(el('span', { class: 'followed-live-dot', title: 'Live' }));
            if (ch.profile_picture) {
                const av = makeImg(ch.profile_picture, ch.username || slug, 'followed-avatar');
                if (av) left.appendChild(av);
            }
            left.appendChild(el('span', { class: 'followed-item-name' }, ch.username || slug));
            row.appendChild(left);

            const ctrls = el('div', { class: 'queue-ctrls' });
            ctrls.appendChild(makeIconBtn('up', 'q-btn', t('main.progress.move_up'), () => followedOrderAction('move', slug, 'up'), idx === 0));
            ctrls.appendChild(makeIconBtn('down', 'q-btn', t('main.progress.move_down'), () => followedOrderAction('move', slug, 'down'), idx >= priority.length - 1));
            ctrls.appendChild(makeIconBtn('close', 'q-btn q-remove', t('main.progress.remove_queue'), () => followedOrderAction('remove', slug)));
            row.appendChild(ctrls);
            rankedBox.appendChild(row);
        });
    }

    allBox.innerHTML = '';
    const unranked = (state.followed_all || []).filter(ch => {
        const s = (ch.slug || '').toLowerCase();
        if (!s || priority.includes(s)) return false;
        if (!q) return true;
        return s.includes(q) || (ch.username || '').toLowerCase().includes(q);
    });

    if (!state.followed_all.length) {
        allBox.appendChild(el('div', { class: 'followed-empty-box' }, state.followed_refreshing ? t('set.followed.loading') : t('set.followed.empty')));
    } else if (!unranked.length) {
        allBox.appendChild(el('div', { class: 'followed-empty-box' }, t('set.followed.no_match')));
    } else {
        unranked.forEach(ch => {
            const row = el('div', { class: 'followed-item clickable' });
            const left = el('div', { class: 'followed-item-left' });
            if (ch.is_live) left.appendChild(el('span', { class: 'followed-live-dot', title: 'Live' }));
            if (ch.profile_picture) {
                const av = makeImg(ch.profile_picture, ch.username || ch.slug, 'followed-avatar');
                if (av) left.appendChild(av);
            }
            left.appendChild(el('span', { class: 'followed-item-name' }, ch.username || ch.slug));
            row.appendChild(left);
            row.onclick = () => followedOrderAction('add', ch.slug);
            allBox.appendChild(row);
        });
    }
}

// ==================== Render: Logs ====================
const LOG_EXACT_KEYS = [
    ['Auto-starting farmer (cookies detected)...', 'log.auto_starting'],
    ['No cookies found. Farmer idle. Use web UI to configure.', 'log.no_cookies_idle'],
    ['No cookies found. Waiting...', 'log.no_cookies_wait'],
    ['Loaded browser cookies for direct authentication.', 'log.cookies_loaded'],
    ['Farmer started for category: Auto (Smart Priority)', 'log.farmer_started'],
    ['No active campaigns found. Retrying in 60s...', 'log.no_campaigns'],
    ['Campaign queue completed — returning to Smart Priority.', 'log.queue_done'],
    ['All rewards completed! Nothing to farm.', 'log.all_completed'],
    ['All rewards completed and no live followed channels. Waiting...', 'log.all_completed_wait'],
    ['Followed-only mode — no live followed channels. Waiting...', 'log.followed_only_idle'],
    ['No suitable streamers found. Retrying in 60s...', 'log.no_streamers'],
    ['Farmer stopped.', 'log.farmer_stopped'],
    ['Stop requested.', 'log.stop_requested'],
    ['Failed to get connection token.', 'log.token_fail'],
    ['Warning: Could not get livestream_id, using channel_id as fallback', 'log.livestream_fallback'],
    ['Campaign complete! Switching to next...', 'log.campaign_done_next'],
    ['Campaign ended. Switching to next...', 'log.campaign_ended'],
    ['✓ Claimed reward successfully!', 'log.claim_ok'],
    ['✗ Claim failed', 'log.claim_fail'],
    ['New campaign found! Switching to campaign farming...', 'log.fallback_new_campaign'],
    ['Manual watch stopped — returning to auto mode.', 'log.override_stopped'],
    ['Active campaign excluded — switching...', 'log.active_excluded'],
];

const LOG_PATTERN_KEYS = [
    [/Smart priority: (\d+) Team drops, (\d+) General drops/, 'log.smart_priority', ['team', 'general']],
    [/Found Team streamer: (\S+) \(live\) → (.+)/, 'log.found_team', ['user', 'camp']],
    [/No Team streamers live, falling back to random (.+) streamer/, 'log.fallback_random', ['cat']],
    [/Searching random (.+) streamer\.\.\./, 'log.searching_random', ['cat']],
    [/Found followed streamer for (.+): (\S+)/, 'log.found_followed_camp', ['cat', 'user']],
    [/Farming: (\S+) \[([^\]]+)\]/, 'log.farming', ['user', 'mode']],
    [/Found livestream_id: (\d+)/, 'log.found_livestream', ['id']],
    [/Priority streamer (\S+) is live!/, 'log.priority_live', ['user']],
    [/No progress on (\S+) for (?:3|5) min, switching streamer\.\.\./, 'log.stall_switch', ['user']],
    [/(\S+) (.+), switching streamer\.\.\./, 'log.streamer_switch', ['user', 'reason']],
    [/Auto-claiming reward ([^.]+)\.\.\./, 'log.auto_claiming', ['id']],
    [/Auto-claiming daily challenge: (.+)\.\.\./, 'log.challenge_claiming', ['name']],
    [/✓ Claimed daily challenge: (.+)!/, 'log.challenge_ok', ['name']],
    [/✗ Daily challenge claim failed: (.+)/, 'log.challenge_fail', ['name']],
    [/Queued campaign finished\/ended: (.+) — moving on\./, 'log.queue_item_done', ['name']],
    [/✗ Reward (\S+)\.\.\. needs a linked (\S+) account — not retrying automatically/, 'log.claim_blocked', ['id', 'provider']],
    [/Manual watch selected: (\S+)/, 'log.override_selected', ['user']],
    [/Followed streamer (\S+) is offline, returning to auto mode\./, 'log.override_offline', ['user']],
    [/Followed-only mode — watching followed channel: (\S+)/, 'log.followed_only_watching', ['user']],
    [/No active drops — watching followed channel: (\S+)/, 'log.fallback_watching', ['user']],
    [/Higher priority followed channel (\S+) is live! Switching\.\.\./, 'log.fallback_higher', ['user']],
    [/Iteration error: (.+), retrying in 60s\.\.\./, 'log.iter_error', ['err']],
    [/Fatal error: (.+)/, 'log.fatal_error', ['err']],
];

function translateLog(line) {
    if (state.lang === 'en') return line;
    for (const [en, key] of LOG_EXACT_KEYS) {
        if (line.includes(en)) return line.replace(en, t(key));
    }
    for (const [re, key, names] of LOG_PATTERN_KEYS) {
        const m = line.match(re);
        if (m) {
            const params = {};
            names.forEach((n, idx) => { params[n] = m[idx + 1]; });
            return line.replace(m[0], t(key, params));
        }
    }
    return line;
}

function renderLogs(logs) {
    const c = document.getElementById('console-output');
    const key = logs.join('\n');
    if (key !== state.lastLogKey) {
        c.innerHTML = '';
        logs.forEach(line => {
            const d = document.createElement('div');
            d.textContent = translateLog(line);
            c.appendChild(d);
        });
        c.scrollTop = c.scrollHeight;
        state.lastLogKey = key;
    }
}

// ==================== Render: Progress & Active Campaigns ====================
function isCampaignFinished(c) {
    const rewards = c?.rewards || [];
    if (!rewards.length) return false;
    const units = c.progress_units || 0;
    return rewards.every(r => r.claimed || (r.required_units > 0 && units >= r.required_units));
}

function renderProgress() {
    const noDrop = document.getElementById('no-drop-message');
    const dropInfo = document.getElementById('drop-info');

    if (state.followed_only) {
        noDrop.textContent = t('main.progress.followed_only');
        noDrop.style.display = 'block';
        dropInfo.style.display = 'none';
        renderHomeCampaigns(null);
        return;
    }

    noDrop.textContent = t('main.progress.no_drop');
    const excluded = new Set(state.excluded_campaigns || []);
    const currentCampaign = state.farmer?.campaign;
    let active = null;
    const headId = (state.campaign_queue || []).find(cid => !excluded.has(cid));
    if (headId) {
        const locked = state.campaigns[headId];
        if (locked && locked.status === 'active' && !isCampaignFinished(locked)) active = locked;
    }
    if (!active && currentCampaign) {
        active = Object.values(state.campaigns).find(
            c => !excluded.has(c.id) && !isCampaignFinished(c) && c.name === currentCampaign && c.status === 'active'
        );
    }
    if (!active) {
        active = Object.values(state.campaigns).find(
            c => !excluded.has(c.id) && !isCampaignFinished(c) && c.status === 'active'
        );
    }

    if (!active) {
        noDrop.style.display = 'block';
        dropInfo.style.display = 'none';
        renderHomeCampaigns(null);
        return;
    }

    noDrop.style.display = 'none';
    dropInfo.style.display = 'block';
    document.getElementById('drop-name').textContent = active.name;
    document.getElementById('drop-game').textContent = active.category?.name || '';

    const catThumb = document.getElementById('drop-cat-thumb');
    if (catThumb) {
        const catUrl = imgUrl(active.category?.image_url);
        if (catUrl && !failedImgUrls.has(catUrl)) {
            catThumb.style.display = 'none';
            catThumb.onload = () => { catThumb.style.display = 'block'; };
            catThumb.onerror = () => { failedImgUrls.add(catUrl); catThumb.style.display = 'none'; };
            catThumb.src = catUrl;
        } else {
            catThumb.style.display = 'none';
        }
    }

    const rewards = active.rewards || [];
    const campaignUnits = active.progress_units || 0;
    const allDone = rewards.length > 0 && rewards.every(r => r.claimed || (r.required_units > 0 && campaignUnits >= r.required_units));
    const nextRow = document.getElementById('next-reward-row');

    if (allDone) {
        noDrop.style.display = 'block';
        dropInfo.style.display = 'none';
    } else {
        const nextReward = rewards.find(r => !r.claimed && r.required_units > 0 && campaignUnits < r.required_units);
        if (nextReward) {
            const pct = Math.min(100, Math.round((campaignUnits / nextReward.required_units) * 100));
            document.getElementById('progress-fill').style.width = pct + '%';
            document.getElementById('progress-fill').textContent = pct + '%';
            document.getElementById('progress-text').textContent = t('main.progress.minutes', { current: campaignUnits, required: nextReward.required_units });
            if (nextRow) {
                nextRow.innerHTML = '';
                nextRow.style.display = 'flex';
                if (nextReward.image_url) {
                    const thumb = makeImg(nextReward.image_url, nextReward.name, 'reward-badge-thumb');
                    if (thumb) nextRow.appendChild(thumb);
                }
                nextRow.appendChild(el('span', {}, t('main.progress.next_reward', { name: nextReward.name || 'Reward' })));
            }
        } else if (rewards.length > 0) {
            noDrop.style.display = 'block';
            dropInfo.style.display = 'none';
        }
    }
    renderHomeCampaigns(active?.id);
}

function renderHomeCampaigns(activeId) {
    const list = document.getElementById('home-campaigns-list');
    if (!list) return;

    const excluded = new Set(state.excluded_campaigns || []);
    const queue = (state.campaign_queue || []).filter(cid => !excluded.has(cid));

    const queuedCamps = queue
        .map(cid => state.campaigns[cid])
        .filter(c => c && c.status === 'active' && !excluded.has(c.id) && !isCampaignFinished(c));

    const fallbackCamps = Object.values(state.campaigns).filter(
        c => c.status === 'active' && !excluded.has(c.id) && !isCampaignFinished(c) && !queue.includes(c.id)
    );

    const allToShow = [...queuedCamps, ...fallbackCamps];
    const renderKey = `${state.lang}|${activeId || ''}|${queue.join(',')}|${allToShow.map(c => `${c.id}:${c.progress_units}:${(c.rewards || []).map(r => r.claimed).join('.')}`).join('|')}`;
    if (renderKey === state.lastHomeCampaignsKey) return;
    state.lastHomeCampaignsKey = renderKey;

    list.innerHTML = '';
    if (!allToShow.length) return;

    const titleText = queuedCamps.length
        ? `${t('main.progress.active_campaigns')} (${t('main.progress.queued', { count: queuedCamps.length })})`
        : t('main.progress.active_campaigns');
    list.appendChild(el('div', { class: 'home-campaigns-title' }, titleText));

    allToShow.forEach(c => {
        const qIdx = queue.indexOf(c.id);
        const item = el('div', { class: 'home-camp-item' + (c.id === activeId ? ' is-current' : '') });
        const topRow = el('div', { class: 'home-camp-top' });
        const left = el('div', { class: 'home-camp-left' });
        if (c.category?.image_url) {
            const catImg = makeImg(c.category.image_url, c.name, 'home-camp-cat-img');
            if (catImg) left.appendChild(catImg);
        }
        const meta = el('div', { class: 'home-camp-meta' });
        const titleLine = qIdx >= 0 ? `#${qIdx + 1} ${c.name}` : c.name;
        meta.appendChild(el('div', { class: 'home-camp-name' }, titleLine));
        const units = c.progress_units || 0;
        const maxReq = Math.max(0, ...(c.rewards || []).map(r => r.required_units || 0));
        meta.appendChild(el('div', { class: 'home-camp-sub' }, `${c.category?.name || ''} • ${units} / ${maxReq} min`));
        left.appendChild(meta);
        topRow.appendChild(left);

        if (qIdx >= 0) {
            const ctrls = el('div', { class: 'queue-ctrls' });
            ctrls.appendChild(makeIconBtn('up', 'q-btn', t('main.progress.move_up'), () => queueAction('move', c.id, 'up'), qIdx === 0));
            ctrls.appendChild(makeIconBtn('down', 'q-btn', t('main.progress.move_down'), () => queueAction('move', c.id, 'down'), qIdx >= queuedCamps.length - 1));
            ctrls.appendChild(makeIconBtn('close', 'q-btn q-remove', t('main.progress.remove_queue'), () => queueAction('remove', c.id)));
            topRow.appendChild(ctrls);
        }
        item.appendChild(topRow);

        const badges = el('div', { class: 'home-camp-badges' });
        (c.rewards || []).forEach(r => {
            const done = r.claimed || (r.required_units > 0 && units >= r.required_units);
            const wrap = el('div', { class: 'home-badge-chip' + (done ? ' done' : ''), title: `${r.name} (${r.required_units} min)` });
            if (r.image_url) {
                const icon = makeImg(r.image_url, r.name, 'home-badge-icon');
                if (icon) wrap.appendChild(icon);
            }
            wrap.appendChild(el('span', {}, r.name));
            badges.appendChild(wrap);
        });
        item.appendChild(badges);
        list.appendChild(item);
    });
}

// ==================== Render: Inventory ====================
let selectedGames = [];

function getFilters() {
    return {
        active: document.getElementById('filter-active')?.checked,
        upcoming: document.getElementById('filter-upcoming')?.checked,
        expired: document.getElementById('filter-expired')?.checked,
        finished: document.getElementById('filter-finished')?.checked,
        games: [...selectedGames],
    };
}

function matchFilter(c, f) {
    const finished = isCampaignFinished(c) || (c.total_drops > 0 && c.claimed_drops === c.total_drops);
    const anyOn = f.active || f.upcoming || f.expired || f.finished || f.games.length;
    if (!anyOn) return true;
    let statusOk = false;
    if (f.active && c.status === 'active') statusOk = true;
    if (f.upcoming && c.status === 'upcoming') statusOk = true;
    if (f.expired && c.status === 'expired') statusOk = true;
    if (f.finished && finished) statusOk = true;
    const hasStatus = f.active || f.upcoming || f.expired || f.finished;
    if (hasStatus && !statusOk) return false;
    if (f.games.length && !f.games.includes(c.category?.name || '')) return false;
    return true;
}

function renderInventory() {
    const container = document.getElementById('inventory-grid');
    container.innerHTML = '';
    const all = Object.values(state.campaigns);
    const filtered = all.filter(c => matchFilter(c, getFilters()));
    if (!all.length) { container.appendChild(el('p', { class: 'empty-message' }, t('inv.empty'))); return; }
    if (!filtered.length) { container.appendChild(el('p', { class: 'empty-message' }, t('inv.no_match'))); return; }

    const excludedSet = new Set(state.excluded_campaigns || []);

    filtered.forEach(camp => {
        const isExcluded = excludedSet.has(camp.id);
        const isFinished = isCampaignFinished(camp);
        const card = el('div', { class: 'campaign-card' + (isExcluded ? ' excluded' : '') + (isFinished ? ' finished' : '') });

        const header = el('div', { class: 'campaign-header' });
        const gameDiv = el('div', { class: 'campaign-game' });
        gameDiv.appendChild(el('span', { class: 'campaign-game-name' }, camp.category?.name || ''));
        const priorityLabel = camp.priority === 'specific' ? t('inv.priority.team') : t('inv.priority.general');
        gameDiv.appendChild(el('span', { class: 'campaign-badge priority' }, priorityLabel));
        if (isFinished && camp.status === 'active') {
            gameDiv.appendChild(el('span', { class: 'campaign-badge finished' }, t('inv.status.finished')));
        } else {
            gameDiv.appendChild(el('span', { class: 'campaign-badge ' + (camp.status || '') }, t('inv.status.' + camp.status, {}, camp.status)));
        }
        if (isExcluded) {
            gameDiv.appendChild(el('span', { class: 'campaign-badge excluded' }, t('inv.excluded_badge')));
        }
        header.appendChild(gameDiv);

        const nameRow = el('div', { class: 'campaign-name-row' });
        nameRow.appendChild(el('div', { class: 'campaign-name-link' }, camp.name));
        if (!isFinished && (camp.status === 'active' || camp.status === 'upcoming')) {
            const btns = el('div', { class: 'camp-action-btns' });
            if (camp.status === 'active' && !isExcluded) {
                const queue = state.campaign_queue || [];
                const qIdx = queue.indexOf(camp.id);
                const isHead = qIdx === 0;

                const mineBtn = el('button', { class: 'mine-camp-btn' + (isHead ? ' active' : '') }, isHead ? t('inv.mining') : t('inv.mine'));
                mineBtn.onclick = (e) => {
                    e.stopPropagation();
                    if (isHead) queueAction('remove', camp.id);
                    else selectCampaignToMine(camp.id);
                };
                btns.appendChild(mineBtn);

                if (!isHead) {
                    const inQ = qIdx > 0;
                    const qBtn = el('button', { class: 'mine-camp-btn' + (inQ ? ' queued' : '') }, inQ ? `#${qIdx + 1} ×` : t('inv.queue_add'));
                    qBtn.onclick = (e) => {
                        e.stopPropagation();
                        queueAction(inQ ? 'remove' : 'add', camp.id);
                    };
                    btns.appendChild(qBtn);
                }
            }

            const exBtn = el(
                'button',
                { class: 'exclude-btn' + (isExcluded ? ' is-excluded' : '') },
                isExcluded ? t('inv.unexclude') : t('inv.exclude')
            );
            exBtn.onclick = (e) => {
                e.stopPropagation();
                excludeCampaign(camp.id, !isExcluded);
            };
            btns.appendChild(exBtn);
            nameRow.appendChild(btns);
        }
        header.appendChild(nameRow);
        if (camp.organization?.name) {
            header.appendChild(el('div', { class: 'campaign-org' }, camp.organization.name));
        }
        card.appendChild(header);

        if (camp.channels && camp.channels.length) {
            card.appendChild(el('div', { class: 'campaign-channels' }, '📺 ' + camp.channels.join(', ')));
        }

        const st = el('div', { class: 'campaign-status' });
        const totalRewards = camp.total_drops || camp.rewards?.length || 0;
        const claimedCount = camp.claimed_drops || 0;
        const unclaimedCount = totalRewards - claimedCount;
        if (camp.status === 'upcoming') {
            st.appendChild(el('span', {}, t('inv.upcoming_info', { count: totalRewards })));
        } else if (camp.status === 'expired') {
            if (unclaimedCount === 0 && totalRewards > 0) {
                st.appendChild(el('span', {}, t('inv.expired_all_claimed', { total: totalRewards })));
            } else {
                st.appendChild(el('span', {}, t('inv.unclaimed_not_completed', { claimed: claimedCount, total: totalRewards })));
            }
        } else {
            if (claimedCount === 0 && totalRewards > 0) {
                st.appendChild(el('span', {}, t('inv.unclaimed_not_completed', { claimed: claimedCount, total: totalRewards })));
            } else {
                st.appendChild(el('span', {}, t('inv.claimed_of', { claimed: claimedCount, total: totalRewards })));
            }
        }
        card.appendChild(st);

        if (camp.status === 'active' && camp.ends_at)
            card.appendChild(el('div', { class: 'campaign-timing' }, t('inv.ends', { time: new Date(camp.ends_at).toLocaleString() })));
        else if (camp.status === 'upcoming' && camp.starts_at)
            card.appendChild(el('div', { class: 'campaign-timing' }, t('inv.starts', { time: new Date(camp.starts_at).toLocaleString() })));

        const drops = el('div', { class: 'campaign-drops' });
        (camp.rewards || []).forEach(r => {
            const item = el('div', { class: 'drop-item' + (r.claimed ? ' claimed' : '') });
            const rh = el('div', { class: 'drop-item-header' });
            rh.appendChild(el('strong', {}, r.name));
            item.appendChild(rh);

            const body = el('div', { class: 'drop-item-body' });
            if (r.image_url) {
                const thumb = makeImg(r.image_url, r.name, 'drop-item-thumb');
                if (thumb) body.appendChild(thumb);
            }

            const info = el('div', { class: 'drop-item-info' });
            const campUnits = camp.progress_units || 0;
            const effectiveProgress = r.claimed ? r.required_units : Math.min(campUnits, r.required_units || 0);
            const pct = r.required_units ? Math.min(100, Math.round((effectiveProgress / r.required_units) * 100)) : 0;
            const bar = el('div', { class: 'progress-bar' });
            bar.appendChild(el('div', { class: 'progress-fill', style: `width:${pct}%` }));
            info.appendChild(bar);

            const meta = el('div', { class: 'drop-item-meta' });
            meta.appendChild(el('span', {}, t('inv.progress_unit', { current: effectiveProgress, required: r.required_units || 0, pct })));

            if (r.claimed) {
                meta.appendChild(el('span', { class: 'claimed-text' }, '✓ ' + t('inv.claimed')));
            } else if (pct >= 100) {
                const btn = el('button', { class: 'claim-btn' }, t('inv.claim'));
                btn.onclick = async (e) => {
                    e.stopPropagation();
                    btn.disabled = true; btn.textContent = '...';
                    try {
                        const resp = await fetch('/api/claim', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ campaign_id: camp.id, reward_id: r.id }),
                        });
                        if (resp.ok) { btn.textContent = '✓'; btn.classList.add('claimed'); fetchCampaigns(true); }
                        else {
                            let d = {}; try { d = await resp.json(); } catch {}
                            if (d.needs_account) {
                                btn.textContent = '🔗 ' + d.needs_account;
                                btn.title = t('inv.claim_needs_account', { provider: d.needs_account });
                            } else {
                                btn.textContent = '✗';
                                setTimeout(() => { btn.textContent = t('inv.claim'); btn.disabled = false; }, 2000);
                            }
                        }
                    } catch { btn.textContent = t('inv.claim'); btn.disabled = false; }
                };
                meta.appendChild(btn);
            }

            info.appendChild(meta);
            body.appendChild(info);
            item.appendChild(body);
            drops.appendChild(item);
        });
        card.appendChild(drops);
        container.appendChild(card);
    });
    updateGameDropdown();
}

function updateGameDropdown() {
    const allGames = [...new Set(Object.values(state.campaigns).map(c => c.category?.name).filter(Boolean))].sort();
    const q = (document.getElementById('inventory-game-search')?.value || '').trim().toLowerCase();
    const games = q ? allGames.filter(name => name.toLowerCase().includes(q)) : allGames;
    const dropdown = document.getElementById('game-dropdown-list');
    if (!dropdown) return;
    dropdown.innerHTML = '';
    if (!games.length) {
        dropdown.appendChild(el('div', { class: 'dropdown-item no-results' }, t('inv.no_match')));
        return;
    }
    games.forEach(name => {
        const isSelected = selectedGames.includes(name);
        const item = el('div', { class: 'dropdown-item' + (isSelected ? ' selected' : '') });
        const cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = isSelected;
        const label = document.createElement('label'); label.textContent = name;
        item.appendChild(cb); item.appendChild(label);
        item.onclick = () => {
            const idx = selectedGames.indexOf(name);
            if (idx >= 0) selectedGames.splice(idx, 1); else selectedGames.push(name);
            updateGameTags(); renderInventory();
        };
        dropdown.appendChild(item);
    });
}

function updateGameTags() {
    const container = document.getElementById('selected-game-tags');
    container.innerHTML = '';
    selectedGames.forEach(name => {
        const tag = el('div', { class: 'game-tag' });
        tag.appendChild(el('span', { class: 'game-tag-name' }, name));
        const btn = el('button', { class: 'game-tag-remove' }, '×');
        btn.onclick = (e) => { e.stopPropagation(); selectedGames.splice(selectedGames.indexOf(name), 1); updateGameTags(); renderInventory(); };
        tag.appendChild(btn); container.appendChild(tag);
    });
}

// ==================== Event Listeners ====================
document.addEventListener('DOMContentLoaded', async () => {
    document.getElementById('language').onchange = async (e) => {
        state.lang = e.target.value;
        state.lastLogKey = '';
        state.lastFilterKey = '';
        state.lastChannelsKey = '';
        state.lastHomeCampaignsKey = '';
        await loadLanguage(state.lang);
        applyI18n();
        renderTargetFilter();
        renderProfile();
        renderProgress();
        renderInventory();
        renderChannels();
        renderFollowedSettings();
        fetchStatus();
        await saveSettings({ language: state.lang });
    };

    document.getElementById('dark-mode').onchange = async (e) => {
        state.dark_mode = e.target.checked;
        document.body.classList.toggle('dark-mode', state.dark_mode);
        localStorage.setItem('darkMode', state.dark_mode);
        await saveSettings({ dark_mode: state.dark_mode });
    };
    if (localStorage.getItem('darkMode') !== 'false') document.body.classList.add('dark-mode');
    document.getElementById('dark-mode').checked = document.body.classList.contains('dark-mode');

    const autoClaimEl = document.getElementById('auto-claim');
    if (autoClaimEl) {
        autoClaimEl.onchange = async (e) => {
            state.auto_claim = e.target.checked;
            await saveSettings({ auto_claim: state.auto_claim });
        };
    }

    const followedOnlyEl = document.getElementById('followed-only');
    if (followedOnlyEl) {
        followedOnlyEl.onchange = async (e) => {
            state.followed_only = e.target.checked;
            renderTargetFilter();
            renderProgress();
            await saveSettings({ followed_only: state.followed_only });
            setTimeout(fetchStatus, 500);
        };
    }

    document.getElementById('followed-refresh-btn')?.addEventListener('click', refreshFollowedAll);
    document.getElementById('followed-clear-btn')?.addEventListener('click', () => followedOrderAction('clear'));
    document.getElementById('followed-search-input')?.addEventListener('input', renderFollowedSettings);

    document.getElementById('btn-refresh-followed-live')?.addEventListener('click', () => fetchFollowedLive(true));

    const cookiesTextarea = document.getElementById('cookies-textarea');
    const cookiesFileInput = document.getElementById('cookies-file-input');
    const cookiesUploadBtn = document.getElementById('cookies-upload-btn');
    const cookiesSaveBtn = document.getElementById('cookies-save-btn');
    const cookiesClearBtn = document.getElementById('cookies-clear-btn');
    const cookiesResult = document.getElementById('cookies-save-result');

    const submitCookies = async (payload) => {
        if (!cookiesResult) return;
        cookiesResult.style.display = 'none';
        try {
            const opts = payload instanceof FormData
                ? { method: 'POST', body: payload }
                : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content: payload }) };
            const resp = await fetch('/api/cookies', opts);
            const data = await resp.json();
            cookiesResult.style.display = 'block';
            if (data.ok) {
                if (cookiesTextarea) cookiesTextarea.value = '';
                cookiesResult.textContent = t('set.cookies.saved');
                cookiesResult.className = 'verify-result success';
                fetchStatus().then(() => fetchCampaigns(true));
                fetchProfile(true);
                setTimeout(() => { fetchFollowedLive(true); fetchFollowedAll(); }, 1500);
            } else {
                const key = data.error_code === 'empty'
                    ? 'set.cookies.err_empty'
                    : data.error_code === 'too_large'
                        ? 'set.cookies.err_large'
                        : 'set.cookies.err_missing_token';
                cookiesResult.textContent = t(key);
                cookiesResult.className = 'verify-result error';
            }
        } catch (e) {
            cookiesResult.style.display = 'block';
            cookiesResult.textContent = t('set.cookies.err_save') + ': ' + e.message;
            cookiesResult.className = 'verify-result error';
        }
    };

    if (cookiesUploadBtn && cookiesFileInput) {
        cookiesUploadBtn.addEventListener('click', () => cookiesFileInput.click());
        cookiesFileInput.addEventListener('change', async () => {
            const file = cookiesFileInput.files?.[0];
            if (!file) return;
            const fd = new FormData();
            fd.append('file', file);
            await submitCookies(fd);
            cookiesFileInput.value = '';
        });
    }

    if (cookiesSaveBtn && cookiesTextarea) {
        cookiesSaveBtn.addEventListener('click', async () => {
            await submitCookies(cookiesTextarea.value);
        });
    }

    if (cookiesClearBtn) {
        cookiesClearBtn.addEventListener('click', async () => {
            if (!cookiesResult) return;
            cookiesResult.style.display = 'none';
            try {
                const resp = await fetch('/api/cookies', { method: 'DELETE' });
                const data = await resp.json();
                cookiesResult.style.display = 'block';
                if (resp.ok && data.ok) {
                    if (cookiesTextarea) cookiesTextarea.value = '';
                    state.followed_all = [];
                    state.followed_live = [];
                    state.profile = null;
                    state.lastProfileKey = '';
                    state.campaigns = {};
                    state.lastCampaignsKey = '';
                    renderChannels();
                    renderFollowedSettings();
                    renderProfile();
                    renderInventory();
                    renderProgress();
                    renderTargetFilter();
                    cookiesResult.textContent = t('set.cookies.cleared');
                    cookiesResult.className = 'verify-result success';
                    fetchStatus();
                } else {
                    cookiesResult.textContent = t('set.cookies.err_save');
                    cookiesResult.className = 'verify-result error';
                }
            } catch (e) {
                cookiesResult.style.display = 'block';
                cookiesResult.textContent = t('set.cookies.err_save') + ': ' + e.message;
                cookiesResult.className = 'verify-result error';
            }
        });
    }

    const proxyInput = document.getElementById('proxy-input');
    const proxySaveBtn = document.getElementById('proxy-save-btn');
    const proxyTestBtn = document.getElementById('proxy-test-btn');
    const proxyTestResult = document.getElementById('proxy-test-result');

    if (proxySaveBtn && proxyInput) {
        proxySaveBtn.addEventListener('click', async () => {
            state.proxy = proxyInput.value.trim();
            await saveSettings({ proxy: state.proxy });
            proxySaveBtn.textContent = t('set.actions.saved');
            setTimeout(() => { proxySaveBtn.textContent = t('set.actions.save'); }, 2000);
        });
    }

    if (proxyTestBtn && proxyInput && proxyTestResult) {
        proxyTestBtn.addEventListener('click', async () => {
            const proxyUrl = proxyInput.value.trim();
            if (!proxyUrl) {
                proxyTestResult.textContent = t('set.actions.proxy_empty');
                proxyTestResult.style.display = 'block';
                proxyTestResult.className = 'verify-result error';
                return;
            }
            proxyTestBtn.disabled = true;
            proxyTestBtn.textContent = t('set.actions.testing');
            proxyTestResult.style.display = 'none';
            try {
                const resp = await fetch('/api/test_proxy', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ proxy: proxyUrl }),
                });
                const data = await resp.json();
                proxyTestResult.style.display = 'block';
                if (data.ok) {
                    proxyTestResult.textContent = t('set.actions.proxy_ok') + (data.ip ? ` (IP: ${data.ip})` : '');
                    proxyTestResult.className = 'verify-result success';
                } else if (data.error_code === 'timeout') {
                    proxyTestResult.textContent = t('set.actions.proxy_timeout');
                    proxyTestResult.className = 'verify-result error';
                } else {
                    const detail = data.detail || data.error;
                    proxyTestResult.textContent = t('set.actions.proxy_fail') + (detail ? `: ${detail}` : '');
                    proxyTestResult.className = 'verify-result error';
                }
            } catch (e) {
                proxyTestResult.style.display = 'block';
                proxyTestResult.textContent = t('set.actions.proxy_fail') + ': ' + e.message;
                proxyTestResult.className = 'verify-result error';
            } finally {
                proxyTestBtn.disabled = false;
                proxyTestBtn.textContent = t('set.actions.test_proxy');
            }
        });
    }

    document.getElementById('btn-refresh-campaigns')?.addEventListener('click', () => {
        fetchCampaigns(true);
        fetchProfile(true);
    });

    document.getElementById('start-btn')?.addEventListener('click', () => fetch('/api/start', { method: 'POST' }).then(fetchStatus));
    document.getElementById('stop-btn')?.addEventListener('click', () => fetch('/api/stop_farmer', { method: 'POST' }).then(fetchStatus));
    document.getElementById('reload-btn')?.addEventListener('click', () => {
        fetchStatus();
        fetchCampaigns(true);
        fetchProfile(true);
        fetchFollowedLive(true);
    });

    ['filter-active', 'filter-upcoming', 'filter-expired', 'filter-finished'].forEach(id => {
        document.getElementById(id)?.addEventListener('change', renderInventory);
    });

    const search = document.getElementById('inventory-game-search');
    document.getElementById('clear-filters-btn')?.addEventListener('click', () => {
        ['filter-active', 'filter-upcoming', 'filter-expired', 'filter-finished'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.checked = false;
        });
        if (search) search.value = '';
        selectedGames = [];
        updateGameTags();
        renderInventory();
    });

    if (search) {
        search.addEventListener('focus', () => {
            updateGameDropdown();
            document.getElementById('game-dropdown-list').style.display = 'block';
        });
        search.addEventListener('input', () => {
            updateGameDropdown();
            document.getElementById('game-dropdown-list').style.display = 'block';
        });
        document.addEventListener('click', (e) => {
            if (!e.target.closest('.game-dropdown-container')) {
                document.getElementById('game-dropdown-list').style.display = 'none';
            }
        });
    }

    await loadLanguage('en');
    await fetchSettings();
    applyI18n();
    fetchStatus().then(() => {
        fetchCampaigns(true);
        fetchFollowedLive();
    });
    fetchProfile();

    setInterval(fetchStatus, 5000);
    setInterval(fetchCampaigns, 30000);
    setInterval(fetchProfile, 60000);
    setInterval(() => fetchFollowedLive(false), 60000);
});
