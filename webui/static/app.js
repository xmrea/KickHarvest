// Kick Drops Miner Web Client - Pure REST polling (no Socket.IO)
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

const state = { lang: 'en', dark_mode: true, proxy: '', campaigns: {}, campaign_queue: [], profile: null, lastLogCount: 0, lastLogKey: '', lastFilterKey: '', lastChannelsKey: '', lastCampaignsKey: '', lastProfileKey: '' };
const t = (key, r = {}) => { let s = i18n[state.lang]?.[key] || i18n.en[key] || key; Object.entries(r).forEach(([k,v]) => s = s.replaceAll(`{${k}}`, v)); return s; };

function applyI18n() {
    document.documentElement.lang = state.lang;
    document.documentElement.dir = state.lang === 'ar' ? 'rtl' : 'ltr';
    document.querySelectorAll('[data-i18n]').forEach(el => { const k = el.getAttribute('data-i18n'); const v = t(k); if (v) el.textContent = v; });
    document.querySelectorAll('[data-i18n-ph]').forEach(el => { const k = el.getAttribute('data-i18n-ph'); const v = t(k); if (v) el.placeholder = v; });
}

// ==================== Image Helper ====================
function imgUrl(url) {
    if (!url) return '';
    if (url.startsWith('/api/')) return url;
    if (url.startsWith('http')) return '/api/image_proxy?url=' + encodeURIComponent(url);
    return '/api/image_proxy?url=' + encodeURIComponent('https://files.kick.com/' + url.replace(/^\//, ''));
}

function makeImg(src, alt, cls) {
    const img = document.createElement('img');
    img.src = imgUrl(src); img.alt = alt || ''; if (cls) img.className = cls;
    img.onerror = () => { img.style.display = 'none'; };
    return img;
}

function el(tag, attrs = {}, text, cb) {
    const e = document.createElement(tag);
    Object.entries(attrs).forEach(([k,v]) => k === 'class' ? e.className = v : e.setAttribute(k, v));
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
    });
});
document.getElementById('brand-home')?.addEventListener('click', () => {
    document.querySelector('.tab-button[data-tab="main"]')?.click();
    window.scrollTo({top: 0, behavior: 'smooth'});
});

// ==================== Data Fetching ====================

// 版本检测
async function fetchAndDisplayVersion() {
    try {
        const response = await fetch('/api/version');
        if (!response.ok) throw new Error('Failed to fetch version');

        const data = await response.json();
        const versionElement = document.getElementById('current-version');
        if (versionElement) {
            let versionText = data.current_version;
            // 如果当前版本是最新的，显示 (latest)
            if (data.latest_version && data.current_version === data.latest_version) {
                versionText += ' (latest)';
            }
            versionElement.textContent = versionText;
        }

        // 显示更新提示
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
        console.warn('Could not fetch version information:', error);
        const versionElement = document.getElementById('current-version');
        if (versionElement && versionElement.textContent === 'Loading...') {
            versionElement.textContent = 'Unknown';
        }
    }
}

// 页面加载时获取版本信息
fetchAndDisplayVersion();

async function fetchStatus() {
    try {
        const r = await fetch('/api/status'); if (!r.ok) return;
        const d = await r.json();
        const prevQueue = (state.campaign_queue || []).join(',');
        const prevCamp = state.farmer?.campaign || '';
        state.farmer = d.farmer;
        state.campaign_queue = d.campaign_queue || [];
        renderTargetFilter();
        const queueChanged = prevQueue !== state.campaign_queue.join(',');
        if (queueChanged) renderInventory();
        if (Object.keys(state.campaigns).length && (queueChanged || prevCamp !== (state.farmer?.campaign || ''))) {
            renderProgress();
        }
        const running = d.farmer?.status === 'RUNNING';
        document.getElementById('status-text').textContent = running ? t('header.running') : t('header.stopped');
        document.getElementById('status-text').className = running ? 'status-running' : 'status-stopped';

        // Cookie status
        const cs = document.getElementById('cookie-status');
        cs.textContent = d.authenticated ? t('main.cookies.valid') : t('main.cookies.invalid');
        cs.className = 'cookie-status ' + (d.authenticated ? 'valid' : 'invalid');

        // Channels
        renderChannels(d.priorities || []);

        // Current streamer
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

        // Logs
        if (d.farmer?.logs) renderLogs(d.farmer.logs);
    } catch (e) { console.warn('fetchStatus:', e); }
}

