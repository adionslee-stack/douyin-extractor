// ======== 粒子背景 ========
function initParticles() {
    const container = document.getElementById('particles');
    if (!container) return;
    const count = 30;
    for (let i = 0; i < count; i++) {
        const p = document.createElement('div');
        p.className = 'particle';
        p.style.left = Math.random() * 100 + '%';
        p.style.animationDuration = (5 + Math.random() * 15) + 's';
        p.style.animationDelay = (Math.random() * 10) + 's';
        container.appendChild(p);
    }
}
initParticles();

// ======== 状态 ========
let currentResult = null;
let isTranscribing = false;

// ======== 剪贴板 ========
async function pasteFromClipboard() {
    try {
        const text = await navigator.clipboard.readText();
        document.getElementById('urlInput').value = text;
        showToast('已从剪贴板粘贴', 'success');
    } catch {
        showToast('无法读取剪贴板，请手动粘贴', 'error');
    }
}

// ======== 两阶段提取 ========
async function startExtract() {
    const input = document.getElementById('urlInput');
    const btn = document.getElementById('extractBtn');
    const url = input.value.trim();

    if (!url) {
        showToast('请输入抖音分享链接', 'error');
        input.focus();
        return;
    }

    btn.disabled = true;
    setLoading(true, '正在解析页面...');

    try {
        // ---- 第一阶段：快速提取基本信息 ----
        const resp1 = await fetch('/api/extract', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url }),
        });
        const data = await resp1.json();

        if (data.error) {
            showToast(data.error, 'error');
            setLoading(false);
            btn.disabled = false;
            return;
        }

        currentResult = data;
        renderResult(data, true); // show transcript as loading
        document.getElementById('resultCard').hidden = false;
        document.getElementById('resultCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
        updateHistoryBadge();

        // ---- 第二阶段：Whisper 语音识别 ----
        setLoading(true, '写入中...');
        isTranscribing = true;
        updateTranscriptStatus('loading');

        try {
            const resp2 = await fetch('/api/transcribe', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ url }),
            });
            const data2 = await resp2.json();

            if (!data2.error) {
                currentResult = data2;
                renderResult(data2, false);
            } else {
                // Whisper failed, update transcript status
                updateTranscriptStatus('error', data2.error);
            }
        } catch (err) {
            updateTranscriptStatus('error', err.message);
        } finally {
            isTranscribing = false;
        }

        showToast('提取完成', 'success');
    } catch (err) {
        showToast('请求失败: ' + err.message, 'error');
    } finally {
        setLoading(false);
        btn.disabled = false;
    }
}

// 回车提取
document.getElementById('urlInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') startExtract();
});

function setLoading(show, msg) {
    const btn = document.getElementById('extractBtn');
    btn.querySelector('.btn-text').hidden = show;
    const loadingEl = btn.querySelector('.btn-loading');
    loadingEl.hidden = !show;
    if (msg) {
        document.getElementById('loadingMsg').textContent = msg;
    }
}

