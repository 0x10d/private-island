(() => {
  'use strict';

  const API_BASE = 'http://127.0.0.1:8765';
  const appbarEl = document.getElementById('appbar');
  const mainEl = document.getElementById('main');
  const actionbarEl = document.getElementById('actionbar');
  const sheetRoot = document.getElementById('sheet-root');
  const toastEl = document.getElementById('toast');

  const appState = {
    route: null,
    data: null,
    health: null,
    sheetOpen: false,
    loadSeq: 0,
    selectedReportId: null,
    pendingNo: null,
    toastTimer: null,
    lastError: null,
  };

  // ---------------------------------------------------------------- small DOM helpers

  function h(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs && attrs.nodeType) {
      children.unshift(attrs);
      attrs = {};
    }
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key === 'value') node.value = value;
      else if (key === 'checked') node.checked = Boolean(value);
      else if (key === 'disabled') node.disabled = Boolean(value);
      else if (key === 'selected') node.selected = Boolean(value);
      else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2).toLowerCase(), value);
      else if (value === true) node.setAttribute(key, '');
      else node.setAttribute(key, String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child.nodeType ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function button(label, cls, onClick, disabled = false) {
    const b = h('button', { class: cls, type: 'button' }, label);
    if (disabled) b.disabled = true;
    if (onClick) {
      b.addEventListener('click', async () => {
        if (b.disabled) return;
        b.disabled = true;
        try {
          await onClick();
        } catch (err) {
          showToast(err && err.message ? err.message : String(err), 'error');
        } finally {
          if (b.isConnected) b.disabled = disabled;
        }
      });
    }
    return b;
  }

  function field(label, control, hint) {
    return h(
      'div',
      { class: 'field' },
      h('label', {}, label),
      control,
      hint ? h('div', { class: 'hint' }, hint) : null,
    );
  }

  function emptyState(text) {
    return h('div', { class: 'empty' }, text);
  }

  // ---------------------------------------------------------------- API + toast

  async function api(path, options = {}) {
    const opts = { method: options.method || 'GET', headers: { Accept: 'application/json' } };
    if (options.body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(options.body);
    }
    let res;
    try {
      res = await fetch(API_BASE + '/api' + path, opts);
    } catch (err) {
      const error = new Error('连不上本地后端，可能还在启动，或 App 已被系统暂停。');
      error.network = true;
      throw error;
    }
    let data = null;
    try {
      data = await res.json();
    } catch (err) {
      data = null;
    }
    if (!res.ok) {
      const error = new Error(data && data.error ? data.error : `请求失败（HTTP ${res.status}）`);
      error.status = res.status;
      throw error;
    }
    return data || {};
  }

  function showToast(message, type = 'info') {
    if (appState.toastTimer) clearTimeout(appState.toastTimer);
    toastEl.textContent = message;
    toastEl.className = 'toast show' + (type === 'error' ? ' error' : '');
    appState.toastTimer = setTimeout(() => {
      toastEl.className = 'toast';
    }, type === 'error' ? 4600 : 2800);
  }

  function ensureKey() {
    if (appState.health && appState.health.has_key) return true;
    showToast('还没有保存 API Key。', 'error');
    go('#/settings');
    return false;
  }

  // ---------------------------------------------------------------- time/format

  function formatTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    if (d.toDateString() === now.toDateString()) return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function formatDay(iso) {
    if (!iso) return '';
    return String(iso).slice(0, 10);
  }

  function formatSize(bytes) {
    if (!bytes) return '0 KB';
    if (bytes < 1024) return `${bytes} B`;
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }

  function clip(text, limit) {
    const s = String(text || '').replace(/\s+/g, ' ').trim();
    return s.length <= limit ? s : s.slice(0, limit - 1) + '…';
  }

  // ---------------------------------------------------------------- routing

  function parseRoute() {
    const raw = location.hash.replace(/^#\/?/, '');
    const [pathPart, queryPart = ''] = raw.split('?');
    const parts = pathPart
      .split('/')
      .filter(Boolean)
      .map((part) => {
        try {
          return decodeURIComponent(part);
        } catch (err) {
          return part;
        }
      });
    const params = new URLSearchParams(queryPart);
    if (!parts.length) return { name: 'home', params };
    if (parts[0] === 'board' && parts[1]) return { name: 'board', id: parts[1], params };
    if (parts[0] === 'thread' && parts[1]) return { name: 'thread', id: parts[1], params };
    if (parts[0] === 'reports') return { name: 'reports', params };
    if (parts[0] === 'styles') return { name: 'styles', params };
    if (parts[0] === 'me') return { name: 'me', params };
    if (parts[0] === 'settings') return { name: 'settings', params };
    return { name: 'home', params };
  }

  function go(hash) {
    if (location.hash === hash) {
      onRouteChange();
    } else {
      location.hash = hash;
    }
  }

  function onRouteChange() {
    appState.route = parseRoute();
    appState.data = null;
    appState.lastError = null;
    appState.selectedReportId = null;
    appState.pendingNo = null;
    if (appState.route.name === 'thread') {
      const rawNo = appState.route.params.get('no');
      appState.pendingNo = rawNo ? Number(rawNo) : null;
    }
    closeSheet(true);
    loadAndRender(false);
  }

  async function fetchRoute(route) {
    switch (route.name) {
      case 'home':
        return api('/boards');
      case 'board':
        return api('/boards/' + encodeURIComponent(route.id));
      case 'thread':
        return api('/threads/' + encodeURIComponent(route.id));
      case 'reports': {
        const boardId = route.params.get('board') || '';
        return api('/reports' + (boardId ? '?board_id=' + encodeURIComponent(boardId) : ''));
      }
      case 'styles':
        return api('/styles');
      case 'me':
        return api('/me');
      case 'settings':
        return api('/settings');
      default:
        return {};
    }
  }

  async function loadAndRender(background = false) {
    const route = appState.route;
    if (!route) return;
    const seq = ++appState.loadSeq;
    if (!background) renderLoading();
    try {
      const [data, health] = await Promise.all([
        fetchRoute(route),
        api('/health').catch(() => appState.health),
      ]);
      if (seq !== appState.loadSeq) return;
      appState.data = data;
      appState.health = health || appState.health;
      appState.lastError = null;
      const keepScroll = background ? mainEl.scrollTop : 0;
      renderRoute(route);
      if (background) mainEl.scrollTop = keepScroll;
      afterRenderRoute(route);
    } catch (err) {
      if (seq !== appState.loadSeq) return;
      appState.lastError = err;
      if (!background || !appState.data) {
        renderFatal(err);
      }
      // background poll failures keep the current screen; the next poll retries.
    }
  }

  function renderLoading() {
    renderAppbar({ title: '私人群岛', subtitle: '正在打开…' });
    clear(mainEl);
    mainEl.append(emptyState('正在连接本地后端…'));
    renderActions([]);
  }

  function renderFatal(err) {
    renderAppbar({ title: '私人群岛', subtitle: '连接失败' });
    clear(mainEl);
    const card = h('div', { class: 'card error-card' },
      h('div', { class: 'title' }, err.network ? '本地后端还没响应' : '载入失败'),
      h('div', { class: 'preview' }, err.message || String(err)),
      h('div', { class: 'notice' }, '如果刚打开 App，请稍等一两秒再重试。'),
      button('重试', 'action-btn primary', () => loadAndRender(false)),
    );
    mainEl.append(card);
    renderActions([]);
  }

  function setMain(node) {
    clear(mainEl);
    mainEl.append(node);
  }

  function renderRoute(route) {
    switch (route.name) {
      case 'board':
        renderBoard(appState.data);
        break;
      case 'thread':
        renderThread(appState.data);
        break;
      case 'reports':
        renderReports(appState.data);
        break;
      case 'styles':
        renderStyles(appState.data);
        break;
      case 'me':
        renderMe(appState.data);
        break;
      case 'settings':
        renderSettings(appState.data);
        break;
      default:
        renderHome(appState.data);
    }
  }

  function afterRenderRoute(route) {
    if (route.name !== 'thread') return;
    if (appState.pendingNo === null) return;
    const no = appState.pendingNo;
    const target = mainEl.querySelector(`.post-card[data-no="${no}"]`);
    if (target) {
      appState.pendingNo = null;
      setTimeout(() => scrollToPost(no), 60);
    } else if (appState.data && appState.data.posts && appState.data.posts.length > 0) {
      appState.pendingNo = null;
      showToast(`没有找到 No.${no}，它可能已经被删除。`, 'error');
    }
  }

  // ---------------------------------------------------------------- shared chrome

  function renderAppbar({ title, subtitle = '', back = null }) {
    clear(appbarEl);
    if (back) {
      appbarEl.append(
        h('button', { class: 'back-btn', type: 'button', 'aria-label': '返回', onClick: () => go(back) }, '‹'),
      );
    }
    appbarEl.append(
      h('div', { class: 'bar-main' },
        h('div', { class: 'bar-title' }, title || '私人群岛'),
        subtitle ? h('div', { class: 'bar-sub' }, subtitle) : null,
      ),
    );
    const health = appState.health;
    const chip = h(
      'div',
      { class: 'status-chip' + (health && health.has_key ? '' : ' warn'), role: 'button', tabindex: '0' },
      !health ? '连接中' : health.has_key ? 'AI 就绪' : '未设 Key',
    );
    chip.addEventListener('click', () => go('#/settings'));
    appbarEl.append(chip);
  }

  function renderActions(buttons) {
    clear(actionbarEl);
    if (!buttons.length) {
      actionbarEl.style.display = 'none';
      return;
    }
    actionbarEl.style.display = 'flex';
    for (const b of buttons) actionbarEl.append(b);
  }

  function actionButton(label, cls, fn, disabled = false) {
    return button(label, 'action-btn ' + (cls || ''), fn, disabled);
  }

  // ---------------------------------------------------------------- sheets

  function closeSheet(silent = false) {
    if (!appState.sheetOpen && !sheetRoot.firstChild) return;
    appState.sheetOpen = false;
    clear(sheetRoot);
  }

  function openSheet(title, content, actions = []) {
    appState.sheetOpen = true;
    clear(sheetRoot);
    const backdrop = h('div', { class: 'sheet-backdrop' });
    const close = () => closeSheet();
    backdrop.addEventListener('click', (event) => {
      if (event.target === backdrop) close();
    });
    const sheet = h('div', { class: 'sheet', role: 'dialog', 'aria-modal': 'true' },
      h('div', { class: 'sheet-grabber' }),
      h('div', { class: 'sheet-head' },
        h('div', { class: 'sheet-title' }, title),
        h('button', { class: 'sheet-close', type: 'button', 'aria-label': '关闭', onClick: close }, '×'),
      ),
      h('div', { class: 'sheet-content' }, content),
    );
    if (actions && actions.length) {
      sheet.append(h('div', { class: 'sheet-actions' }, actions));
    }
    backdrop.append(sheet);
    sheetRoot.append(backdrop);
  }

  // ---------------------------------------------------------------- rich text / references

  const REF_RE = />>(?:([A-Z0-9]{8})(?:\/No\.(\d+))?|No\.(\d+))/g;

  function buildRichText(text) {
    const frag = document.createDocumentFragment();
    const source = String(text || '');
    let last = 0;
    let match;
    REF_RE.lastIndex = 0;
    while ((match = REF_RE.exec(source)) !== null) {
      if (match.index > last) frag.append(document.createTextNode(source.slice(last, match.index)));
      const local = match[3] !== undefined;
      const token = match[0].slice(2);
      const ref = h('button', { class: 'ref-link' + (local ? ' local' : ''), type: 'button', 'data-ref': token }, match[0]);
      ref.addEventListener('click', (event) => {
        event.preventDefault();
        navigateRef(token);
      });
      frag.append(ref);
      last = match.index + match[0].length;
    }
    if (last < source.length) frag.append(document.createTextNode(source.slice(last)));
    return frag;
  }

  async function navigateRef(token) {
    if (/^No\.\d+$/.test(token)) {
      if (appState.route && appState.route.name === 'thread') scrollToPost(Number(token.slice(3)));
      else showToast('这是串内楼层引用，请在串里点它。', 'error');
      return;
    }
    const match = /^([A-Z0-9]{8})(?:\/No\.(\d+))?$/.exec(token);
    if (!match) return;
    const code = match[1];
    const no = match[2] ? Number(match[2]) : null;
    if (appState.route && appState.route.name === 'thread' && appState.data && appState.data.thread.code === code) {
      scrollToPost(no || 1);
      return;
    }
    try {
      const res = await api('/lookup?code=' + encodeURIComponent(code));
      if (res.kind === 'report' || res.report) {
        // A report has no floors; ignore any /No.N suffix and open the report itself.
        go('#/reports?report=' + encodeURIComponent(res.report.id));
        return;
      }
      go('#/thread/' + encodeURIComponent(res.thread.id) + (no ? '?no=' + no : ''));
    } catch (err) {
      showToast(err.message || '找不到这个串号或周报号。', 'error');
    }
  }

  function scrollToPost(no) {
    const target = mainEl.querySelector(`.post-card[data-no="${no}"]`);
    if (!target) {
      showToast(`No.${no} 不存在，可能已经被删除。`, 'error');
      return;
    }
    mainEl.querySelectorAll('.post-card.target-no').forEach((el) => el.classList.remove('target-no'));
    target.classList.add('target-no');
    target.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  // ---------------------------------------------------------------- home

  function renderHome(data) {
    renderAppbar({ title: '私人群岛', subtitle: '只属于你的 AI 岛民论坛' });
    const frag = document.createDocumentFragment();
    frag.append(
      h('section', { class: 'card hero' },
        h('div', { class: 'eyebrow' }, 'PRIVATE ISLAND · MOBILE'),
        h('h1', {}, '私人群岛'),
        h('p', {}, '岛民住着的论坛，也是你的私人想法记录器。手机版把终端快捷键收进了底部按钮和每楼的操作菜单。'),
        h('div', { class: 'guide' },
          h('b', {}, '首页'), '：点版块进串。底部可新建版块、看周报、管理文风、进入「我」和设置。', h('br'),
          h('b', {}, '串页'), '：底部可以「直接发言」、点「让岛民写」选 1–30 位；岛民楼层有「接着写」按钮；楼里回复了某位岛民，下一批 TA 会先回你。发帖/回复输入框里也能点「接着写」让 AI 续草稿。', h('br'),
          h('b', {}, '引用'), '：正文里高亮的 ', '>>串号/No.楼', ' 可以直接点；', '>>周报号', ' 会跳到对应的周报。',
        ),
      ),
    );
    const boards = (data && data.boards) || [];
    if (!boards.length) {
      frag.append(emptyState('还没有版块。点底部「新版块」创建第一个吧。'));
    } else {
      frag.append(h('div', { class: 'section-title' }, '版块'));
      for (const board of boards) {
        frag.append(
          h('button', {
            class: 'card clickable board-card', type: 'button',
            onClick: () => go('#/board/' + encodeURIComponent(board.id)),
          },
          h('div', { class: 'title' }, board.name,
            board.kind === 'news' ? h('span', { class: 'badge cyan', style: 'margin-left:7px' }, '新闻 RSS') : null),
          h('div', { class: 'preview' }, board.brief || '（还没有简介）'),
          h('div', { class: 'meta' }, `${board.thread_count} 个串 · ${board.stub_count} 个草稿`),
          ),
        );
      }
    }
    setMain(frag);
    renderActions([
      actionButton('＋ 新版块', '', () => openBoardForm(null)),
      actionButton('周报', '', () => go('#/reports')),
      actionButton('文风', '', () => go('#/styles')),
      actionButton('我', '', () => go('#/me')),
      actionButton('设置', '', () => go('#/settings')),
    ]);
  }

  function openBoardForm(board) {
    const nameInput = h('input', { class: 'input', placeholder: '版块名字', value: board ? board.name : '' });
    const briefInput = h('textarea', { class: 'input', placeholder: '这个版块聊什么？' });
    briefInput.value = board ? board.brief : '';
    let promptInput = null;
    const content = h('div', {},
      field('版块名', nameInput),
      field('简介 / 兴趣', briefInput),
    );
    if (board) {
      promptInput = h('textarea', { class: 'input', placeholder: '留空则由 AI 自己写版块设定…' });
      promptInput.value = board.system_prompt || '';
      content.append(field('系统提示词（版块氛围）', promptInput, '留空保存后，AI 可以按新版块名字/简介重写。清空就是让它之后重写。'));
    } else {
      content.append(h('div', { class: 'notice' }, '新版的系统提示词会由 AI 按名字和简介生成。'));
    }
    const save = button('保存', 'action-btn primary', async () => {
      const body = { name: nameInput.value, brief: briefInput.value };
      if (board) {
        body.system_prompt = promptInput.value;
        await api('/boards/' + encodeURIComponent(board.id), { method: 'PUT', body });
        showToast('版块设定已保存。');
      } else {
        await api('/boards', { method: 'POST', body });
        showToast('版块已创建。');
      }
      closeSheet();
      await loadAndRender(false);
    });
    const cancel = button('取消', 'action-btn', () => closeSheet());
    content.append(h('div', { class: 'form-actions' }, save, cancel));
    openSheet(board ? '版块设定' : '新建版块', content);
  }

  // ---------------------------------------------------------------- board

  function renderBoard(data) {
    const board = data.board;
    renderAppbar({
      title: board.name,
      subtitle: board.kind === 'news' ? '新闻版 · RSS' : '版块',
      back: '#/home',
    });
    const frag = document.createDocumentFragment();
    frag.append(
      h('section', { class: 'card' },
        h('div', { class: 'meta' }, h('span', { class: 'badge cyan' }, board.kind === 'news' ? '新闻' : '版块'),
          `${data.threads.length} 个串`),
        h('div', { class: 'preview', style: 'margin-top:8px' }, board.brief || '（还没有简介）'),
        board.system_prompt ? h('div', { class: 'hint', style: 'margin-top:6px;color:#5e768c;font-size:12px' }, `版块设定：${clip(board.system_prompt, 80)}`) : null,
      ),
    );
    const threads = data.threads || [];
    if (!threads.length) {
      frag.append(emptyState('这个版块还没有串。点底部「发新串」，或者让岛民起个头。'));
    } else {
      for (const thread of threads) {
        frag.append(
          h('button', {
            class: 'card clickable thread-card', type: 'button',
            onClick: () => go('#/thread/' + encodeURIComponent(thread.id)),
          },
          h('div', { class: 'title' }, thread.title,
            thread.is_stub ? h('span', { class: 'badge gold', style: 'margin-left:6px' }, '草稿') : null,
            thread.origin === 'rss' ? h('span', { class: 'badge', style: 'margin-left:6px' }, 'RSS') : null),
          h('div', { class: 'preview' }, thread.is_stub ? `引子  ${thread.hook || '（空壳草稿）'}` : `一楼  ${thread.op_body || '（一楼没有正文）'}`),
          h('div', { class: 'meta' },
            thread.author_kind === 'owner' ? '我' : (thread.author_code || '？'),
            `· ${thread.reply_count} 回复`,
            `· ${formatTime(thread.last_activity_at)}`,
            thread.code ? h('span', { class: 'code' }, `串号 ${thread.code}`) : null,
            thread.owner_involved ? h('span', {}, '· 我参与过') : null,
          ),
          ),
        );
      }
    }
    setMain(frag);
    renderActions([
      actionButton('＋ 发新串', 'primary', () => openNewThread(board.id)),
      actionButton('岛民起头', '', async () => {
        if (!ensureKey()) return;
        await api('/boards/' + encodeURIComponent(board.id) + '/ideas', { method: 'POST', body: { count: 2 } });
        showToast('岛民正在想新题…');
        await loadAndRender(true);
      }),
      actionButton('本版周报', '', () => go('#/reports?board=' + encodeURIComponent(board.id))),
      actionButton('版块操作', '', () => openBoardMenu(board, data)),
    ]);
  }

  function openBoardMenu(board, data) {
    const actions = [
      actionButton('版块设定', '', () => { closeSheet(); openBoardForm(board); }),
      actionButton('RSS 订阅', '', () => { closeSheet(); openFeeds(board, data.feeds || []); }),
      actionButton('让 AI 重写版块设定', '', async () => {
        if (!ensureKey()) return;
        await api('/boards/' + encodeURIComponent(board.id) + '/prompt', { method: 'POST', body: { force: true } });
        closeSheet();
        showToast('岛民正在重写版块设定…');
        await loadAndRender(true);
      }),
      actionButton('合并到另一个版块…', '', () => { closeSheet(); openMerge(board); }),
      actionButton('删除这个版块…', 'danger', async () => {
        if (!window.confirm(`确定删除「${board.name}」？\n它里面的串会从所有界面隐藏，数据库里仍保留隐藏副本。确认框之后没有恢复按钮。`)) return;
        await api('/boards/' + encodeURIComponent(board.id), { method: 'DELETE' });
        closeSheet();
        showToast('版块已删除。');
        go('#/home');
      }),
      actionButton('取消', '', () => closeSheet()),
    ];
    openSheet(`「${board.name}」操作`, h('div', { class: 'notice' }, '这里对应原来版块页的 e / f / t / o 等快捷键。'), actions);
  }

  function openFeeds(board, feeds) {
    const content = h('div', {});
    if (!feeds.length) content.append(emptyState('这个版块还没有 RSS 订阅。'));
    for (const feed of feeds) {
      content.append(
        h('div', { class: 'feed-row' },
          h('div', { class: 'feed-main' },
            h('div', { class: 'feed-title' }, feed.title || '（未命名订阅）'),
            h('div', { class: 'feed-url' }, feed.url),
          ),
          button('移除', 'mini-btn danger', async () => {
            if (!window.confirm(`移除订阅「${feed.title || feed.url}」？`)) return;
            await api('/feeds/' + encodeURIComponent(feed.id), { method: 'DELETE' });
            closeSheet();
            showToast('订阅已移除。');
            await loadAndRender(false);
          }),
        ),
      );
    }
    const urlInput = h('input', { class: 'input', placeholder: 'https://… RSS / Atom 订阅地址' });
    content.append(field('添加订阅地址', urlInput));
    const add = button('添加订阅', 'action-btn primary', async () => {
      const url = urlInput.value.trim();
      if (!url) throw new Error('请填写 RSS 地址。');
      await api('/boards/' + encodeURIComponent(board.id) + '/feeds', { method: 'POST', body: { url } });
      closeSheet();
      showToast('已添加订阅，后台会去抓取。');
      await loadAndRender(false);
    });
    content.append(h('div', { class: 'form-actions' }, add, button('关闭', 'action-btn', () => closeSheet())));
    openSheet(`RSS · ${board.name}`, content);
  }

  async function openMerge(board) {
    let boardsData;
    try {
      boardsData = await api('/boards');
    } catch (err) {
      showToast(err.message, 'error');
      return;
    }
    const others = boardsData.boards.filter((b) => b.id !== board.id);
    if (!others.length) {
      showToast('没有其他版块可以合并。', 'error');
      return;
    }
    const select = h('select', { class: 'input' });
    for (const other of others) select.append(h('option', { value: other.id }, other.name));
    const nameInput = h('input', { class: 'input', value: board.name });
    const briefInput = h('textarea', { class: 'input' });
    briefInput.value = board.brief || '';
    const listBox = h('div', { class: 'check-list' });
    const state = { checks: [] };

    async function loadOther() {
      const otherId = select.value;
      listBox.replaceChildren(h('div', { class: 'empty' }, '正在加载两个版块的串…'));
      try {
        const boardData = await api('/boards/' + encodeURIComponent(board.id));
        const otherData = await api('/boards/' + encodeURIComponent(otherId));
        listBox.replaceChildren();
        state.checks = [];
        const all = [...boardData.threads.map((t) => ({ ...t, _board: board.name })), ...otherData.threads.map((t) => ({ ...t, _board: others.find((b) => b.id === otherId).name }))];
        for (const thread of all) {
          const cb = h('input', { type: 'checkbox' });
          cb.checked = Boolean(thread.owner_involved);
          state.checks.push({ id: thread.id, cb, owner: Boolean(thread.owner_involved) });
          listBox.append(h('label', { class: 'check-item' }, cb,
            h('span', {}, h('span', { class: 'ci-title' }, thread.title), h('br'), h('span', { class: 'ci-sub' }, `${thread._board} · ${thread.author_kind === 'owner' ? '我' : (thread.author_code || '？')} · ${thread.reply_count} 回复`))));
        }
        if (!all.length) listBox.append(emptyState('两个版块都没有串。'));
      } catch (err) {
        listBox.replaceChildren(h('div', { class: 'notice red' }, err.message));
      }
    }

    select.addEventListener('change', loadOther);
    const selectAll = (val) => state.checks.forEach((item) => { item.cb.checked = val; });
    const content = h('div', {},
      h('div', { class: 'notice gold' }, '合并会新建一个版块，两个旧版块随即隐藏。默认只勾选你发过或回复过的串；没勾选的串会连同回复一起隐藏。'),
      field('要合并的另一个版块', select),
      field('新版块的名字', nameInput),
      field('新版块的简介', briefInput),
      h('div', { class: 'inline-actions' },
        h('button', { class: 'mini-btn', type: 'button', onClick: () => selectAll(true) }, '全选'),
        h('button', { class: 'mini-btn', type: 'button', onClick: () => selectAll(false) }, '全不选'),
        h('button', { class: 'mini-btn', type: 'button', onClick: () => state.checks.forEach((item) => { item.cb.checked = item.owner; }) }, '只留我参与的')),
      listBox,
    );
    const submit = button('合并所选…', 'action-btn gold', async () => {
      if (!state.checks.length) throw new Error('还没有可合并的串。');
      if (!nameInput.value.trim()) throw new Error('请填写新版块的名字。');
      const ids = state.checks.filter((item) => item.cb.checked).map((item) => item.id);
      if (!window.confirm(`确定合并？\n新版块：「${nameInput.value.trim()}」\n保留 ${ids.length} 个串，其余串会隐藏。`)) return;
      const res = await api('/boards/' + encodeURIComponent(board.id) + '/merge', {
        method: 'POST',
        body: { other_id: select.value, new_name: nameInput.value.trim(), new_brief: briefInput.value.trim(), keep_thread_ids: ids },
      });
      closeSheet();
      showToast('版块已合并。');
      go('#/board/' + encodeURIComponent(res.board.id));
    });
    content.append(h('div', { class: 'form-actions' }, submit, button('取消', 'action-btn', () => closeSheet())));
    openSheet('合并版块', content);
    await loadOther();
  }

  // ---------------------------------------------------------------- compose (new thread / reply)

  function readImageFile(file) {
    return new Promise((resolve, reject) => {
      if (!file) return resolve({});
      if (file.size > 8 * 1024 * 1024) return reject(new Error('图片太大了，单张最多 8MB。'));
      const reader = new FileReader();
      reader.onerror = () => reject(new Error('读取图片失败。'));
      reader.onload = () => {
        const dataUrl = String(reader.result || '');
        const comma = dataUrl.indexOf(',');
        if (comma < 0) return reject(new Error('图片读取结果不正确。'));
        resolve({ image_base64: dataUrl.slice(comma + 1), image_filename: file.name || 'upload.png' });
      };
      reader.readAsDataURL(file);
    });
  }

  function joinDraftContinuation(existing, continuation) {
    const cont = String(continuation || '').trim();
    if (!cont) return existing;
    if (!existing) return cont;
    if (/\s$/.test(existing) || /^\s/.test(cont)) return existing + cont;
    if (/[A-Za-z0-9]$/.test(existing) && /^[A-Za-z0-9]/.test(cont)) return existing + ' ' + cont;
    return existing + cont;
  }

  function draftContinueButton({ input, threadId = null, replyToNo = null }) {
    const label = '接着写';
    const btn = button(label, 'action-btn', async () => {
      const text = input.value;
      if (!text.trim()) throw new Error('先在输入框里写几句话，再让 AI 接着写。');
      if (!ensureKey()) return;
      btn.textContent = '续写中…';
      try {
        const payload = { text };
        if (threadId) payload.thread_id = threadId;
        if (replyToNo !== null && replyToNo !== undefined) payload.reply_to_no = replyToNo;
        const res = await api('/draft_continue', { method: 'POST', body: payload });
        const continuation = String(res.continuation || '').trim();
        if (!continuation) throw new Error('AI 这次没有写出续写，请再试一次。');
        input.value = joinDraftContinuation(input.value, continuation);
        input.focus();
        if (typeof input.setSelectionRange === 'function') {
          const end = input.value.length;
          input.setSelectionRange(end, end);
        }
      } finally {
        if (btn.isConnected) btn.textContent = label;
      }
    });
    return btn;
  }

  function openNewThread(boardId) {
    const titleInput = h('input', { class: 'input', placeholder: '一句话标题，具体一点' });
    const bodyInput = h('textarea', { class: 'input', placeholder: '把此刻的想法写下来……' });
    const fileInput = h('input', { class: 'input', type: 'file', accept: 'image/*' });
    const content = h('div', {},
      h('div', { class: 'dialog-hint' }, '发出后岛民会按节奏自动接话；之后你随时可以让他们写，或者回复某一楼。正文写到一半，可以点「接着写」让 AI 续一小段草稿（不会替你发出）。'),
      field('标题', titleInput),
      field('正文', bodyInput),
      field('图片（可选）', fileInput, '本地图片，PNG/JPEG/GIF/WebP，最大 8MB。AI 看图需要模型支持视觉。'),
    );
    const send = button('发串', 'action-btn primary', async () => {
      const payload = { board_id: boardId, title: titleInput.value, body: bodyInput.value };
      Object.assign(payload, await readImageFile(fileInput.files[0]));
      const res = await api('/threads', { method: 'POST', body: payload });
      closeSheet();
      showToast('已发出。');
      go('#/thread/' + encodeURIComponent(res.thread_id));
    });
    const continueBtn = draftContinueButton({ input: bodyInput });
    content.append(h('div', { class: 'form-actions' }, continueBtn, send, button('取消', 'action-btn', () => closeSheet())));
    openSheet('发新串', content);
  }

  function openReplyCompose(thread, replyToNo = null) {
    const textarea = h('textarea', { class: 'input', placeholder: '写点什么……' });
    const fileInput = h('input', { class: 'input', type: 'file', accept: 'image/*' });
    const content = h('div', {},
      h('div', { class: 'dialog-hint' }, (replyToNo !== null ? `会挂在 No.${replyToNo} 下面。` : '会作为串里的新一楼。') + '写到一半可以点「接着写」让 AI 接下去，草稿不会自动发出。'),
      field('回复正文', textarea),
      field('图片（可选）', fileInput, '本地图片，PNG/JPEG/GIF/WebP，最大 8MB。AI 看图需要模型支持视觉。'),
    );
    const send = button('发送', 'action-btn primary', async () => {
      const payload = { body: textarea.value };
      if (replyToNo !== null) payload.reply_to_no = replyToNo;
      Object.assign(payload, await readImageFile(fileInput.files[0]));
      await api('/threads/' + encodeURIComponent(thread.id) + '/reply', { method: 'POST', body: payload });
      closeSheet();
      showToast('已发送。');
      await loadAndRender(true);
      mainEl.scrollTop = mainEl.scrollHeight;
    });
    const continueBtn = draftContinueButton({ input: textarea, threadId: thread.id, replyToNo });
    content.append(h('div', { class: 'form-actions' }, continueBtn, send, button('取消', 'action-btn', () => closeSheet())));
    openSheet(replyToNo !== null ? `回复 No.${replyToNo}` : '直接发言', content);
  }

  async function requestSpeakerContinue(post, thread) {
    if (!ensureKey()) return;
    await api('/threads/' + encodeURIComponent(thread.id) + '/speaker_continue', {
      method: 'POST',
      body: { post_no: post.no },
    });
    closeSheet();
    showToast(`${post.author_code} 正在接着写 No.${post.no}…`);
    await loadAndRender(true);
  }

  function openSummonSheet(thread, pendingCount = 0) {
    const input = h('input', {
      class: 'input', id: 'summon-count', type: 'number', inputmode: 'numeric',
      min: '1', max: '30', step: '1', value: '3',
    });
    const pendingHint = pendingCount
      ? `有 ${pendingCount} 位岛民正等着回你，他们一定会出现在下一批里。`
      : '本串记住的岛民会被优先叫回来，也可以加入新的岛民。';
    const content = h('div', {},
      h('div', { class: 'dialog-hint' }, '这次想摇多少位岛民来写？每位会写一条新的回复，默认 3 位，最多 30 位。人数越多越慢，也越费额度。'),
      field('岛民数量（1–30）', input, pendingHint),
    );
    const confirm = actionButton('让岛民写', 'primary', async () => {
      const count = Number(input.value);
      if (!Number.isInteger(count) || count < 1 || count > 30) {
        throw new Error('人数需要是 1–30 的整数。');
      }
      await api('/threads/' + encodeURIComponent(thread.id) + '/summon', {
        method: 'POST', body: { count },
      });
      closeSheet();
      showToast(`已请来 ${count} 位岛民来写。`);
      await loadAndRender(true);
    });
    content.append(h('div', { class: 'form-actions' },
      confirm,
      actionButton('取消', '', () => closeSheet()),
    ));
    openSheet('让岛民写', content);
    setTimeout(() => { try { input.focus(); input.select(); } catch (err) { /* ignore */ } }, 60);
  }

  // ---------------------------------------------------------------- thread

  function renderThread(data) {
    const thread = data.thread;
    const posts = data.posts || [];
    renderAppbar({
      title: thread.title,
      subtitle: `串号 ${thread.code}${thread.is_stub ? ' · 草稿' : ''}`,
      back: '#/board/' + encodeURIComponent(thread.board_id),
    });
    const frag = document.createDocumentFragment();
    const cast = data.cast || [];
    const castText = cast.map((member) => {
      let label = member.code;
      if (member.is_op) label += '（楼主）';
      if (member.pending) label += `（待回 No.${member.pending_target_no}）`;
      return label;
    }).join('、');
    const head = h('section', { class: 'card thread-head' },
      h('div', { class: 'thread-code' }, `串号 ${thread.code}`),
      h('div', { class: 'title' }, thread.title,
        thread.is_stub ? h('span', { class: 'badge gold', style: 'margin-left:6px' }, '草稿') : null,
        thread.origin === 'rss' ? h('span', { class: 'badge', style: 'margin-left:6px' }, 'RSS') : null),
      h('div', { class: 'meta', style: 'margin-top:7px' },
        thread.board_name,
        `· 楼主 ${thread.author_kind === 'owner' ? '我' : (thread.author_code || '？')}`,
        `· ${thread.reply_count} 条回复`,
        `· ${formatTime(thread.last_activity_at)}`,
      ),
      thread.op_persona && thread.op_persona.trim()
        ? h('div', { class: 'thread-persona' }, `楼主 ${thread.author_kind === 'owner' ? '我' : thread.author_code} 的临时身份：${thread.op_persona}`)
        : null,
      castText ? h('div', { class: 'thread-cast' }, `本串岛民：${castText}`) : null,
    );
    frag.append(head);
    const status = threadStatusNode(data);
    if (status) frag.append(status);

    if (!posts.length) {
      if (thread.is_stub) {
        frag.append(
          h('div', { class: 'card' },
            h('div', { class: 'title' }, '这是一张还没成形的草稿'),
            h('div', { class: 'preview' }, thread.hook || '（还没有引子）'),
            h('div', { class: 'meta' }, '进入这个串会自动叫岛民把它写成一楼正文和第一批回复。'),
          ),
        );
      } else {
        frag.append(emptyState('还没有回复。点底部「让岛民写」叫几个来。'));
      }
    } else {
      posts.forEach((post) => frag.append(renderPostCard(post, thread)));
    }
    setMain(frag);
    const canOpWrite = !thread.is_stub && thread.author_kind !== 'owner';
    renderActions([
      actionButton('直接发言', '', () => openReplyCompose(thread, null), thread.is_stub),
      actionButton('让岛民写', 'primary', () => {
        if (!ensureKey()) return;
        openSummonSheet(thread, cast.filter((member) => member.pending).length);
      }, thread.is_stub),
      actionButton('楼主开始写', 'gold', async () => {
        if (!ensureKey()) return;
        await api('/threads/' + encodeURIComponent(thread.id) + '/op_continue', { method: 'POST', body: {} });
        showToast('楼主正在以同一个身份接着写…');
        await loadAndRender(true);
      }, !canOpWrite),
      actionButton('本串文风', '', () => openThreadStyle(thread)),
      actionButton('更多', '', () => openThreadMore(data)),
    ]);
  }

  function threadStatusNode(data) {
    const thread = data.thread;
    const state = data.state || {};
    const settingsAuto = data.auto_reply_enabled;
    let text = '';
    let cls = '';
    let extra = null;
    if (!data.ai_ready) {
      text = thread.is_stub
        ? '还没有设置 API Key。设置后草稿才会开始写成正文。'
        : '还没有设置 API Key。到设置里填好 Key，才能叫岛民发言。';
      cls = 'warn';
      extra = button('去设置', 'mini-btn primary', () => go('#/settings'));
    } else if (state.running || state.due) {
      text = '岛民正在写…' + (state.waiting ? `（后面还有 ${state.waiting} 批）` : '');
    } else if (state.waiting) {
      text = `岛民大概会在 ${formatTime(state.next_due_at)} 左右来回复（也可以点底部「让岛民写」）。`;
    } else if (state.failed) {
      text = '上次生成失败：' + clip(state.failed.error || '未知错误', 180);
      cls = 'error';
      extra = button('重试', 'mini-btn', async () => {
        await api('/threads/' + encodeURIComponent(thread.id) + '/retry', { method: 'POST', body: {} });
        showToast('已重排失败的任务。');
        await loadAndRender(true);
      });
    } else if (!thread.is_stub && !thread.initial_generated && !settingsAuto) {
      text = '自动回复已关闭。点底部「让岛民写」可以立刻召唤。';
      cls = 'warn';
    } else if (thread.is_stub) {
      text = '这是一张草稿，岛民会把它写成正文和回复…';
    } else {
      return null;
    }
    const box = h('div', { class: 'card status-card ' + cls }, h('div', {}, text));
    if (extra) box.append(h('div', { class: 'inline-actions' }, extra));
    return box;
  }

  function renderPostCard(post, thread) {
    const card = h('article', { class: 'card post-card' + (post.is_op ? ' op' : ''), 'data-no': post.no });
    const meta = h('div', { class: 'post-meta' });
    meta.append(h('span', { class: 'post-no' }, `No.${post.no}`));
    if (post.is_op) meta.append(h('span', { class: 'badge gold' }, '楼主'));
    const author = post.author_kind === 'owner' ? '我' : post.author_code;
    meta.append(h('span', { class: 'post-author ' + post.author_kind }, author));
    if (post.author_kind === 'resident') meta.append(h('span', { class: 'badge gold' }, '常驻'));
    meta.append(h('span', {}, formatTime(post.created_at)));
    if (post.edited_at) meta.append(h('span', {}, '已编辑'));
    if (post.stance) meta.append(h('span', { style: 'font-style:italic' }, post.stance));
    meta.append(h('span', { class: 'post-id' }, `${thread.code}/No.${post.no}`));
    card.append(meta);

    const refs = [];
    if (post.reply_to_no !== null && post.reply_to_no !== undefined) {
      refs.push(h('button', { class: 'ref-chip', type: 'button', onClick: () => scrollToPost(post.reply_to_no) }, `↳ 回复 No.${post.reply_to_no}`));
    }
    for (const quoted of post.quotes || []) {
      refs.push(h('button', { class: 'ref-chip', type: 'button', onClick: () => scrollToPost(quoted) }, `↳ 引用 No.${quoted}`));
    }
    if (refs.length) card.append(h('div', { class: 'post-refs' }, refs));

    card.append(h('div', { class: 'post-body' }, buildRichText(post.body)));
    for (const image of post.images || []) {
      card.append(h('img', { class: 'post-image', src: API_BASE + image.url, alt: image.filename, loading: 'lazy' }));
      card.append(h('div', { class: 'image-caption' }, `${image.filename} · ${formatSize(image.size)}`));
    }
    const actions = h('div', { class: 'post-actions' });
    if (post.author_kind !== 'owner') {
      actions.append(button('接着写', 'mini-btn gold', () => requestSpeakerContinue(post, thread)));
    }
    actions.append(
      button('回复', 'mini-btn primary', () => {
        closeSheet();
        openReplyCompose(thread, post.no);
      }),
      button('更多', 'mini-btn', () => openPostMenu(post, thread)),
    );
    card.append(actions);
    return card;
  }

  function openThreadMore(data) {
    const thread = data.thread;
    const actions = [];
    if (data.state && data.state.failed) {
      actions.push(actionButton('重试上次失败', '', async () => {
        await api('/threads/' + encodeURIComponent(thread.id) + '/retry', { method: 'POST', body: {} });
        closeSheet();
        showToast('已重排失败的任务。');
        await loadAndRender(true);
      }));
    }
    actions.push(actionButton('这串的岛民列表', '', () => { closeSheet(); openPeople(thread.id); }));
    actions.push(actionButton('复制串号', '', async () => {
      try {
        await navigator.clipboard.writeText(thread.code);
        showToast(`已复制串号 ${thread.code}`);
      } catch (err) {
        showToast(`串号：${thread.code}`);
      }
      closeSheet();
    }));
    actions.push(actionButton('删除整个串…', 'danger', async () => {
      if (!window.confirm(`确定删除「${thread.title}」？\n这串会从所有列表隐藏，楼号不会复用；确认后没有恢复按钮。`)) return;
      await api('/threads/' + encodeURIComponent(thread.id), { method: 'DELETE' });
      closeSheet();
      showToast('串已删除。');
      go('#/board/' + encodeURIComponent(thread.board_id));
    }));
    actions.push(actionButton('取消', '', () => closeSheet()));
    openSheet('串操作', h('div', { class: 'notice' }, `串号 ${thread.code} · 每楼正文里的 >>引用 可以直接点。`), actions);
  }

  function openPostMenu(post, thread) {
    const actions = [];
    if (post.author_kind !== 'owner') {
      actions.push(actionButton('让 TA 接着写', 'gold', () => requestSpeakerContinue(post, thread)));
    }
    actions.push(actionButton('编辑这条发言…', '', () => openEditPost(post, thread)));
    if (post.author_kind !== 'owner') {
      actions.push(actionButton('查看这位岛民', '', () => { closeSheet(); openIdentity(post.author_id); }));
    }
    if (post.no > 1) {
      actions.push(actionButton('删除这条发言…', 'danger', async () => {
        if (!window.confirm(`确定删除 No.${post.no} 这条发言？\n楼号不会重排，也不会复用。`)) return;
        await api('/posts/' + encodeURIComponent(post.id), { method: 'DELETE' });
        closeSheet();
        showToast('发言已删除。');
        await loadAndRender(true);
      }));
    }
    actions.push(actionButton('取消', '', () => closeSheet()));
    openSheet(`No.${post.no} 操作`, h('div', { class: 'dialog-hint' }, '编辑对所有发言可用，包括 AI 或「我」的发言。'), actions);
  }

  function openEditPost(post, thread) {
    const textarea = h('textarea', { class: 'input' });
    textarea.value = post.body;
    const content = h('div', {},
      h('div', { class: 'dialog-hint' }, `正在编辑 ${thread.code}/No.${post.no} · ${post.author_kind === 'owner' ? '我' : post.author_code}`),
      field('正文', textarea),
    );
    const save = button('保存', 'action-btn primary', async () => {
      await api('/posts/' + encodeURIComponent(post.id), { method: 'PUT', body: { body: textarea.value } });
      closeSheet();
      showToast('已保存，会显示「已编辑」。');
      await loadAndRender(true);
    });
    content.append(h('div', { class: 'form-actions' }, save, button('取消', 'action-btn', () => closeSheet())));
    openSheet('编辑发言', content);
  }

  async function openThreadStyle(thread) {
    let data;
    try {
      data = await api('/styles');
    } catch (err) {
      showToast(err.message, 'error');
      return;
    }
    const styles = data.styles || [];
    const defaultStyle = styles.find((s) => s.is_default);
    const select = h('select', { class: 'input' });
    select.append(h('option', { value: '' }, `继承全局默认${defaultStyle ? '（当前：' + defaultStyle.name + '）' : ''}`));
    for (const style of styles) select.append(h('option', { value: style.id }, style.name + (style.builtin ? '' : '（自定义）')));
    select.value = thread.style_id || '';
    const promptInput = h('textarea', { class: 'input', placeholder: '例如：多质疑，少比喻，一次只说一个点…' });
    promptInput.value = thread.style_prompt || '';
    const content = h('div', {},
      field('本串使用的方案', select),
      field('本串追加文风要求', promptInput, '最多 2000 字；会作为硬性要求追加到该方案的提示词后面。'),
      h('div', { class: 'notice' }, '只影响之后的生成，不会自动改写已有的回复。需要的话可以逐楼「编辑」或让楼主续写。'),
    );
    const save = button('保存本串文风', 'action-btn primary', async () => {
      await api('/threads/' + encodeURIComponent(thread.id) + '/style', {
        method: 'PUT', body: { style_id: select.value, style_prompt: promptInput.value },
      });
      closeSheet();
      showToast('本串文风已保存。');
      await loadAndRender(true);
    });
    content.append(h('div', { class: 'form-actions' }, save, button('取消', 'action-btn', () => closeSheet())));
    openSheet('本串文风', content);
  }

  async function openPeople(threadId) {
    let data;
    try {
      data = await api('/threads/' + encodeURIComponent(threadId) + '/identities');
    } catch (err) {
      showToast(err.message, 'error');
      return;
    }
    const list = data.identities || [];
    const content = h('div', {});
    if (!list.length) content.append(emptyState('这串还没有岛民。'));
    for (const ident of list) {
      if (ident.kind === 'owner') continue;
      content.append(
        h('div', { class: 'feed-row' },
          h('div', { class: 'feed-main' },
            h('div', { class: 'feed-title' }, ident.code, ident.kind === 'resident' ? h('span', { class: 'badge gold', style: 'margin-left:6px' }, '常驻') : h('span', { class: 'badge', style: 'margin-left:6px' }, '临时')),
            h('div', { class: 'feed-url' }, clip(ident.bio || ident.voice || '（还没有档案）', 60)),
          ),
          button('档案', 'mini-btn', () => { closeSheet(); openIdentity(ident.id); }),
        ),
      );
    }
    content.append(h('div', { class: 'form-actions' }, button('关闭', 'action-btn', () => closeSheet())));
    openSheet('这串的岛民', content);
  }

  async function openIdentity(identityId) {
    let data;
    try {
      data = await api('/identities/' + encodeURIComponent(identityId));
    } catch (err) {
      showToast(err.message, 'error');
      return;
    }
    const ident = data.identity;
    const isEphemeral = ident.kind === 'ephemeral';
    const content = h('div', {},
      h('div', { class: 'dialog-title' }, ident.code,
        h('span', { class: 'badge ' + (ident.kind === 'resident' ? 'gold' : ''), style: 'margin-left:7px' }, ident.kind === 'resident' ? '常驻岛民' : '临时岛民')),
      h('div', { class: 'meta', style: 'margin:6px 0 10px' }, `${ident.total_posts || 0} 条发言`, ident.kind !== 'owner' ? '· 可留住' : ''),
      h('div', { class: 'notice' }, ident.bio ? ident.bio : (isEphemeral ? '这个代号还没有被留住。留住后它会成为常驻岛民，有档案页，能跨版块发言。' : '这个岛民还没有写简介。')),
    );
    if (ident.traits && ident.traits.length) content.append(field('特征', h('div', {}, ident.traits.join(' · '))));
    if (ident.voice) content.append(field('说话方式', h('div', {}, ident.voice)));
    if (ident.interests && ident.interests.length) content.append(field('兴趣', h('div', {}, ident.interests.join(' · '))));
    if (ident.memory_md) content.append(field('长期记忆', h('div', { class: 'rich-text' }, ident.memory_md)));
    const history = (data.history || []).slice(-6).reverse();
    if (history.length) {
      content.append(h('div', { class: 'section-title' }, '近期发言'));
      for (const item of history) {
        content.append(h('div', { class: 'feed-row' },
          h('div', { class: 'feed-main' },
            h('div', { class: 'feed-title' }, clip(item.thread_title || '（串）', 34) + ' · No.' + item.no),
            h('div', { class: 'feed-url' }, clip(item.body, 70)),
          ),
        ));
      }
    }
    const actions = [];
    if (isEphemeral) {
      actions.push(actionButton('留住这位岛民', 'primary', async () => {
        await api('/identities/' + encodeURIComponent(identityId) + '/promote', { method: 'POST', body: {} });
        closeSheet();
        showToast(`${ident.code} 已成为常驻岛民。`);
        await loadAndRender(true);
      }));
    }
    actions.push(actionButton('关闭', '', () => closeSheet()));
    openSheet('岛民档案', content, actions);
  }

  // ---------------------------------------------------------------- reports

  function renderReports(data) {
    const scope = data.scope || { name: '全岛', board_id: null };
    renderAppbar({
      title: '周报 · ' + scope.name,
      subtitle: '手动生成的内容压缩',
      back: scope.board_id ? '#/board/' + encodeURIComponent(scope.board_id) : '#/home',
    });
    const frag = document.createDocumentFragment();
    let statusText = '按底部「生成本周周报」才会生成最近 7 天的周报。每次生成会先把讨论压缩成统计 + 精选摘录，再请 AI 写成回顾。';
    let statusCls = '';
    if (data.job && (data.job.status === 'queued' || data.job.status === 'running')) {
      statusText = '岛民正在把这一周压缩成周报…';
    } else if (data.job && data.job.status === 'failed') {
      statusText = '上次周报生成失败：' + clip(data.job.error || '未知错误', 180);
      statusCls = 'warn';
    }
    frag.append(h('div', { class: 'card status-card ' + statusCls }, statusText));

    const reports = data.reports || [];
    if (!reports.length) {
      frag.append(emptyState('还没有周报。按底部按钮生成第一份。'));
    } else {
      const wantedReport = appState.route && appState.route.params ? appState.route.params.get('report') : null;
      if (!appState.selectedReportId || !reports.some((r) => r.id === appState.selectedReportId)) {
        appState.selectedReportId = (reports.find((r) => r.id === wantedReport) || reports[0]).id;
      }
      const selected = reports.find((r) => r.id === appState.selectedReportId) || reports[0];
      frag.append(h('div', { class: 'section-title' }, '已保存的周报'));
      for (const report of reports) {
        const active = report.id === selected.id;
        frag.append(
          h('button', {
            class: 'report-item' + (active ? ' selected' : ''), type: 'button',
            onClick: () => {
              appState.selectedReportId = report.id;
              renderRoute(appState.route);
              mainEl.scrollTop = 0;
            },
          },
          h('div', { class: 'report-item-title' }, report.title),
          h('div', { class: 'meta' }, `周报号 ${report.code} · ${report.scope_name} · ${formatDay(report.period_start)} ~ ${formatDay(report.period_end)} · ${formatTime(report.created_at)}`),
          ),
        );
      }
      const stats = selected.stats || {};
      const article = h('article', { class: 'card report-article' },
        h('h2', {}, selected.title),
        h('div', { class: 'meta' }, `周报号 ${selected.code} · ${selected.scope_name} · ${formatDay(selected.period_start)} ~ ${formatDay(selected.period_end)} · 生成于 ${formatTime(selected.created_at)}`),
      );
      const statRow = h('div', { class: 'stats-row' });
      if (stats.posts !== undefined) statRow.append(h('span', { class: 'stat-pill' }, `${stats.posts} 条发言`));
      if (stats.active_threads !== undefined) statRow.append(h('span', { class: 'stat-pill' }, `${stats.active_threads} 个活跃串`));
      if (stats.new_threads !== undefined) statRow.append(h('span', { class: 'stat-pill' }, `${stats.new_threads} 个新串`));
      if (stats.residents_posting !== undefined) statRow.append(h('span', { class: 'stat-pill' }, `${stats.residents_posting} 位常驻发言`));
      if (statRow.childNodes.length) article.append(statRow);
      article.append(h('div', { class: 'report-text' }, buildRichText(selected.body)));
      frag.append(article);
    }
    setMain(frag);
    renderActions([
      actionButton('生成本周周报', 'primary', async () => {
        if (!ensureKey()) return;
        const body = {};
        if (scope.board_id) body.board_id = scope.board_id;
        await api('/reports', { method: 'POST', body });
        showToast('岛民正在整理周报…');
        await loadAndRender(true);
      }),
      actionButton('返回', '', () => go(scope.board_id ? '#/board/' + encodeURIComponent(scope.board_id) : '#/home')),
    ]);
  }

  // ---------------------------------------------------------------- styles

  function renderStyles(data) {
    renderAppbar({ title: '文风方案', subtitle: '管理 AI 的发言风格（提示词预设）', back: '#/home' });
    const frag = document.createDocumentFragment();
    frag.append(h('div', { class: 'notice' }, '这套方案管理的是内置提示词预设，不是第三方插件。每套方案是直接写给岛民的风格要求；每串还可以在串页单独追加要求。'));
    const styles = data.styles || [];
    for (const style of styles) {
      frag.append(
        h('section', { class: 'card style-card' },
          h('div', { class: 'title' }, style.name,
            style.is_default ? h('span', { class: 'badge gold', style: 'margin-left:7px' }, '全局默认') : null,
            style.builtin ? h('span', { class: 'badge', style: 'margin-left:6px' }, '内置') : null),
          h('div', { class: 'instructions' }, style.instructions),
          h('div', { class: 'style-actions' },
            style.is_default ? null : button('设为全局默认', 'mini-btn', async () => {
              await api('/styles/' + encodeURIComponent(style.id) + '/default', { method: 'POST', body: {} });
              showToast(`全局默认已改为「${style.name}」。`);
              await loadAndRender(true);
            }),
            button('编辑', 'mini-btn', () => openStyleForm(style)),
            button('删除', 'mini-btn danger', async () => {
              if (!window.confirm(`确定删除文风方案「${style.name}」？\n使用它的串会回退到全局默认。`)) return;
              await api('/styles/' + encodeURIComponent(style.id), { method: 'DELETE' });
              showToast('方案已删除。');
              await loadAndRender(true);
            }),
          ),
        ),
      );
    }
    setMain(frag);
    renderActions([
      actionButton('＋ 新建方案', 'primary', () => openStyleForm(null)),
      actionButton('返回', '', () => go('#/home')),
    ]);
  }

  function openStyleForm(style) {
    const nameInput = h('input', { class: 'input', placeholder: '方案名称，例如：短句省流' });
    nameInput.value = style ? style.name : '';
    const promptInput = h('textarea', { class: 'input', placeholder: '直接写给岛民的风格要求，例如：多用短句，少用比喻和破折号……' });
    promptInput.value = style ? style.instructions : '';
    const content = h('div', {},
      field('方案名称', nameInput),
      field('风格要求（提示词）', promptInput, '会作为硬性要求，优先级高于氛围描述。'),
    );
    const save = button('保存方案', 'action-btn primary', async () => {
      if (!nameInput.value.trim()) throw new Error('请填写方案名称。');
      if (!promptInput.value.trim()) throw new Error('请填写风格要求。');
      const body = { name: nameInput.value, instructions: promptInput.value };
      if (style) {
        await api('/styles/' + encodeURIComponent(style.id), { method: 'PUT', body });
      } else {
        await api('/styles', { method: 'POST', body });
      }
      closeSheet();
      showToast('文风方案已保存。');
      await loadAndRender(false);
    });
    content.append(h('div', { class: 'form-actions' }, save, button('取消', 'action-btn', () => closeSheet())));
    openSheet(style ? '编辑文风方案' : '新建文风方案', content);
  }

  // ---------------------------------------------------------------- me

  function renderMe(data) {
    renderAppbar({ title: '我', subtitle: '岛主 / 唯一的真人岛民', back: '#/home' });
    const stats = data.stats || {};
    const frag = document.createDocumentFragment();
    frag.append(h('section', { class: 'card hero' },
      h('h1', {}, '我'),
      h('p', {}, data.owner_bio || '（还没有简介。到设置里写一句。）'),
      h('div', { class: 'stats-row', style: 'margin-bottom:0' },
        h('span', { class: 'stat-pill' }, `发串 ${stats.threads || 0}`),
        h('span', { class: 'stat-pill' }, `回复 ${stats.replies || 0}`),
        h('span', { class: 'stat-pill' }, `常驻岛民 ${stats.residents || 0}`),
        h('span', { class: 'stat-pill' }, `逛过 ${stats.visited || 0} 个串`),
      ),
    ));
    if ((data.threads || []).length) {
      frag.append(h('div', { class: 'section-title' }, '我的串'));
      for (const thread of data.threads.slice(0, 20)) {
        frag.append(h('button', { class: 'card clickable', type: 'button', onClick: () => go('#/thread/' + encodeURIComponent(thread.id)) },
          h('div', { class: 'title' }, thread.title),
          h('div', { class: 'meta' }, `${thread.board_name} · ${thread.reply_count} 回复 · ${formatTime(thread.last_activity_at)}`),
        ));
      }
    }
    if ((data.replies || []).length) {
      frag.append(h('div', { class: 'section-title' }, '我的回复'));
      for (const item of data.replies.slice(0, 20)) {
        frag.append(h('button', { class: 'card clickable', type: 'button', onClick: () => go('#/thread/' + encodeURIComponent(item.thread_id) + '?no=' + item.no) },
          h('div', { class: 'title' }, `No.${item.no} · ${item.thread_title}`),
          h('div', { class: 'preview' }, clip(item.body, 90)),
          h('div', { class: 'meta' }, `${item.board_name} · ${formatTime(item.created_at)}`),
        ));
      }
    }
    if ((data.history || []).length) {
      frag.append(h('div', { class: 'section-title' }, '最近逛过'));
      for (const item of data.history.slice(0, 20)) {
        frag.append(h('button', { class: 'report-item', type: 'button', onClick: () => go('#/thread/' + encodeURIComponent(item.thread_id)) },
          h('div', { class: 'report-item-title' }, item.thread_title),
          h('div', { class: 'meta' }, `${item.board_name} · 逛过 ${item.view_count} 次 · ${formatTime(item.visited_at)}`),
        ));
      }
    }
    setMain(frag);
    renderActions([
      actionButton('设置 / 编辑简介', '', () => go('#/settings')),
      actionButton('返回首页', '', () => go('#/home')),
    ]);
  }

  // ---------------------------------------------------------------- settings

  function checkboxRow(id, label, hint) {
    const cb = h('input', { type: 'checkbox', id });
    return {
      input: cb,
      node: h('label', { class: 'check-row' },
        h('span', {}, h('span', { class: 'check-label' }, label), hint ? h('span', { class: 'check-hint' }, hint) : null),
        cb,
      ),
    };
  }

  function renderSettings(data) {
    renderAppbar({ title: '设置', subtitle: 'API、节奏与我的简介', back: '#/home' });
    const s = data.settings || {};
    const keyInput = h('input', { class: 'input', id: 'key', type: 'password', placeholder: data.has_key ? '已保存 Key；留空保持不变' : '粘贴 API Key', autocomplete: 'off' });
    const baseUrlInput = h('input', { class: 'input', id: 'base_url', value: s.base_url || '' });
    const modelInput = h('input', { class: 'input', id: 'model', value: s.model || '' });
    const bioInput = h('textarea', { class: 'input', id: 'owner_bio', placeholder: '一句话介绍自己…' });
    bioInput.value = s.owner_bio || '';
    const avgInput = h('input', { class: 'input', id: 'auto_reply_avg_minutes', type: 'number', inputmode: 'decimal', min: '0', max: '1440', step: '0.5', value: String(s.auto_reply_avg_minutes ?? 5) });
    const targetInput = h('input', { class: 'input', id: 'stub_target', type: 'number', inputmode: 'numeric', min: '0', max: '8', step: '1', value: String(s.stub_target ?? 3) });
    const intervalInput = h('input', { class: 'input', id: 'stub_fill_interval_minutes', type: 'number', inputmode: 'numeric', min: '1', max: '1440', step: '1', value: String(s.stub_fill_interval_minutes ?? 120) });
    const probInput = h('input', { class: 'input', id: 'warm_stub_probability', type: 'number', inputmode: 'decimal', min: '0', max: '1', step: '0.05', value: String(s.warm_stub_probability ?? 0.25) });
    const rssInput = h('input', { class: 'input', id: 'rss_poll_minutes', type: 'number', inputmode: 'numeric', min: '5', max: '1440', step: '1', value: String(s.rss_poll_minutes ?? 30) });
    const templateInput = h('textarea', { class: 'input', id: 'weekly_report_template', placeholder: '留空使用内置周报模板；可用 {scope}、{period}…' });
    templateInput.value = s.weekly_report_template || '';
    const autoReply = checkboxRow('set-auto-reply', '自动回复', '关闭后仍可手动「让岛民写」。');
    const autoStub = checkboxRow('set-auto-stub', '自动补草稿', '让版块里一直有可点开的草稿串。');
    const warmStub = checkboxRow('set-warm-stub', '随机预热草稿', '按概率把草稿提前写成正文。');
    autoReply.input.checked = Boolean(s.auto_reply_enabled);
    autoStub.input.checked = Boolean(s.auto_stub_enabled);
    warmStub.input.checked = Boolean(s.warm_stub_enabled);

    const frag = document.createDocumentFragment();
    frag.append(h('div', { class: 'notice gold' }, '手机版的 API Key 存在 App 私有数据目录（或环境变量 ISLAND_API_KEY），不写进数据库、不进入 Git。安装包不会带任何 Key。'));
    frag.append(h('section', { class: 'card' },
      h('div', { class: 'eyebrow' }, 'API'),
      field('API Key', keyInput, data.has_key ? 'Key 已保存。只在要更换时填新的；留空不会清掉旧 Key。' : '还没有 Key。岛民需要它才能发言。'),
      field('接口地址（OpenAI 兼容 Base URL）', baseUrlInput),
      field('模型名', modelInput, '要使用图片识图，请填一个支持视觉输入的模型。'),
    ));
    frag.append(h('section', { class: 'card' },
      h('div', { class: 'eyebrow' }, '节奏'),
      autoReply.node,
      field('自动回复平均间隔（分钟）', avgInput, '实际会在 0.5–1.5 倍之间随机。'),
      autoStub.node,
      field('每个普通版块保留的草稿数', targetInput),
      field('自动补草稿的最短间隔（分钟）', intervalInput),
      warmStub.node,
      field('随机预热草稿的概率（0–1）', probInput),
      field('RSS 轮询间隔（分钟）', rssInput),
    ));
    frag.append(h('section', { class: 'card' },
      h('div', { class: 'eyebrow' }, '周报模板'),
      field('周报模板提示词', templateInput, '留空使用内置模板；{scope} 会替换成范围，{period} 替换成日期窗。最多 6000 字。每份周报会获得一个 W 开头的周报号，之后各版块的岛民都能读到并用 >>周报号 引用。'),
    ));
    frag.append(h('section', { class: 'card' },
      h('div', { class: 'eyebrow' }, '我'),
      field('我的简介', bioInput),
    ));
    frag.append(h('div', { class: 'notice' }, '后台岛民只在 App 进程活着时工作；锁屏、被系统回收或划掉 App 后会暂停。再次打开会读取排队中的任务并继续。'));
    const saveBtn = actionButton('保存设置', 'primary', async () => {
      const payload = {
        base_url: baseUrlInput.value,
        model: modelInput.value,
        owner_bio: bioInput.value,
        auto_reply_enabled: autoReply.input.checked,
        auto_reply_avg_minutes: Number(avgInput.value),
        auto_stub_enabled: autoStub.input.checked,
        stub_target: Number(targetInput.value),
        stub_fill_interval_minutes: Number(intervalInput.value),
        warm_stub_enabled: warmStub.input.checked,
        warm_stub_probability: Number(probInput.value),
        rss_poll_minutes: Number(rssInput.value),
        weekly_report_template: templateInput.value.trim(),
      };
      if (keyInput.value.trim()) payload.api_key = keyInput.value.trim();
      for (const [k, v] of Object.entries(payload)) {
        if (typeof v === 'number' && Number.isNaN(v)) throw new Error('节奏设置里有无效的数字。');
      }
      const res = await api('/settings', { method: 'PUT', body: payload });
      appState.health = { ...(appState.health || {}), has_key: res.has_key };
      appState.data = res;
      renderSettings(res);
      showToast(payload.api_key ? '设置已保存，API Key 已更新。' : '设置已保存。');
    });
    setMain(frag);
    renderActions([
      saveBtn,
      actionButton('返回首页', '', () => go('#/home')),
    ]);
  }

  // ---------------------------------------------------------------- boot + polling

  window.addEventListener('hashchange', onRouteChange);
  let booted = false;
  function boot() {
    if (booted) return;
    booted = true;
    if (!location.hash) location.hash = '#/home';
    else onRouteChange();
  }
  window.addEventListener('DOMContentLoaded', boot);
  if (document.readyState !== 'loading') boot();

  // Capacitor's App plugin gives Android's hardware back button normal in-app history behavior.
  function setupAndroidBackButton(attempt = 0) {
    const cap = window.Capacitor;
    const appPlugin = cap && cap.Plugins && cap.Plugins.App;
    if (!appPlugin || !appPlugin.addListener) {
      if (attempt < 10) setTimeout(() => setupAndroidBackButton(attempt + 1), 300);
      return;
    }
    try {
      appPlugin.addListener('backButton', () => {
        if (appState.sheetOpen) {
          closeSheet();
          return;
        }
        const route = appState.route;
        if (route && route.name !== 'home') {
          if (history.length > 1) history.back();
          else go('#/home');
          return;
        }
        try {
          appPlugin.exitApp();
        } catch (err) {
          history.back();
        }
      });
    } catch (err) {
      // Browser preview has no native App plugin; ignore.
    }
  }
  setupAndroidBackButton();

  setInterval(() => {
    if (appState.sheetOpen || document.hidden) return;
    if (!appState.route || appState.route.name === 'settings') return;
    const active = document.activeElement;
    if (active && ['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName)) return;
    loadAndRender(true);
  }, 2500);
})();