async function fetchCampaigns(force = false) {
    try {
        const r = await fetch('/api/campaigns'); if (!r.ok) return;
        const d = await r.json();
        const key = JSON.stringify(d.campaigns || []);
        if (!force && key === state.lastCampaignsKey) return;
        state.lastCampaignsKey = key;
        state.campaigns = {};
        (d.campaigns || []).forEach(c => { state.campaigns[c.id] = c; });
        renderInventory();
        renderProgress();
        renderTargetFilter();
    } catch (e) { console.warn('fetchCampaigns:', e); }
}

async function fetchProfile(force = false) {
    try {
        const r = await fetch('/api/profile');
        if (!r.ok) return;
        const p = await r.json();
        const key = JSON.stringify(p);
        if (!force && key === state.lastProfileKey) return;
        state.lastProfileKey = key;
        state.profile = p;
        renderProfile();
    } catch (e) { console.warn('fetchProfile:', e); }
}

function renderTargetFilter() {
    const pill = document.getElementById('target-games-pill');
    if (!pill) return;
    const queue = state.campaign_queue || [];
    const head = queue[0] ? state.campaigns[queue[0]] : null;
    const key = `${state.lang}|${queue.join(',')}|${head?.name || ''}`;
    if (key === state.lastFilterKey) return;
    state.lastFilterKey = key;
    pill.innerHTML = '';
    if (!queue.length) { pill.style.display = 'none'; return; }
    pill.style.display = 'inline-flex';
    const campName = head ? head.name : queue[0];
    const label = queue.length > 1
        ? t('main.pill.queue', {count: queue.length, name: campName})
        : t('main.pill.locked', {name: campName});
    pill.appendChild(el('span', {}, label));
    pill.appendChild(makeIconBtn('close', 'pill-clear-btn', t('main.pill.clear_queue'), () => queueAction('clear')));
}

async function selectCampaignToMine(campaignId) {
    try {
        const r = await fetch('/api/mine_campaign', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({campaign_id: campaignId || ''}),
        });
        if (r.ok) {
            const res = await r.json();
            state.campaign_queue = res.campaign_queue || [];
            renderTargetFilter();
            renderInventory();
            renderProgress();
            setTimeout(() => { fetchStatus(); fetchCampaigns(true); }, 800);
        }
    } catch (e) { console.warn('selectCampaignToMine:', e); }
}

async function queueAction(action, campaignId = '', direction = '') {
    try {
        const r = await fetch('/api/queue', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({action, campaign_id: campaignId, direction}),
        });
        if (r.ok) {
            const res = await r.json();
            state.campaign_queue = res.campaign_queue || [];
            renderTargetFilter();
            renderInventory();
            renderProgress();
            setTimeout(() => { fetchStatus(); fetchCampaigns(true); }, 800);
        }
    } catch (e) { console.warn('queueAction:', e); }
}