// ======== 渲染结果 ========
function renderResult(data, transcriptLoading) {
    const body = document.getElementById('resultBody');
    const footer = document.getElementById('resultFooter');
    const sections = [];

    // 1. 视频标题
    if (data.title) {
        sections.push(makeSection('title', '视频标题', 'book', data.title, 'title-text'));
    }

    // 2. 视频话题 (hashtags 标签)
    if (data.hashtags && data.hashtags.length) {
        const tagsHtml = `<div class="hashtags-container">${data.hashtags.map(tag => `<span class="hashtag-tag">#${esc(tag)}</span>`).join('')}</div>`;
        sections.push(makeSection('hashtags', '视频话题', 'hash', tagsHtml, '', true));
    } else {
        // fallback: 从原始描述中解析 #话题
        const rawDesc = data.raw_desc || data.description || '';
        const fallbackTags = [];
        const tagMatches = rawDesc.match(/#[^\s#\uff03]+/g);
        if (tagMatches) {
            tagMatches.forEach(t => fallbackTags.push(t.replace(/^#/, '')));
        }
        if (fallbackTags.length) {
            const tagsHtml = `<div class="hashtags-container">${fallbackTags.map(tag => `<span class="hashtag-tag">#${esc(tag)}</span>`).join('')}</div>`;
            sections.push(makeSection('hashtags', '视频话题', 'hash', tagsHtml, '', true));
        } else {
            sections.push(makeSection('hashtags', '视频话题', 'hash', '<span class="hashtag-empty">无话题标签</span>', '', true));
        }
    }

    // 3. 口播文案 (Whisper 或 描述回退)
    sections.push(`<div class="result-section section-transcript" id="transcriptSection">
        <div class="section-header">
            <div class="section-icon">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M12 2a3 3 0 0 0-3 3v14a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v4a7 7 0 0 1-7 7"/><path d="M8 21a7 7 0 0 1-7-7v-4"/></svg>
            </div>
            <span>口播文案</span>
            <span class="transcript-source" id="transcriptSource"></span>
            <div class="section-actions">
                <button class="copy-mini" id="transcriptCopyBtn" onclick="copySection('transcriptContent')">复制</button>
            </div>
        </div>
        <div class="section-value transcript-value" id="transcriptContent">${renderTranscriptContent(data, transcriptLoading)}</div>
    </div>`);

    // 4. 互动数据
    const stats = [
        { emoji: '❤️', num: formatNumber(data.digg_count), label: '点赞' },
        { emoji: '💬', num: formatNumber(data.comment_count), label: '评论' },
        { emoji: '🔁', num: formatNumber(data.share_count), label: '分享' },
        { emoji: '⭐', num: formatNumber(data.collect_count), label: '收藏' },
    ];
    sections.push(`<div class="result-section section-stats">
        <div class="section-header">
            <div class="section-icon">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M18 20V10"/><path d="M12 20V4"/><path d="M6 20v-6"/></svg>
            </div>
            <span>互动数据</span>
        </div>
        <div class="stats-grid">${stats.map(s =>
            `<div class="stat-item"><span class="stat-emoji">${s.emoji}</span><span class="stat-num">${s.num}</span><span class="stat-label">${s.label}</span></div>`
        ).join('')}</div>
    </div>`);

    // 5. 创作者信息
    if (data.author) {
        const avatar = data.author_avatar
            ? `<img class="author-avatar" src="${esc(data.author_avatar)}" alt="avatar" onerror="this.style.display='none'">`
            : `<div class="author-avatar" style="display:flex;align-items:center;justify-content:center;background:rgba(59,130,246,0.1);color:#93c5fd;font-size:1.2rem;font-weight:700;">${data.author[0]}</div>`;
        const authorHtml = `<div class="author-info">
            ${avatar}
            <div class="author-details">
                <div class="author-name">${esc(data.author)}</div>
                ${data.author_id ? `<div class="author-id">@${esc(data.author_id)}</div>` : ''}
                ${data.author_signature ? `<div class="author-signature">${esc(data.author_signature)}</div>` : ''}
            </div>
        </div>`;
        sections.push(makeSection('author', '创作者信息', 'user', authorHtml, '', true));
    }

    // 6. 发布时间 & 视频ID
    const metaItems = [];
    if (data.publish_time) metaItems.push(`<span class="meta-item"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg><span>${esc(data.publish_time)}</span></span>`);
    if (data.video_id) metaItems.push(`<span class="meta-item"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg><span>ID: ${esc(data.video_id)}</span></span>`);
    if (data.duration) metaItems.push(`<span class="meta-item"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="6" x2="12" y2="12"/><line x1="16" y1="12" x2="12" y2="12"/></svg><span>${formatDuration(data.duration)}</span></span>`);

    if (metaItems.length) {
        sections.push(`<div class="result-meta">${metaItems.join('')}</div>`);
    }

    // 7. AI 相似口播
    if (data.similar_scripts && data.similar_scripts.length) {
        const similarHtml = `<div class="similar-grid">${data.similar_scripts.map((s, i) => {
            const lines = s.text.split('\n').filter(l => l.trim());
            const textHtml = lines.map(l => `<p class="similar-line">${esc(l)}</p>`).join('');
            return `<div class="similar-card">
                <div class="similar-style">${esc(s.style)}</div>
                <div class="similar-text" id="similarText${i}">${textHtml}</div>
                <button class="copy-mini similar-copy" onclick="copyTextById('similarText${i}')">复制</button>
            </div>`;
        }).join('')}</div>`;
        sections.push(makeSection('similar', 'AI 相似口播', 'bulb', similarHtml, '', true));
    }

    body.innerHTML = sections.join('');
    footer.hidden = false;

    // Initialize transcript copy button
    const tcb = document.getElementById('transcriptCopyBtn');
    if (tcb) tcb.onclick = () => copySection('transcriptContent');
}

function renderTranscriptContent(data, loading) {
    if (loading && isTranscribing) {
        return `<div class="transcript-loading">
            <div class="whisper-spinner">
                <div class="whisper-wave"></div>
                <div class="whisper-wave"></div>
                <div class="whisper-wave"></div>
                <div class="whisper-wave"></div>
                <div class="whisper-wave"></div>
            </div>
            <p>写入中...</p>
            <span>正在下载视频并通过云端模型提取口播文案</span>
        </div>`;
    }

    const transcript = data.transcript || '';
    if (!transcript) {
        return `<div class="transcript-empty">未提取到口播文案</div>`;
    }

    // 按段落拆分，每段渲染为 <p> 标签
    const paragraphs = transcript.split(/\n\n+/).filter(p => p.trim());
    if (paragraphs.length > 1) {
        return paragraphs.map(p => `<p class="transcript-para">${esc(p)}</p>`).join('');
    }
    return esc(transcript);
}

function updateTranscriptStatus(status, errorMsg) {
    const content = document.getElementById('transcriptContent');
    const source = document.getElementById('transcriptSource');
    if (!content) return;

    if (status === 'loading') {
        content.innerHTML = `<div class="transcript-loading">
            <div class="whisper-spinner">
                <div class="whisper-wave"></div><div class="whisper-wave"></div><div class="whisper-wave"></div><div class="whisper-wave"></div><div class="whisper-wave"></div>
            </div>
            <p>写入中...</p>
            <span>正在下载视频并通过云端模型提取口播文案</span>
        </div>`;
        if (source) { source.textContent = '识别中'; source.className = 'transcript-source tag-loading'; }
    } else if (status === 'error') {
        content.innerHTML = `<div class="transcript-empty">
            <p>${esc(currentResult.transcript || '') || '语音识别失败'}</p>
            <div class="transcript-note">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
                语音识别未成功：${esc(errorMsg || '')}。以上为视频描述文案。
            </div>
        </div>`;
        if (source) { source.textContent = '描述回退'; source.className = 'transcript-source tag-warn'; }
    }

    // Update copy button
    const btn = document.getElementById('transcriptCopyBtn');
    if (btn) btn.onclick = () => copySection('transcriptContent');
}

function makeSection(type, label, icon, content, extraClass, isHtml) {
    const icons = {
        'book': '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/><line x1="12" y1="6" x2="18" y2="6"/><line x1="12" y1="10" x2="18" y2="10"/></svg>',
        'file-text': '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>',
        'mic': '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M12 2a3 3 0 0 0-3 3v14a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v4a7 7 0 0 1-7 7"/><path d="M8 21a7 7 0 0 1-7-7v-4"/></svg>',
        'user': '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>',
        'bulb': '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M12 2a10 10 0 1 0 10 10H12V2z"/><path d="M12 2a10 10 0 0 1 10 10"/></svg>',
        'hash': '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><line x1="4" y1="9" x2="20" y2="9"/><line x1="4" y1="15" x2="20" y2="15"/><line x1="10" y1="3" x2="8" y2="21"/><line x1="16" y1="3" x2="14" y2="21"/></svg>',
    };
    const iconHtml = icons[icon] || '';
    const isNonCopy = ['author', 'similar'].includes(type);
    const copyBtn = !isNonCopy ? `<button class="copy-mini" onclick="copySection('sectionContent_${type}')">复制</button>` : '';

    if (isHtml) {
        return `<div class="result-section section-${type}">
            <div class="section-header">
                <div class="section-icon">${iconHtml}</div>
                <span>${label}</span>
                <div class="section-actions">${copyBtn}</div>
            </div>
            <div class="section-content" id="sectionContent_${type}">${content}</div>
        </div>`;
    }

    return `<div class="result-section section-${type}">
        <div class="section-header">
            <div class="section-icon">${iconHtml}</div>
            <span>${label}</span>
            <div class="section-actions">${copyBtn}</div>
        </div>
        <div class="section-value ${extraClass || ''}" id="sectionContent_${type}">${esc(content)}</div>
    </div>`;
}

// ======== 工具函数 ========
function formatNumber(n) {
    if (!n || n === 0) return '0';
    if (n >= 100000000) return (n / 100000000).toFixed(1).replace(/\.0$/, '') + '亿';
    if (n >= 10000) return (n / 10000).toFixed(1).replace(/\.0$/, '') + '万';
    return n.toLocaleString();
}

function formatDuration(sec) {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return m + ':' + String(s).padStart(2, '0');
}

function esc(str) {
    if (!str) return '';
    return str.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

// ======== 复制功能 ========
function copySection(id) {
    const el = document.getElementById(id);
    if (!el) return;
    const text = el.innerText || el.textContent || '';
    copyToClipboard(text.trim());
}

function copyTextById(id) {
    const el = document.getElementById(id);
    if (!el) return;
    const text = el.innerText || el.textContent || '';
    copyToClipboard(text.trim());
}

async function copyAll() {
    if (!currentResult) return;
    const lines = [];
    if (currentResult.title) lines.push('【视频标题】', currentResult.title, '');
    if (currentResult.hashtags && currentResult.hashtags.length) {
        lines.push('【视频话题】', currentResult.hashtags.map(t => '#' + t).join(' '), '');
    }
    if (currentResult.transcript) lines.push('【口播文案】', currentResult.transcript, '');
    if (currentResult.author) lines.push('【创作者】' + currentResult.author, '');
    if (currentResult.publish_time) lines.push('【发布时间】' + currentResult.publish_time, '');
    if (currentResult.digg_count !== undefined) {
        lines.push('【互动数据】');
        lines.push('点赞: ' + formatNumber(currentResult.digg_count));
        lines.push('评论: ' + formatNumber(currentResult.comment_count));
        lines.push('分享: ' + formatNumber(currentResult.share_count));
        lines.push('收藏: ' + formatNumber(currentResult.collect_count));
        lines.push('');
    }
    if (currentResult.similar_scripts && currentResult.similar_scripts.length) {
        lines.push('【AI相似口播】');
        currentResult.similar_scripts.forEach(s => {
            lines.push('[' + s.style + '] ' + s.text, '');
        });
    }
    await copyToClipboard(lines.join('\n'));
}

async function copyToClipboard(text) {
    try {
        await navigator.clipboard.writeText(text);
        showToast('已复制到剪贴板', 'success');
    } catch {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
        showToast('已复制到剪贴板', 'success');
    }
}

// ======== Toast ========
function showToast(msg, type) {
    const toast = document.getElementById('toast');
    toast.textContent = msg;
    toast.className = 'toast ' + (type || 'success');
    toast.hidden = false;
    setTimeout(() => {
        toast.classList.add('hiding');
        setTimeout(() => { toast.hidden = true; toast.classList.remove('hiding'); }, 300);
    }, 2500);
}

// ======== 关闭结果 ========
function closeResult() {
    document.getElementById('resultCard').hidden = true;
    document.getElementById('resultFooter').hidden = true;
    currentResult = null;
    isTranscribing = false;
}

// ======== 历史记录 ========
let historyData = [];

async function loadHistory() {
    try {
        const resp = await fetch('/api/history');
        historyData = await resp.json();
        renderHistory();
        updateHistoryBadge();
    } catch {}
}

function renderHistory() {
    const list = document.getElementById('historyList');
    if (!historyData.length) {
        list.innerHTML = `<div class="empty-state">
            <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" opacity="0.3">
                <circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/>
            </svg>
            <p>暂无提取记录</p>
            <span>粘贴链接开始提取吧</span>
        </div>`;
        return;
    }

    list.innerHTML = historyData.map(h => {
        const title = h.title || h.description || '未命名视频';
        return `<div class="history-item" onclick="restoreHistory('${h.id}')">
            <div class="history-item-main">
                <span class="history-title">${esc(title.slice(0, 40))}${title.length > 40 ? '...' : ''}</span>
                <div class="history-item-meta">
                    <span>${esc(h.author || '未知作者')}</span>
                    <span>${h.saved_at || ''}</span>
                </div>
            </div>
            <button class="history-delete" onclick="event.stopPropagation(); deleteHistoryItem('${h.id}')">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
            </button>
        </div>`;
    }).join('');
}

function updateHistoryBadge() {
    const badge = document.getElementById('historyBadge');
    if (badge) badge.textContent = historyData.length;
}

function toggleHistory() {
    const panel = document.getElementById('historyPanel');
    const overlay = document.getElementById('overlay');
    const isOpen = panel.classList.contains('open');
    if (isOpen) {
        panel.classList.remove('open');
        overlay.hidden = true;
    } else {
        loadHistory();
        panel.classList.add('open');
        overlay.hidden = false;
    }
}

async function restoreHistory(id) {
    const item = historyData.find(h => h.id === id);
    if (!item) return;
    currentResult = item;
    isTranscribing = false;
    renderResult(item, false);
    document.getElementById('resultCard').hidden = false;
    document.getElementById('resultCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
    toggleHistory();
}

async function deleteHistoryItem(id) {
    try {
        await fetch('/api/history/' + id, { method: 'DELETE' });
        historyData = historyData.filter(h => h.id !== id);
        renderHistory();
        updateHistoryBadge();
    } catch {}
}

async function clearAllHistory() {
    if (!historyData.length) return;
    if (!confirm('确定要清空所有历史记录吗？')) return;
    try {
        await fetch('/api/history', { method: 'DELETE' });
        historyData = [];
        renderHistory();
        updateHistoryBadge();
    } catch {}
}

// ======== 初始化 ========
loadHistory();
