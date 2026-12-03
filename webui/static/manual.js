// KickHarvest - Manual game selection
// Loaded AFTER app.js. It reuses app.js globals (selectedGames, updateGameTags, renderInventory, applyI18n):
//  - Inventory game dropdown selection (order = priority) is persisted as `manual_games`
//  - the saved list is restored on page load
//  - a hint explains what the current mode will do
(function () {
    'use strict';

    const TXT = {
        en: {
            hint: 'Manual mode · mining in this order: {games}. When their watch time is finished (or nothing is live), Smart takes over.',
            empty: 'Manual mode · pick the game(s) to mine from the dropdown (selection order = priority). With no game selected, Smart is used.',
            note: 'Manual: pick game(s) in the Inventory tab (order = priority). If none is selected, or their watch time is finished, Smart Priority takes over.',
        },
        tr: {
            hint: 'Manuel mod · şu sırayla kazılıyor: {games}. İzleme süreleri tamamlanınca (veya canlı yayın yoksa) Smart devreye girer.',
            empty: 'Manuel mod · kazılacak oyun(lar)ı açılır listeden seçin (seçim sırası = öncelik). Oyun seçilmezse Smart kullanılır.',
            note: 'Manuel: oyun(lar)ı Inventory sekmesinden seçin (sıra = öncelik). Hiçbiri seçilmezse veya izleme süreleri tamamlanırsa Smart Priority devreye girer.',
        },
        es: {
            hint: 'Modo manual · minando en este orden: {games}. Al completar el tiempo de visualización (o si no hay directos), toma el control Smart.',
            empty: 'Modo manual · elige el/los juego(s) en el menú desplegable (orden de selección = prioridad). Sin juegos seleccionados se usa Smart.',
            note: 'Manual: elige juego(s) en la pestaña Inventory (orden = prioridad). Si no hay ninguno, o terminó su tiempo, se usa Smart Priority.',
        },
        pt: {
            hint: 'Modo manual · minerando nesta ordem: {games}. Quando o tempo de exibição terminar (ou nada estiver ao vivo), o Smart assume.',
            empty: 'Modo manual · escolha o(s) jogo(s) no menu suspenso (ordem de seleção = prioridade). Sem jogo selecionado, o Smart é usado.',
            note: 'Manual: escolha jogo(s) na aba Inventory (ordem = prioridade). Se nenhum for escolhido, ou o tempo acabar, o Smart Priority assume.',
        },
        ar: {
            hint: 'الوضع اليدوي · التعدين بهذا الترتيب: {games}. عند اكتمال وقت المشاهدة (أو عدم وجود بث مباشر) يتولى الوضع الذكي.',
            empty: 'الوضع اليدوي · اختر اللعبة (الألعاب) من القائمة المنسدلة (ترتيب الاختيار = الأولوية). بدون اختيار يُستخدم الوضع الذكي.',
            note: 'يدوي: اختر اللعبة (الألعاب) من تبويب Inventory (الترتيب = الأولوية). إذا لم تُختر أي لعبة أو اكتمل وقتها يتولى Smart Priority.',
        },
        zh: {
            hint: '手动模式 · 按此顺序挖掘: {games}。观看时长完成（或无人直播）后将切换到智能模式。',
            empty: '手动模式 · 请在下拉框中选择要挖掘的游戏（选择顺序 = 优先级）。未选择游戏时使用智能模式。',
            note: '手动: 在 Inventory 标签页选择游戏（顺序 = 优先级）。未选择或观看时长完成后，将使用智能优先级。',
        },
    };

    function tx(key, params) {
        const lang = (typeof state !== 'undefined' && state.lang) || 'en';
        let s = (TXT[lang] && TXT[lang][key]) || TXT.en[key] || key;
        Object.entries(params || {}).forEach(([k, v]) => { s = s.replaceAll('{' + k + '}', v); });
        return s;
    }

    let loaded = false;       // never save before the server list has been restored
    let lastSynced = '[]';
    let saveTimer = null;

    const currentStrategy = () =>
        document.querySelector('input[name="mining_strategy"]:checked')?.value || 'smart_priority';
    const snapshot = () => JSON.stringify(selectedGames);

    function updateHint() {
        const note = document.getElementById('manual-strategy-note');
        if (note) note.textContent = tx('note');

        const hint = document.getElementById('manual-hint');
        if (!hint) return;
        if (currentStrategy() !== 'manual') { hint.style.display = 'none'; return; }
        hint.style.display = 'block';
        hint.textContent = selectedGames.length
            ? tx('hint', { games: selectedGames.join(' > ') })
            : tx('empty');
    }

    async function syncNow() {
        saveTimer = null;
        const snap = snapshot();
        if (!loaded || snap === lastSynced) return;
        try {
            const r = await fetch('/api/settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ manual_games: JSON.parse(snap) }),
            });
            if (r.ok) lastSynced = snap;
        } catch (e) {
            console.warn('manual.js: could not save manual_games', e);
        }
    }

    function scheduleSync() {
        if (!loaded || snapshot() === lastSynced) return;
        clearTimeout(saveTimer);
        saveTimer = setTimeout(syncNow, 600);
    }

    // Every selection change in app.js ends with renderInventory(); hook it to persist the list.
    const originalRender = window.renderInventory;
    window.renderInventory = function () {
        const result = originalRender.apply(this, arguments);
        updateHint();
        scheduleSync();
        return result;
    };

    // applyI18n runs at the end of fetchSettings() (radio restored) and on language change.
    const originalApplyI18n = window.applyI18n;
    window.applyI18n = function () {
        const result = originalApplyI18n.apply(this, arguments);
        updateHint();
        return result;
    };

    async function loadManualGames() {
        try {
            const r = await fetch('/api/settings');
            if (!r.ok) return;
            const d = await r.json();
            const games = Array.isArray(d.manual_games) ? d.manual_games.filter(g => typeof g === 'string') : [];
            selectedGames.splice(0, selectedGames.length, ...games);
            lastSynced = snapshot();
            loaded = true;
            updateGameTags();
            window.renderInventory();
        } catch (e) {
            console.warn('manual.js: could not load manual_games', e);
        }
    }

    function init() {
        document.querySelectorAll('input[name="mining_strategy"]').forEach(radio => {
            radio.addEventListener('change', updateHint);
        });
        updateHint();
        loadManualGames();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