function renderProfile() {
    const box = document.getElementById('profile-card');
    if (!box) return;
    const p = state.profile;
    if (!p || p.level == null) {
        box.style.display = 'none';
        return;
    }
    box.style.display = 'block';
    box.innerHTML = '';

    const top = el('div', {class: 'profile-top'});
    if (p.badge_url) {
        const badgeImg = makeImg(p.badge_url, 'Level ' + p.level, 'profile-badge-img');
        top.appendChild(badgeImg);
    }
    const info = el('div', {class: 'profile-meta'});
    const titleRow = el('div', {class: 'profile-title-row'});
    titleRow.appendChild(el('strong', {}, t('main.profile.level', {level: p.level})));
    if (p.username) {
        titleRow.appendChild(el('span', {class: 'profile-username'}, p.username));
    }
    if (p.streak != null) {
        titleRow.appendChild(el('span', {class: 'profile-streak'}, '🔥 ' + t('main.profile.streak', {days: p.streak})));
    }
    info.appendChild(titleRow);

    const progXp = Number(p.progress_xp || 0);
    const toNext = Number(p.xp_to_next_level || 0);
    const levelTotal = progXp + toNext;
    const pct = levelTotal > 0 ? ((progXp / levelTotal) * 100) : 0;

    info.appendChild(el('div', {class: 'profile-xp-text'}, t('main.profile.xp', {
        current: progXp.toLocaleString(),
        total: levelTotal.toLocaleString(),
        pct: pct.toFixed(1),
    })));
    top.appendChild(info);
    box.appendChild(top);

    const bar = el('div', {class: 'xp-bar'});
    bar.appendChild(el('div', {class: 'xp-fill', style: `width:${Math.min(100, pct)}%`}));
    box.appendChild(bar);

    if (p.total_xp != null) {
        box.appendChild(el('div', {class: 'profile-total-xp'}, t('main.profile.total_xp', {total: Number(p.total_xp).toLocaleString()})));
    }

    const challenges = Array.isArray(p.challenges) ? p.challenges : [];
    if (challenges.length) {
        const chWrap = el('div', {class: 'daily-challenges-list'});
        challenges.forEach(ch => {
            const row = el('div', {class: 'daily-ch-row'});
            const left = el('div', {class: 'daily-ch-left'});
            if (ch.thumbnail_url) {
                left.appendChild(makeImg(ch.thumbnail_url, ch.name, 'daily-ch-icon'));
            }
            const meta = el('div', {class: 'daily-ch-meta'});
            meta.appendChild(el('div', {class: 'daily-ch-name'}, ch.name));
            meta.appendChild(el('div', {class: 'daily-ch-sub'}, `${ch.progress || 0} / ${ch.threshold || 0} min`));
            left.appendChild(meta);
            row.appendChild(left);

            const status = String(ch.status || '').toLowerCase();
            if (status === 'claimed') {
                const label = ch.rarity ? `✓ ${ch.rarity}` : `✓ ${t('inv.claimed')}`;
                row.appendChild(el('span', {class: 'daily-ch-badge claimed'}, label));
            } else if ((ch.threshold || 0) > 0 && (ch.progress || 0) >= ch.threshold) {
                const btn = el('button', {class: 'mine-camp-btn active'}, t('inv.claim'));
                btn.onclick = async () => {
                    btn.disabled = true;
                    btn.textContent = '...';
                    const r = await fetch('/api/claim_challenge', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({challenge_id: ch.id}),
                    });
                    if (r.ok) fetchProfile(true);
                    else { btn.disabled = false; btn.textContent = t('inv.claim'); }
                };
                row.appendChild(btn);
            } else {
                const pct = ch.threshold > 0 ? Math.min(100, Math.round(((ch.progress || 0) / ch.threshold) * 100)) : 0;
                row.appendChild(el('span', {class: 'daily-ch-badge'}, `${pct}%`));
            }
            chWrap.appendChild(row);
        });
        box.appendChild(chWrap);
    }
}

async function fetchSettings() {
    try {
        const r = await fetch('/api/settings'); if (!r.ok) return;
        const d = await r.json();
        state.lang = d.language || 'en';
        state.dark_mode = d.dark_mode !== false;
        state.proxy = d.proxy || '';
        state.auto_claim = d.auto_claim !== false;
        // Apply dark mode
        document.body.classList.toggle('dark-mode', state.dark_mode);
        document.getElementById('dark-mode').checked = state.dark_mode;
        // Apply language selector (fall back to 'en' if saved code is no longer in dropdown)
        const langSelect = document.getElementById('language');
        if (langSelect) {
            const valid = [...langSelect.options].some(o => o.value === state.lang);
            if (!valid) state.lang = 'en';
            langSelect.value = state.lang;
        }
        // Apply proxy input
        const proxyInput = document.getElementById('proxy-input');
        if (proxyInput) proxyInput.value = state.proxy;
        // Apply auto-claim
        const autoClaimCheckbox = document.getElementById('auto-claim');
        if (autoClaimCheckbox) autoClaimCheckbox.checked = state.auto_claim;
        await loadLanguage(state.lang);
        applyI18n();
    } catch (e) { console.warn('fetchSettings:', e); }
}

async function saveSettings(partial) {
    try {
        const r = await fetch('/api/settings', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(partial)
        });
        if (r.ok) {
            const d = await r.json();
            // Update local state
            Object.assign(state, {
                lang: d.settings.language || state.lang,
                dark_mode: d.settings.dark_mode !== false,
                proxy: d.settings.proxy || '',
                auto_claim: d.settings.auto_claim !== false,
            });
        }
        return r.ok;
    } catch (e) { return false; }
}

// ==================== Render: Channels ====================
function renderChannels(priorities) {
    const container = document.getElementById('channels-list');
    const activeStreamer = state.farmer?.current_streamer || '';
    const activeCampaign = state.farmer?.campaign || '';
    const key = `${state.lang}|${activeStreamer}|${activeCampaign}|${(priorities || []).join(',')}`;
    if (key === state.lastChannelsKey) return;
    state.lastChannelsKey = key;

    container.innerHTML = '';

    if (activeStreamer) {
        const liveDiv = el('div', {class:'channel-item watching online'});
        const row = el('div', {class:'channel-live-row'});
        row.appendChild(el('span', {class:'channel-name'}, '● ' + activeStreamer));
        row.appendChild(el('span', {class:'channel-live-badge'}, t('main.channels.watching')));
        liveDiv.appendChild(row);
        if (activeCampaign) {
            liveDiv.appendChild(el('div', {class:'channel-campaign-sub'}, activeCampaign));
        }
        container.appendChild(liveDiv);
    }

    if (!priorities.length && !activeStreamer) {
        container.appendChild(el('p', {class:'empty-message'}, t('main.channels.no_channels')));
        return;
    }
    priorities.forEach(name => {
        if (name === activeStreamer) return;
        const div = el('div', {class:'channel-item'});
        div.appendChild(el('div', {class:'channel-name'}, name));
        container.appendChild(div);
    });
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
    ['No suitable streamers found. Retrying in 60s...', 'log.no_streamers'],
    ['Farmer stopped.', 'log.farmer_stopped'],
    ['Stop requested.', 'log.stop_requested'],
    ['Failed to get connection token.', 'log.token_fail'],
    ['Warning: Could not get livestream_id, using channel_id as fallback', 'log.livestream_fallback'],
    ['Campaign complete! Switching to next...', 'log.campaign_done_next'],
    ['Campaign ended. Switching to next...', 'log.campaign_ended'],
    ['✓ Claimed reward successfully!', 'log.claim_ok'],
    ['✗ Claim failed', 'log.claim_fail'],
];

const LOG_PATTERN_KEYS = [
    [/Smart priority: (\d+) Team drops, (\d+) General drops/, 'log.smart_priority', ['team', 'general']],
    [/Found Team streamer: (\S+) \(live\) → (.+)/, 'log.found_team', ['user', 'camp']],
    [/No Team streamers live, falling back to random (.+) streamer/, 'log.fallback_random', ['cat']],
    [/Farming: (\S+) \[([^\]]+)\]/, 'log.farming', ['user', 'mode']],
    [/Found livestream_id: (\d+)/, 'log.found_livestream', ['id']],
    [/Priority streamer (\S+) is live!/, 'log.priority_live', ['user']],
    [/No progress on (\S+) for 5 min, switching streamer\.\.\./, 'log.stall_switch', ['user']],
    [/(\S+) (.+), switching streamer\.\.\./, 'log.streamer_switch', ['user', 'reason']],
    [/Auto-claiming reward ([^.]+)\.\.\./, 'log.auto_claiming', ['id']],
    [/Auto-claiming daily challenge: (.+)\.\.\./, 'log.challenge_claiming', ['name']],
    [/✓ Claimed daily challenge: (.+)!/, 'log.challenge_ok', ['name']],
    [/✗ Daily challenge claim failed: (.+)/, 'log.challenge_fail', ['name']],
    [/Queued campaign finished\/ended: (.+) — moving on\./, 'log.queue_item_done', ['name']],
    [/✗ Reward (\S+)\.\.\. needs a linked (\S+) account — not retrying automatically/, 'log.claim_blocked', ['id', 'provider']],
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

// ==================== Render: Progress ====================
function renderProgress() {
    // 1. Queued head > 2. Currently farmed campaign > 3. First active campaign
    const currentCampaign = state.farmer?.campaign;
    let active = null;
    const headId = (state.campaign_queue || [])[0];
    if (headId) {
        const locked = state.campaigns[headId];
        if (locked && locked.status === 'active') active = locked;
    }
    if (!active && currentCampaign) {
        active = Object.values(state.campaigns).find(c => c.name === currentCampaign && c.status === 'active');
    }
    if (!active) active = Object.values(state.campaigns).find(c => c.status === 'active');
    const noDrop = document.getElementById('no-drop-message');
    const dropInfo = document.getElementById('drop-info');
    if (!active) {
        noDrop.style.display = 'block';
        dropInfo.style.display = 'none';
        renderHomeCampaigns(null);
        return;
    }

    noDrop.style.display = 'none'; dropInfo.style.display = 'block';
    document.getElementById('drop-name').textContent = active.name;
    document.getElementById('drop-game').textContent = active.category?.name || '';

    const catThumb = document.getElementById('drop-cat-thumb');
    if (catThumb) {
        if (active.category?.image_url) {
            catThumb.src = imgUrl(active.category.image_url);
            catThumb.style.display = 'block';
            catThumb.onerror = () => { catThumb.style.display = 'none'; };
        } else {
            catThumb.style.display = 'none';
        }
    }

    // Check if all rewards are complete using campaign-level progress_units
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
            document.getElementById('progress-text').textContent = t('main.progress.minutes', {current: campaignUnits, required: nextReward.required_units});
            if (nextRow) {
                nextRow.innerHTML = '';
                nextRow.style.display = 'flex';
                if (nextReward.image_url) {
                    nextRow.appendChild(makeImg(nextReward.image_url, nextReward.name, 'reward-badge-thumb'));
                }
                nextRow.appendChild(el('span', {}, t('main.progress.next_reward', {name: nextReward.name || 'Reward'})));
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
    list.innerHTML = '';
    const queue = state.campaign_queue || [];

    const queuedCamps = queue
        .map(cid => state.campaigns[cid])
        .filter(c => c && c.status === 'active');

    const fallbackCamps = Object.values(state.campaigns).filter(c => c.status === 'active' && !queue.includes(c.id));

    const allToShow = [...queuedCamps, ...fallbackCamps];
    if (!allToShow.length) return;

    const titleText = queuedCamps.length
        ? `${t('main.progress.active_campaigns')} (${t('main.progress.queued', {count: queuedCamps.length})})`
        : t('main.progress.active_campaigns');
    list.appendChild(el('div', {class: 'home-campaigns-title'}, titleText));

    allToShow.forEach(c => {
        const qIdx = queue.indexOf(c.id);
        const item = el('div', {class: 'home-camp-item' + (c.id === activeId ? ' is-current' : '')});
        const topRow = el('div', {class: 'home-camp-top'});
        const left = el('div', {class: 'home-camp-left'});
        if (c.category?.image_url) {
            left.appendChild(makeImg(c.category.image_url, c.name, 'home-camp-cat-img'));
        }
        const meta = el('div', {class: 'home-camp-meta'});
        const titleLine = qIdx >= 0 ? `#${qIdx + 1} ${c.name}` : c.name;
        meta.appendChild(el('div', {class: 'home-camp-name'}, titleLine));
        const units = c.progress_units || 0;
        const maxReq = Math.max(0, ...(c.rewards || []).map(r => r.required_units || 0));
        meta.appendChild(el('div', {class: 'home-camp-sub'}, `${c.category?.name || ''} • ${units} / ${maxReq} min`));
        left.appendChild(meta);
        topRow.appendChild(left);

        if (qIdx >= 0) {
            const ctrls = el('div', {class: 'queue-ctrls'});
            ctrls.appendChild(makeIconBtn('up', 'q-btn', t('main.progress.move_up'), () => queueAction('move', c.id, 'up'), qIdx === 0));
            ctrls.appendChild(makeIconBtn('down', 'q-btn', t('main.progress.move_down'), () => queueAction('move', c.id, 'down'), qIdx >= queuedCamps.length - 1));
            ctrls.appendChild(makeIconBtn('close', 'q-btn q-remove', t('main.progress.remove_queue'), () => queueAction('remove', c.id)));
            topRow.appendChild(ctrls);
        }
        item.appendChild(topRow);

        const badges = el('div', {class: 'home-camp-badges'});
        (c.rewards || []).forEach(r => {
            const done = r.claimed || (r.required_units > 0 && units >= r.required_units);
            const wrap = el('div', {class: 'home-badge-chip' + (done ? ' done' : ''), title: `${r.name} (${r.required_units} min)`});
            if (r.image_url) {
                wrap.appendChild(makeImg(r.image_url, r.name, 'home-badge-icon'));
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
    const finished = c.total_drops > 0 && c.claimed_drops === c.total_drops;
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
    if (!all.length) { container.appendChild(el('p', {class:'empty-message'}, t('inv.empty'))); return; }
    if (!filtered.length) { container.appendChild(el('p', {class:'empty-message'}, t('inv.no_match'))); return; }

    filtered.forEach(camp => {
        const card = el('div', {class:'campaign-card'});

        // Header
        const header = el('div', {class:'campaign-header'});
        const gameDiv = el('div', {class:'campaign-game'});
        gameDiv.appendChild(el('span', {class:'campaign-game-name'}, camp.category?.name || ''));
        const priorityLabel = camp.priority === 'specific' ? t('inv.priority.team') : t('inv.priority.general');
        gameDiv.appendChild(el('span', {class:'campaign-badge priority'}, priorityLabel));
        gameDiv.appendChild(el('span', {class:'campaign-badge ' + (camp.status || '')}, t('inv.status.' + camp.status, {}, camp.status)));
        header.appendChild(gameDiv);
        const nameRow = el('div', {class:'campaign-name-row'});
        nameRow.appendChild(el('div', {class:'campaign-name-link'}, camp.name));
        if (camp.status === 'active') {
            const queue = state.campaign_queue || [];
            const qIdx = queue.indexOf(camp.id);
            const isHead = qIdx === 0;
            const btns = el('div', {class: 'camp-action-btns'});

            const mineBtn = el('button', {class: 'mine-camp-btn' + (isHead ? ' active' : '')}, isHead ? t('inv.mining') : t('inv.mine'));
            mineBtn.onclick = (e) => {
                e.stopPropagation();
                if (isHead) queueAction('remove', camp.id);
                else selectCampaignToMine(camp.id);
            };
            btns.appendChild(mineBtn);

            if (!isHead) {
                const inQ = qIdx > 0;
                const qBtn = el('button', {class: 'mine-camp-btn' + (inQ ? ' queued' : '')}, inQ ? `#${qIdx + 1} ×` : t('inv.queue_add'));
                qBtn.onclick = (e) => {
                    e.stopPropagation();
                    queueAction(inQ ? 'remove' : 'add', camp.id);
                };
                btns.appendChild(qBtn);
            }
            nameRow.appendChild(btns);
        }
        header.appendChild(nameRow);
        if (camp.organization?.name) {
            header.appendChild(el('div', {class:'campaign-org'}, camp.organization.name));
        }
        card.appendChild(header);

        // Channels
        if (camp.channels && camp.channels.length) {
            card.appendChild(el('div', {class:'campaign-channels'}, '📺 ' + camp.channels.join(', ')));
        }

        // Status line
        const st = el('div', {class:'campaign-status'});
        const totalRewards = camp.total_drops || camp.rewards?.length || 0;
        const claimedCount = camp.claimed_drops || 0;
        const unclaimedCount = totalRewards - claimedCount;
        if (camp.status === 'upcoming') {
            st.appendChild(el('span', {}, t('inv.upcoming_info', {count: totalRewards})));
        } else if (camp.status === 'expired') {
            if (unclaimedCount === 0 && totalRewards > 0) {
                st.appendChild(el('span', {}, t('inv.expired_all_claimed', {total: totalRewards})));
            } else {
                // 过期且有未领取奖励，显示"X / Y 未领取 · 未完成"
                st.appendChild(el('span', {}, t('inv.unclaimed_not_completed', {claimed: claimedCount, total: totalRewards})));
            }
        } else {
            // 如果没有任何奖励被领取，显示"X / Y 未领取 · 未完成"
            if (claimedCount === 0 && totalRewards > 0) {
                st.appendChild(el('span', {}, t('inv.unclaimed_not_completed', {claimed: claimedCount, total: totalRewards})));
            } else {
                st.appendChild(el('span', {}, t('inv.claimed_of', {claimed: claimedCount, total: totalRewards})));
            }
        }
        card.appendChild(st);

        // Timing
        if (camp.status === 'active' && camp.ends_at)
            card.appendChild(el('div', {class:'campaign-timing'}, t('inv.ends', {time: new Date(camp.ends_at).toLocaleString()})));
        else if (camp.status === 'upcoming' && camp.starts_at)
            card.appendChild(el('div', {class:'campaign-timing'}, t('inv.starts', {time: new Date(camp.starts_at).toLocaleString()})));

        // Rewards
        const drops = el('div', {class:'campaign-drops'});
        (camp.rewards || []).forEach(r => {
            const item = el('div', {class:'drop-item' + (r.claimed ? ' claimed' : '')});
            const rh = el('div', {class:'drop-item-header'});
            rh.appendChild(el('strong', {}, r.name));
            item.appendChild(rh);

            // Use campaign-level progress_units, cap at required for each reward
            const campUnits = camp.progress_units || 0;
            const effectiveProgress = r.claimed ? r.required_units : Math.min(campUnits, r.required_units || 0);
            const pct = r.required_units ? Math.min(100, Math.round((effectiveProgress / r.required_units) * 100)) : 0;
            const bar = el('div', {class:'progress-bar'});
            bar.appendChild(el('div', {class:'progress-fill', style:`width:${pct}%`}));
            item.appendChild(bar);
            item.appendChild(el('div', {}, t('inv.progress_unit', {current: effectiveProgress, required: r.required_units||0, pct: pct})));

            if (r.claimed) {
                item.appendChild(el('div', {class:'claimed-text'}, '✓ ' + t('inv.claimed')));
            } else if (pct >= 100) {
                const btn = el('button', {class:'claim-btn'}, t('inv.claim'));
                btn.onclick = async (e) => {
                    e.stopPropagation();
                    btn.disabled = true; btn.textContent = '...';
                    try {
                        const resp = await fetch('/api/claim', {method:'POST', headers:{'Content-Type':'application/json'},
                            body: JSON.stringify({campaign_id: camp.id, reward_id: r.id})});
                        if (resp.ok) { btn.textContent = '✓'; btn.classList.add('claimed'); fetchCampaigns(); }
                        else {
                            let d = {}; try { d = await resp.json(); } catch {}
                            if (d.needs_account) {
                                btn.textContent = '🔗 ' + d.needs_account;
                                btn.title = t('inv.claim_needs_account', {provider: d.needs_account});
                            } else {
                                btn.textContent = '✗';
                                setTimeout(() => { btn.textContent = t('inv.claim'); btn.disabled = false; }, 2000);
                            }
                        }
                    } catch { btn.textContent = t('inv.claim'); btn.disabled = false; }
                };
                item.appendChild(btn);
            }
            drops.appendChild(item);
        });
        card.appendChild(drops);
        container.appendChild(card);
    });
    updateGameDropdown();
}

function updateGameDropdown() {
    const games = [...new Set(Object.values(state.campaigns).map(c => c.category?.name).filter(Boolean))].sort();
    const dropdown = document.getElementById('game-dropdown-list');
    if (!dropdown) return;
    dropdown.innerHTML = '';
    games.forEach(name => {
        const isSelected = selectedGames.includes(name);
        const item = el('div', {class:'dropdown-item' + (isSelected ? ' selected' : '')});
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
        const tag = el('div', {class:'game-tag'});
        tag.appendChild(el('span', {class:'game-tag-name'}, name));
        const btn = el('button', {class:'game-tag-remove'}, '×');
        btn.onclick = (e) => { e.stopPropagation(); selectedGames.splice(selectedGames.indexOf(name), 1); updateGameTags(); renderInventory(); };
        tag.appendChild(btn); container.appendChild(tag);
    });
}

// ==================== Event Listeners ====================
document.addEventListener('DOMContentLoaded', async () => {
    // Language selector
    document.getElementById('language').onchange = async (e) => {
        state.lang = e.target.value;
        state.lastLogKey = '';
        state.lastFilterKey = '';
        state.lastChannelsKey = '';
        await loadLanguage(state.lang);
        applyI18n();
        renderTargetFilter();
        renderProfile();
        renderProgress();
        renderInventory();
        fetchStatus();
        await saveSettings({language: state.lang});
    };

    // Dark mode
    document.getElementById('dark-mode').onchange = async (e) => {
        state.dark_mode = e.target.checked;
        document.body.classList.toggle('dark-mode', state.dark_mode);
        localStorage.setItem('darkMode', state.dark_mode);
        await saveSettings({dark_mode: state.dark_mode});
    };
    if (localStorage.getItem('darkMode') !== 'false') document.body.classList.add('dark-mode');
    document.getElementById('dark-mode').checked = document.body.classList.contains('dark-mode');

    // Auto-claim checkbox
    const autoClaimEl = document.getElementById('auto-claim');
    if (autoClaimEl) {
        autoClaimEl.onchange = async (e) => {
            state.auto_claim = e.target.checked;
            await saveSettings({auto_claim: state.auto_claim});
        };
    }

    // Kick Cookies (write-only paste or file upload)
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
                    cookiesResult.textContent = t('set.cookies.cleared');
                    cookiesResult.className = 'verify-result success';
                    fetchStatus();
                    fetchCampaigns(true);
                    fetchProfile(true);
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

    // Proxy input
    const proxyInput = document.getElementById('proxy-input');
    const proxySaveBtn = document.getElementById('proxy-save-btn');
    const proxyTestBtn = document.getElementById('proxy-test-btn');
    const proxyTestResult = document.getElementById('proxy-test-result');

    if (proxySaveBtn && proxyInput) {
        proxySaveBtn.addEventListener('click', async () => {
            state.proxy = proxyInput.value.trim();
            await saveSettings({proxy: state.proxy});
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
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({proxy: proxyUrl}),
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

    // Refresh button
    document.getElementById('btn-refresh-campaigns')?.addEventListener('click', () => { fetchCampaigns(true); fetchProfile(true); });

    // Start/Stop
    document.getElementById('start-btn')?.addEventListener('click', () => fetch('/api/start', {method:'POST'}).then(fetchStatus));
    document.getElementById('stop-btn')?.addEventListener('click', () => fetch('/api/stop_farmer', {method:'POST'}).then(fetchStatus));
    document.getElementById('reload-btn')?.addEventListener('click', () => { fetchStatus(); fetchCampaigns(true); fetchProfile(true); });

    // Inventory filters
    ['filter-active','filter-upcoming','filter-expired','filter-finished'].forEach(id => {
        document.getElementById(id)?.addEventListener('change', renderInventory);
    });
    document.getElementById('clear-filters-btn')?.addEventListener('click', () => {
        ['filter-active','filter-upcoming','filter-expired','filter-finished'].forEach(id => { const el = document.getElementById(id); if(el) el.checked = false; });
        selectedGames = []; updateGameTags(); renderInventory();
    });

    // Game search
    const search = document.getElementById('inventory-game-search');
    if (search) {
        search.addEventListener('focus', () => { document.getElementById('game-dropdown-list').style.display = 'block'; });
        document.addEventListener('click', (e) => { if (!e.target.closest('.game-dropdown-container')) document.getElementById('game-dropdown-list').style.display = 'none'; });
    }

    // Initial fetch (load English fallback + saved language before first render)
    await loadLanguage('en');
    await fetchSettings();
    applyI18n();
    fetchStatus().then(() => fetchCampaigns(true));
    fetchProfile();

    // Polling
    setInterval(fetchStatus, 5000);
    setInterval(fetchCampaigns, 30000);
    setInterval(fetchProfile, 60000);
});
