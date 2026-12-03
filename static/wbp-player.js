/* 工作台音乐播放器：APlayer 和持久外壳；默认歌曲与歌词走同源认证代理，设置页开了「直连播放」时音频和封面直接从 Subsonic 源拉（失败自动退回代理）。
   音乐源（2026-11-29）：/api/player/direct 额外带当前源 source{id,type,name,caps} 和可切换的 sources；曲库顶部显示源名、可切换，
   歌单/我喜欢/每日推荐/排序/搜索按能力集显示。曲目 id 带源前缀（旧 nd 源不带），直连只对和 direct.sid 同源的曲目生效。 */
(function () {
  'use strict';
  var root = document.getElementById('wbpAplayer');
  if (!root || typeof APlayer === 'undefined') return;
  var ap = new APlayer({container: root, fixed: true, autoplay: false, theme: '#ee8243',
    loop: 'all', order: 'list', lrcType: 3, listFolded: true, listMaxHeight: '260px', audio: []});
  ap.setMode(window.matchMedia('(max-width: 860px)').matches ? 'mini' : 'normal'); // 手机优先收起，点击贴边把手展开。
  window.__wbpPlayer = ap;
  // 封面上不放任何按钮/角标：完整播放器双击封面（或键盘 C）进入封面模式，封面模式双击唱片（或 Esc/E）展开。
  var coverArt = ap.template.pic;
  /* 播放器主题：主题色走 APlayer 自带的 theme（进度条、拖动点、音量、封面底色、列表当前标记），
     文字色和底板透明度走 CSS 变量，歌词色沿用原来的 wbp_lyric_color_v1。都只存本机 localStorage，坏值一律退回默认。 */
  var HEX = /^#[0-9a-f]{6}$/i;
  var THEME_DEFAULT = {accent:'#ee8243', text:'', alpha:50};
  var THEME_PRESETS = [['暖橙','#ee8243','#ffffff'],['海蓝','#2a92d6','#e6f4ff'],['薄荷','#22b07d','#eafff5'],['葡萄','#8b5cf6','#f3edff'],['樱粉','#ec4899','#fff0f7'],['石墨','#64748b','#ffffff']];
  function clampAlpha(v){v=parseInt(v,10);return isNaN(v)?THEME_DEFAULT.alpha:Math.max(15,Math.min(95,v));}
  var playerTheme = {accent:THEME_DEFAULT.accent, text:'', alpha:THEME_DEFAULT.alpha};
  try {
    var savedTheme = JSON.parse(localStorage.getItem('wbp_player_theme_v1') || 'null');
    if(savedTheme && typeof savedTheme === 'object') {
      if(HEX.test(savedTheme.accent || '')) playerTheme.accent = savedTheme.accent;
      if(HEX.test(savedTheme.text || '')) playerTheme.text = savedTheme.text;
      playerTheme.alpha = clampAlpha(savedTheme.alpha);
    }
  } catch(e) {}
  var lyricColor = '#ffffff';
  try {var savedColor = localStorage.getItem('wbp_lyric_color_v1'); if(HEX.test(savedColor || '')) lyricColor = savedColor; } catch(e) {}

  var colorControl = document.createElement('button');
  colorControl.type = 'button'; colorControl.className = 'wbp-lyric-color-control'; colorControl.title = '播放器配色';
  colorControl.setAttribute('aria-label', '播放器配色'); colorControl.setAttribute('aria-expanded', 'false');
  colorControl.textContent = '调色';
  var themePanel = document.createElement('div');
  themePanel.className = 'wbp-theme-panel'; themePanel.hidden = true;
  themePanel.innerHTML = '<div class="wbp-theme-presets" role="group" aria-label="预设配色"></div>' +
    '<label class="wbp-theme-row"><span>主题色</span><small>进度条、按钮</small><input type="color" data-k="accent" aria-label="主题色"></label>' +
    '<label class="wbp-theme-row"><span>歌词</span><small>屏幕上的歌词</small><input type="color" data-k="lyric" aria-label="歌词颜色"></label>' +
    '<label class="wbp-theme-row"><span>文字</span><small class="wbp-theme-text-note">跟随系统</small><input type="color" data-k="text" aria-label="文字颜色"></label>' +
    '<label class="wbp-theme-row wbp-theme-range"><span>底板</span><small class="wbp-theme-alpha-note"></small><input type="range" min="15" max="95" step="5" data-k="alpha" aria-label="底板不透明度"></label>' +
    '<div class="wbp-theme-actions"><button type="button" data-act="text-auto">文字跟随系统</button><button type="button" data-act="reset">恢复默认</button></div>';
  var presetBox = themePanel.querySelector('.wbp-theme-presets');
  THEME_PRESETS.forEach(function(p){
    var b = document.createElement('button'); b.type = 'button'; b.className = 'wbp-theme-swatch';
    b.title = p[0]; b.setAttribute('aria-label', '预设：' + p[0]); b.style.background = p[1];
    b.addEventListener('click', function(){setAccent(p[1], true); setLyricColor(p[2], true);});
    presetBox.appendChild(b);
  });
  var accentInput = themePanel.querySelector('[data-k=accent]'), colorInput = themePanel.querySelector('[data-k=lyric]');
  var textInput = themePanel.querySelector('[data-k=text]'), alphaInput = themePanel.querySelector('[data-k=alpha]');
  var textNote = themePanel.querySelector('.wbp-theme-text-note'), alphaNote = themePanel.querySelector('.wbp-theme-alpha-note');
  var rootStyle = document.documentElement.style;
  function saveTheme(){try {localStorage.setItem('wbp_player_theme_v1', JSON.stringify(playerTheme));} catch(e) {}}
  function hexRgb(h){return [parseInt(h.substr(1,2),16),parseInt(h.substr(3,2),16),parseInt(h.substr(5,2),16)].join(',');}
  function setAccent(value, save) {
    if(!HEX.test(value || '')) return;
    playerTheme.accent = value; accentInput.value = value;
    rootStyle.setProperty('--wbp-accent', value); rootStyle.setProperty('--wbp-accent-rgb', hexRgb(value));
    document.documentElement.classList.toggle('wbp-custom-accent', value.toLowerCase() !== THEME_DEFAULT.accent); // 默认配色保持原样，改过才接管按钮和时间颜色
    ap.options.theme = value;                      // 之后加进列表的歌和切歌都用它
    ap.list.audios.forEach(function(x){ delete x.theme; });
    Array.prototype.forEach.call(ap.template.listCurs || [], function(el){ el.style.backgroundColor = value; });
    ap.theme(value, ap.list.index, false);          // 只刷当前曲目的进度条/拖动点/音量/封面底色
    Array.prototype.forEach.call(presetBox.children, function(b, i){ b.classList.toggle('on', THEME_PRESETS[i][1] === value); });
    if(save) saveTheme();
  }
  function setTextColor(value, save) {
    if(value && !HEX.test(value)) return;
    playerTheme.text = value || '';
    if(playerTheme.text) { rootStyle.setProperty('--wbp-player-text', playerTheme.text); textInput.value = playerTheme.text; textNote.textContent = '自定义'; }
    else { rootStyle.removeProperty('--wbp-player-text'); textInput.value = '#334155'; textNote.textContent = '跟随系统'; }
    document.documentElement.classList.toggle('wbp-custom-text', !!playerTheme.text);
    if(save) saveTheme();
  }
  function setAlpha(value, save) {
    playerTheme.alpha = clampAlpha(value); alphaInput.value = playerTheme.alpha;
    rootStyle.setProperty('--wbp-glass-a', String(playerTheme.alpha / 100));
    alphaNote.textContent = playerTheme.alpha >= 90 ? '几乎不透明' : playerTheme.alpha <= 25 ? '很通透' : playerTheme.alpha + '%';
    if(save) saveTheme();
  }
  function paintLyricNodes() {
    Array.prototype.forEach.call(document.querySelectorAll('#wbpAplayer .aplayer-lrc, #wbpAplayer .aplayer-lrc p'), function(el) {
      if(el.style.getPropertyValue('color') !== lyricColor || el.style.getPropertyPriority('color') !== 'important') el.style.setProperty('color', lyricColor, 'important');
    });
  }
  var lyricBox = document.querySelector('#wbpAplayer .aplayer-lrc');
  var lyricObserver = new MutationObserver(paintLyricNodes);
  if(lyricBox) lyricObserver.observe(lyricBox, {subtree:true,childList:true,attributes:true,attributeFilter:['class','style']});
  function setLyricColor(value, save) {
    if(!HEX.test(value || '')) return;
    lyricColor = value; colorInput.value = value;
    rootStyle.setProperty('--wbp-lyric-color', value);
    paintLyricNodes();
    if(save) try {localStorage.setItem('wbp_lyric_color_v1', value);} catch(e) {}
  }
  setAccent(playerTheme.accent, false); setTextColor(playerTheme.text, false); setAlpha(playerTheme.alpha, false); setLyricColor(lyricColor, false);
  accentInput.addEventListener('input', function(){setAccent(accentInput.value, true);});
  colorInput.addEventListener('input', function(){setLyricColor(colorInput.value, true);});
  textInput.addEventListener('input', function(){setTextColor(textInput.value, true);});
  alphaInput.addEventListener('input', function(){setAlpha(alphaInput.value, true);});
  themePanel.querySelector('[data-act=text-auto]').addEventListener('click', function(){setTextColor('', true);});
  themePanel.querySelector('[data-act=reset]').addEventListener('click', function(){
    setAccent(THEME_DEFAULT.accent, false); setTextColor('', false); setAlpha(THEME_DEFAULT.alpha, false); saveTheme(); setLyricColor('#ffffff', true);
  });
  function showThemePanel(on){themePanel.hidden = !on; colorControl.setAttribute('aria-expanded', on ? 'true' : 'false'); colorControl.classList.toggle('on', on);}
  colorControl.addEventListener('click', function(){showThemePanel(themePanel.hidden);});
  /* 封面模式：60px 圆形唱片。外圈主题色进度环，播放时慢转（CSS 动画，减少动态效果时不转），暂停显示半透明三角。
     单击/双击两处对称，共用 tapGesture：完整播放器封面单击播放/暂停、双击进入封面模式；唱片单击播放/暂停、双击展开。
     单击延迟 TAP_DELAY 才切换，期间再点一下就取消单击、改为切换模式（播放状态不变）。
     不用 dblclick：桌面和触屏都在 pointerup 上自己计时；APlayer 自带的封面 click 一律吞掉，触屏还拦 touchend 默认行为（没有 300ms 延迟、不双击缩放）。
     唱片拖动超过 6px 才算拖动，拖动不算点击。第一次显示完整播放器提示一次「双击封面可缩小」（wbp_player_full_hint_v1），
     第一次进入封面模式提示一次「双击展开」（wbp_player_cover_hint_v1），两个各自只提示一次。
     可拖到页面任意位置自由悬浮（不吸附），位置存 wbp_player_cover_pos_v1；窗口变化时夹回可视区，手机避开底部导航和安全区。
     开关状态本身不记忆（刷新后回到完整播放器），和以前一样。 */
  var COVER = 60, RING_C = 2 * Math.PI * 28, coverKey = 'wbp_player_cover_pos_v1';
  var TAP_DELAY = 250, DISC_LABEL = '单击播放/暂停，双击展开', PIC_LABEL = '单击播放/暂停，双击只显示封面';
  var HINTS = {cover: {key: 'wbp_player_cover_hint_v1', text: '双击展开', shown: false},
    full: {key: 'wbp_player_full_hint_v1', text: '双击封面可缩小', shown: false}};
  var hintTimer = null, hintEl = null;
  var coverRing = document.createElement('div');
  coverRing.className = 'wbp-cover-ring'; coverRing.setAttribute('aria-hidden', 'true');
  coverRing.innerHTML = '<svg viewBox="0 0 60 60" focusable="false"><circle class="wbp-cover-track" cx="30" cy="30" r="28"/>' +
    '<circle class="wbp-cover-progress" cx="30" cy="30" r="28" transform="rotate(-90 30 30)" stroke-dasharray="' + RING_C.toFixed(2) + '" stroke-dashoffset="' + RING_C.toFixed(2) + '"/>' +
    '<circle class="wbp-cover-play-bg" cx="30" cy="30" r="11"/><path class="wbp-cover-play" d="M27 24.5v11l8.5-5.5z"/><path class="wbp-cover-pause" d="M25.8 24.8h2.9v10.4h-2.9zM31.3 24.8h2.9v10.4h-2.9z"/></svg>';
  ap.template.body.appendChild(coverRing);
  try { HINTS.cover.shown = localStorage.getItem(HINTS.cover.key) === '1'; HINTS.full.shown = localStorage.getItem(HINTS.full.key) === '1'; } catch (e) {}
  var ringBar = coverRing.querySelector('.wbp-cover-progress'), ringLast = '';
  var safeProbe = document.createElement('div');
  safeProbe.className = 'wbp-safe-probe'; safeProbe.setAttribute('aria-hidden', 'true');
  root.appendChild(safeProbe);
  var mobileMq = window.matchMedia('(max-width: 860px)');
  var coverPos = null, coverAuto = null, coverDrag = null;
  try {
    var savedCover = JSON.parse(localStorage.getItem(coverKey) || 'null');
    if (savedCover && typeof savedCover.x === 'number' && typeof savedCover.y === 'number' && isFinite(savedCover.x) && isFinite(savedCover.y)) coverPos = {x: savedCover.x, y: savedCover.y};
  } catch (e) {}
  function isCover(){ return root.classList.contains('wbp-cover-only'); }
  function isFull(){ return !isCover() && ap.mode !== 'mini'; }   // 完整播放器（收起把手时封面是隐藏的）
  function paintRing(){
    if (!isCover()) return;
    var au = ap.audio, d = au && au.duration, p = 0;
    if (d && isFinite(d) && d > 0) p = Math.max(0, Math.min(1, (au.currentTime || 0) / d));
    var off = (RING_C * (1 - p)).toFixed(2);
    if (off !== ringLast) { ringLast = off; ringBar.setAttribute('stroke-dashoffset', off); }
  }
  function syncPlaying(){
    var playing = !!(ap.audio && !ap.audio.paused);
    root.classList.toggle('wbp-playing', playing);
  }
  ['play', 'playing', 'pause', 'ended'].forEach(function (ev) { ap.on(ev, syncPlaying); });
  ['timeupdate', 'durationchange', 'loadedmetadata', 'seeked', 'listswitch', 'emptied'].forEach(function (ev) { ap.on(ev, paintRing); });
  function safeInsets(){
    var cs = window.getComputedStyle(safeProbe);
    return {t: parseFloat(cs.paddingTop) || 0, r: parseFloat(cs.paddingRight) || 0, b: parseFloat(cs.paddingBottom) || 0, l: parseFloat(cs.paddingLeft) || 0};
  }
  function clampCover(p){
    var s = safeInsets(), m = 10, navH = mobileMq.matches ? 68 : 0;   // 手机底部导航约 68px，和播放器原来的 bottom 一致
    var minX = s.l + m, minY = s.t + m;
    var maxX = Math.max(minX, window.innerWidth - s.r - m - COVER), maxY = Math.max(minY, window.innerHeight - navH - s.b - m - COVER);
    return {x: Math.round(Math.max(minX, Math.min(maxX, p.x))), y: Math.round(Math.max(minY, Math.min(maxY, p.y)))};
  }
  function placeCover(p){
    var c = clampCover(p);
    root.style.setProperty('--wbp-cover-x', c.x + 'px'); root.style.setProperty('--wbp-cover-y', c.y + 'px');
    return c;
  }
  function refitCover(){ if (isCover() && !coverDrag) placeCover(coverPos || coverAuto || {x: 16, y: window.innerHeight}); }
  /* 单击/双击区分，完整播放器封面和封面模式唱片共用：一次没拖动的点按调 tap()，第一下等 TAP_DELAY 再 onSingle；
     等待中又来一下就取消那次单击、改调 onDouble。返回 {tap, cancel}。 */
  function tapGesture(onSingle, onDouble){
    var timer = null;
    function cancel(){ if (timer) { clearTimeout(timer); timer = null; } }
    function tap(){
      if (timer) { cancel(); onDouble(); return; }
      timer = setTimeout(function () { timer = null; onSingle(); }, TAP_DELAY);
    }
    return {tap: tap, cancel: cancel};
  }
  var discTaps = tapGesture(function () { if (isCover()) ap.toggle(); }, function () { expandFromCover(false); });
  var picTaps = tapGesture(function () { if (isFull()) ap.toggle(); }, function () { shrinkToCover(false); });
  function cancelTap(){ discTaps.cancel(); picTaps.cancel(); }
  function hideHint(){
    if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
    if (hintEl && hintEl.parentNode) hintEl.parentNode.removeChild(hintEl);
    hintEl = null;
  }
  /* 约 2 秒的轻提示，各自只出现一次，记住后不再出现（localStorage 不可用时本页只提示一次）。
     封面模式：唱片旁，放在离屏幕边更远的一侧；完整播放器：封面上方（播放器贴顶时放下方），不压在封面上。 */
  function showHintOnce(h){
    if (h.shown) return;
    h.shown = true;
    try { localStorage.setItem(h.key, '1'); } catch (e) {}
    hideHint();
    hintEl = document.createElement('div');
    hintEl.className = 'wbp-cover-hint'; hintEl.setAttribute('role', 'status'); hintEl.textContent = h.text;
    var b = ap.template.body.getBoundingClientRect();
    if (h === HINTS.full) hintEl.className += b.top < 44 ? ' wbp-full-hint wbp-full-hint-below' : ' wbp-full-hint';
    else if (b.left + b.width / 2 > window.innerWidth / 2) hintEl.className += ' wbp-cover-hint-left';
    ap.template.body.appendChild(hintEl);
    requestAnimationFrame(function () { requestAnimationFrame(function () { if (hintEl) hintEl.className += ' on'; }); });
    hintTimer = setTimeout(hideHint, 2000);
  }
  // 第一次显示完整播放器（桌面打开页面、手机从把手展开、从封面模式展开）时提示「双击封面可缩小」。
  function fullHintSoon(){
    if (HINTS.full.shown) return;
    setTimeout(function () { if (isFull() && !HINTS.full.shown) showHintOnce(HINTS.full); }, 0);
  }
  // 封面的可访问名称随模式切换；role/tabindex 两种模式都保留（收起把手时封面 display:none，不会被聚焦）。
  function labelCoverArt(){
    if (!coverArt) return;
    var cover = isCover();
    coverArt.setAttribute('role', 'button'); coverArt.setAttribute('tabindex', '0');
    coverArt.setAttribute('title', cover ? DISC_LABEL : PIC_LABEL); coverArt.setAttribute('aria-label', cover ? DISC_LABEL : PIC_LABEL);
    coverArt.setAttribute('aria-keyshortcuts', cover ? 'Enter Space Escape E' : 'Enter Space C');
  }
  function setCoverOnly(on){
    on=!!on;
    cancelTap();
    if (on && !isCover()) {
      // 没拖过就从播放器现在的位置变成唱片：桌面在封面处，手机贴播放器右端（和原来的封面态一致）。
      var b = ap.template.body.getBoundingClientRect();
      coverAuto = b.width ? {x: mobileMq.matches ? b.right - COVER - 3 : b.left + 3, y: b.bottom - COVER - 3} : {x: 16, y: window.innerHeight};
      placeCover(coverPos || coverAuto);
    }
    root.classList.add('wbp-cover-switching');
    root.classList.toggle('wbp-cover-only',on);
    requestAnimationFrame(function(){requestAnimationFrame(function(){root.classList.remove('wbp-cover-switching');});});
    labelCoverArt();
    if(on){ap.list.hide();showThemePanel(false);ringLast='';paintRing();showHintOnce(HINTS.cover);}
    else { hideHint(); fullHintSoon(); }
    syncPlaying();
  }
  // 封面模式 → 完整播放器；键盘展开时焦点落在完整播放器的封面上（同一个元素），方便再按 C 切回去。
  function expandFromCover(focus){
    if (!isCover()) return;
    setCoverOnly(false);
    if (focus && coverArt) try { coverArt.focus(); } catch (e) {}
  }
  // 完整播放器 → 封面模式；键盘进入时焦点留在唱片上。
  function shrinkToCover(focus){
    if (!isFull()) return;
    setCoverOnly(true);
    if (focus && coverArt) try { coverArt.focus(); } catch (e) {}
  }
  labelCoverArt();
  // 收起成把手时收掉提示；展开成完整播放器时第一次提示「双击封面可缩小」。APlayer 的把手点击也走 player.setMode。
  var apSetMode = ap.setMode;
  ap.setMode = function () {
    var r = apSetMode.apply(this, arguments);
    cancelTap();
    if (ap.mode === 'mini') hideHint(); else fullHintSoon();
    return r;
  };
  fullHintSoon();
  if (coverArt) coverArt.addEventListener('keydown', function (e) {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    var k = e.key;
    if (isCover()) {
      if (k === 'Enter' || k === ' ' || k === 'Spacebar') { e.preventDefault(); cancelTap(); ap.toggle(); }
      else if (k === 'Escape' || k === 'Esc' || k === 'e' || k === 'E') { e.preventDefault(); expandFromCover(true); }
    } else if (isFull()) {
      if (k === 'Enter' || k === ' ' || k === 'Spacebar') { e.preventDefault(); cancelTap(); ap.toggle(); }
      else if (k === 'c' || k === 'C') { e.preventDefault(); shrinkToCover(true); }
    }
  });
  // 指针按在唱片（封面模式整块）或完整播放器的封面上才跟踪；完整播放器的封面不能拖，移动超过 6px 只是取消这次点按。
  function onCoverTarget(t){ return isCover() || !!(isFull() && coverArt && coverArt.contains(t)); }
  ap.template.body.addEventListener('pointerdown', function (e) {
    if (!e.isPrimary || (e.pointerType === 'mouse' && e.button !== 0) || !onCoverTarget(e.target)) return;
    var b = ap.template.body.getBoundingClientRect();
    coverDrag = {id: e.pointerId, sx: e.clientX, sy: e.clientY, x: b.left, y: b.top, moved: false, at: null, full: !isCover()};
  });
  // 触屏：拦掉 touchend 默认行为，不再合成 click/dblclick，也就没有 300ms 延迟和双击缩放（播放切换走上面的 pointerup 计时）。
  ap.template.body.addEventListener('touchend', function (e) { if (e.cancelable && onCoverTarget(e.target)) e.preventDefault(); }, {passive: false});
  // 桌面：连点不弹文字选择。
  ap.template.body.addEventListener('mousedown', function (e) { if (e.detail > 1 && onCoverTarget(e.target)) e.preventDefault(); });
  ap.template.body.addEventListener('selectstart', function (e) { if (onCoverTarget(e.target)) e.preventDefault(); });
  // move/up 挂在 window 上而不 setPointerCapture，拖出唱片也能跟手。
  window.addEventListener('pointermove', function (e) {
    if (!coverDrag || coverDrag.id !== e.pointerId) return;
    var dx = e.clientX - coverDrag.sx, dy = e.clientY - coverDrag.sy;
    if (!coverDrag.moved) {
      if (Math.sqrt(dx * dx + dy * dy) < 6) return;
      coverDrag.moved = true;
      if (coverDrag.full) return;   // 完整播放器的封面不拖动，只作废这次点按
      root.classList.add('wbp-cover-dragging');
    }
    if (coverDrag.full) return;
    coverDrag.at = placeCover({x: coverDrag.x + dx, y: coverDrag.y + dy});
    if (e.cancelable) e.preventDefault();
  });
  function endCoverDrag(e){
    if (!coverDrag || coverDrag.id !== e.pointerId) return;
    var tap = e.type === 'pointerup' && !coverDrag.moved, full = coverDrag.full;
    if (!full && coverDrag.moved && coverDrag.at) {
      coverPos = coverDrag.at;
      try { localStorage.setItem(coverKey, JSON.stringify(coverPos)); } catch (err) {}
    }
    coverDrag = null; root.classList.remove('wbp-cover-dragging');
    if (!tap) return;
    if (full) { if (isFull()) picTaps.tap(); }
    else if (isCover()) discTaps.tap();
  }
  window.addEventListener('pointerup', endCoverDrag);
  window.addEventListener('pointercancel', endCoverDrag);
  function swallowCoverClick(e){
    if (!ap.template.body.contains(e.target)) return;
    // 封面模式下整个唱片都吞；完整播放器里落在封面上的也一律吞（播放/暂停由上面的计时负责），
    // 所以双击切换模式后落到封面上的那次 click 不会被 APlayer 再切一次播放。收起把手、控制栏照常可点。
    if (isCover() || (coverArt && coverArt.contains(e.target))) {
      e.preventDefault(); e.stopPropagation();
      // detail 为 0 的 click 不是指针点出来的（读屏软件「激活」按钮等），没经过 pointerup 计时：当作一次单击播放/暂停。
      if (e.type === 'click' && e.detail === 0 && coverArt && coverArt.contains(e.target)) { cancelTap(); ap.toggle(); }
    }
  }
  // 捕获阶段挂在外层：APlayer 挂在 .aplayer-pic 上的 click（播放/暂停）收不到。
  root.addEventListener('click', swallowCoverClick, true);
  root.addEventListener('dblclick', swallowCoverClick, true);
  window.addEventListener('resize', refitCover);
  window.addEventListener('orientationchange', function () { refitCover(); setTimeout(refitCover, 300); });
  var panel = document.createElement('section');
  panel.className = 'wbp-library'; panel.hidden = true;
  panel.setAttribute('aria-label', '音乐曲库');
  panel.innerHTML = '<div class="wbp-library-header"><strong>音乐曲库</strong><div class="wbp-library-header-actions"><button type="button" id="wbpLibraryClose" aria-label="收起曲库">×</button></div></div>' +
    '<div class="wbp-source-bar" id="wbpSourceBar" hidden><span class="wbp-source-label">音乐源</span><strong id="wbpSourceName"></strong><select id="wbpSourceSelect" aria-label="切换音乐源" hidden></select></div>' +
    '<div class="wbp-library-tools"><select id="wbpLibrarySelect" aria-label="选择曲库或歌单"><option value="all">全部歌曲</option></select>' +
    '<select id="wbpSortSelect" aria-label="歌曲排序"><option value="newest">最新加入（默认）</option><option value="default">默认顺序</option><option value="oldest">最早加入</option></select></div>' +
    '<div class="wbp-library-tools"><form id="wbpLibrarySearch"><input id="wbpSearchInput" type="search" placeholder="搜索歌名或歌手" aria-label="搜索歌曲"><button type="submit">搜索</button></form></div>' +
    '<div id="wbpLibraryStatus" class="wbp-library-status">正在连接音源…</div>';
  var libraryHeaderActions = panel.querySelector('.wbp-library-header-actions');
  libraryHeaderActions.insertBefore(colorControl, libraryHeaderActions.firstChild);
  panel.insertBefore(themePanel, panel.querySelector('.wbp-library-tools'));
  panel.appendChild(ap.template.list);
  var more = document.createElement('button'); more.type = 'button'; more.id = 'wbpLoadMore'; more.className = 'wbp-load-more'; more.textContent = '加载更多'; more.hidden = true; panel.appendChild(more);
  root.insertBefore(panel, root.firstChild);
  var select = document.getElementById('wbpLibrarySelect'), sort = document.getElementById('wbpSortSelect'), search = document.getElementById('wbpSearchInput');
  var status = document.getElementById('wbpLibraryStatus');
  var sourceBar = document.getElementById('wbpSourceBar'), sourceName = document.getElementById('wbpSourceName'), sourceSelect = document.getElementById('wbpSourceSelect');
  var searchForm = document.getElementById('wbpLibrarySearch'), allOpt = select.querySelector('option[value=all]');
  var srcInfo = null, knownSources = null;   // 当前源 {id,type,name,caps}；可切换的源（老服务端/测试替身没给就是 null，一切照旧）
  function hasCap(c) { return !srcInfo || !srcInfo.caps || srcInfo.caps.indexOf(c) >= 0; }
  function sidOf(id) { var m = /^((?:sub|jf|ne)[a-z0-9]{4,8}):/.exec(String(id || '')); return m ? m[1] : 'nd'; }
  function rawOf(id) { var s = String(id || ''), sid = sidOf(s); return sid === 'nd' ? s : s.slice(sid.length + 1); }
  var resumeQ = null;
  var query = '', offset = 0, hasMore = false, loading = false, pending = null, generation = 0;
  function showStatus(t) { status.textContent = t || ''; }
  function request(url) { return fetch(url, {credentials:'same-origin', cache:'no-store'}).then(function (r) {
    return r.json().then(function (d) {if (!r.ok || !d.ok) throw new Error(d.msg || '请求失败'); return d;});
  }); }
  var direct = null;
  function toAudio(t) {
    var id = encodeURIComponent(t.id), cover = encodeURIComponent(t.coverArt || t.id);
    var a = {name:t.title || '未命名曲目', artist:t.artist || '未知艺术家',
      url:'/api/player/stream?id='+id, cover:'/api/player/cover?id='+cover, lrc:'/api/player/lyrics?id='+id,
      nd:{id:String(t.id), title:t.title || '', artist:t.artist || '', album:t.album || '', coverArt:t.coverArt || '', duration:+t.duration || 0}};   // nd：Navidrome 曲目信息，续播上报用
    if (direct && sidOf(t.id) === direct.sid) {
      a.proxyUrl = a.url; a.proxyCover = a.cover;
      a.url = direct.base + '/rest/stream.view?id=' + encodeURIComponent(rawOf(t.id)) + '&' + direct.q;
      a.cover = direct.base + '/rest/getCoverArt.view?id=' + encodeURIComponent(rawOf(t.coverArt || t.id)) + '&size=256&' + direct.q;
    }
    return a;
  }
  // 直连失败（地址打不开、令牌失效等）：这首立即改走中转，本次会话后续都走中转。
  ap.on('error', function () {
    var cur = ap.list.audios[ap.list.index];
    if (!cur || !cur.proxyUrl || ap.audio.src.indexOf('/api/player/stream') >= 0) return;
    direct = null;
    ap.list.audios.forEach(function (x) { if (x.proxyUrl) { x.url = x.proxyUrl; x.cover = x.proxyCover; delete x.proxyUrl; delete x.proxyCover; } });
    setTimeout(function () { ap.list.switch(ap.list.index); ap.play(); }, 0);   // switch 会清掉 APlayer 自带的 2 秒后跳下一首
  });
  // 放不了（网易云无版权/VIP、上游出错）：APlayer 自己 2 秒后跳下一首；这里问一下原因，换成中文提示。
  // 连续出错达到队列长度（最多 8 首）就停下，避免整张单都放不了时无限跳。正常开始播放后计数清零。
  var errRun = 0;
  ap.on('playing', function () { errRun = 0; });
  ap.on('error', function () {
    var cur = ap.list.audios[ap.list.index];
    if (!cur || !cur.nd || (cur.proxyUrl && ap.audio.src.indexOf('/api/player/stream') < 0)) return;   // 直连失败由上面退回中转
    errRun++;
    var n = ap.list.audios.length, stop = n > 1 && errRun >= Math.min(n, 8);
    if (stop) setTimeout(function () { ap.pause(); }, 0);
    fetch('/api/player/playable?id=' + encodeURIComponent(cur.nd.id), {credentials: 'same-origin', cache: 'no-store'})
      .then(function (r) { return r.json(); }).then(function (d) {
        var msg = d && d.playable === false ? '这首歌暂时放不了（版权/VIP）' : '这首歌加载失败';
        ap.notice(stop ? '连续几首都放不了，已停下' : msg + (n > 1 ? '，2 秒后放下一首' : ''), 2500);
      }).catch(function () {});
  });
  function updateMore() {
    more.hidden = select.value !== 'all' || !hasMore;
    more.disabled = loading; more.textContent = loading ? '加载中…' : '加载更多';
  }
  function loadMore() {
    if (loading || !hasMore || select.value !== 'all') return Promise.resolve(false);
    loading = true; updateMore(); var gen = generation, next = offset;
    pending = request('/api/player/songs?offset='+next+'&query='+encodeURIComponent(query)+'&sort='+encodeURIComponent(hasCap('sort') ? sort.value : 'default')).then(function(d) {
      if (gen !== generation) return false;
      var tracks = (d.tracks || []).map(toAudio);
      if (tracks.length) ap.list.add(tracks);
      offset = d.nextOffset; hasMore = !!d.hasMore;
      showStatus(ap.list.audios.length ? '已加载 '+ap.list.audios.length+' 首'+(hasMore ? '，可继续加载' : '') : (d.hint || '没有找到歌曲'));
      return tracks.length > 0;
    }).catch(function() { if (gen === generation) showStatus('曲库读取失败，请重试加载更多'); return false;
    }).then(function(ok) { if(gen === generation) {loading = false; pending = null; updateMore();} return ok; });
    return pending;
  }
  function loadSelection() {
    generation++; loading = false; pending = null; offset = 0; hasMore = false;
    sort.disabled = select.value !== 'all';
    ap.list.clear();
    if (select.value === 'resume') {   // 续播恢复的队列（只在本页内存里）
      query = ''; search.value = ''; updateMore();
      if (resumeQ && resumeQ.length) ap.list.add(resumeQ.map(toAudio));
      showStatus('接着放的队列共 ' + (resumeQ ? resumeQ.length : 0) + ' 首');
      return Promise.resolve(true);
    }
    if (select.value === 'all') {
      query = search.value.trim();
      if (!query && !hasCap('songs')) { updateMore(); showStatus('输入关键词搜索'); return Promise.resolve(false); }
      hasMore = true; showStatus(query ? '正在搜索…' : '正在读取曲库…'); updateMore(); return loadMore();
    }
    query = ''; search.value = ''; updateMore(); showStatus('正在读取歌单…'); var gen = generation;
    return request('/api/player/playlist?id='+encodeURIComponent(select.value)).then(function(d) {
      if (gen !== generation) return;
      var tracks = (d.tracks || []).map(toAudio); if (tracks.length) ap.list.add(tracks);
      showStatus(tracks.length ? '歌单共 '+tracks.length+' 首' : '歌单暂无歌曲');
    }).catch(function(e){if(gen === generation) showStatus((e && e.message && e.message !== '请求失败' ? e.message : '歌单读取失败') + '，请重新选择');});
  }
  ap.on('listshow', function(){panel.hidden=false;document.body.classList.add('wbp-library-open');});
  ap.on('listhide', function(){panel.hidden=true;showThemePanel(false);document.body.classList.remove('wbp-library-open');});
  ap.on('listswitch', function(e){
    // 快到列表尾部时提前获取下一页，避免歌曲结束后回到前 100 首。
    if(select.value === 'all' && hasMore && e.index >= ap.list.audios.length - 6) loadMore();
  });
  var skipForward = ap.skipForward;
  ap.skipForward = function() {
    var self = this, args = arguments;
    if (select.value === 'all' && hasMore && self.options.order === 'list' && self.list.index >= self.list.audios.length - 1) {
      var gen = generation, at = self.list.index;
      (loading && pending ? pending : loadMore()).then(function(ok){if(ok && generation === gen && self.list.index === at) skipForward.apply(self, args);}); return;
    }
    return skipForward.apply(self, args);
  };
  document.getElementById('wbpLibraryClose').addEventListener('click', function(){ap.list.hide();});
  document.getElementById('wbpLibrarySearch').addEventListener('submit', function(e){e.preventDefault();select.value='all';loadSelection();});
  select.addEventListener('change', loadSelection);
  sort.addEventListener('change', loadSelection);
  more.addEventListener('click', loadMore);
  var switchButton = ap.template.miniSwitcher.querySelector('button');
  function updateSwitchLabel(){if(switchButton){var label=ap.mode==='mini'?'展开播放器':'收起播放器';switchButton.setAttribute('aria-label',label);switchButton.setAttribute('title',label);}document.body.classList.toggle('wbp-player-narrow',ap.mode==='mini');}
  updateSwitchLabel();
  ap.template.miniSwitcher.addEventListener('click', function(){if(ap.mode === 'mini') ap.list.hide();updateSwitchLabel();});
  // 收起把手可在桌面或手机拖动，松手自动吸附到最近的屏幕边缘，位置存于当前浏览器。
  var positionKey='wbp_player_tab_position_v1', tabPos={edge:'right', y:0.5}, dragging=null, suppressClick=false, TAB_W=16; // 把手是 16px 宽的窄条，点击区由 CSS 伪元素扩到 32px
  try {var saved=JSON.parse(localStorage.getItem(positionKey));if(saved && (saved.edge==='left'||saved.edge==='right') && typeof saved.y==='number' && isFinite(saved.y))tabPos={edge:saved.edge,y:Math.max(0,Math.min(1,saved.y))};}catch(e){}
  function maxTabY(){return Math.max(8,window.innerHeight-128);}
  function applyTabPosition(x,y){
    root.style.setProperty('--wbp-tab-top',Math.round(y==null?8+tabPos.y*(maxTabY()-8):y)+'px');
    root.style.setProperty('--wbp-tab-left',x==null?(tabPos.edge==='left'?'0px':'auto'):Math.round(x)+'px');
    root.style.setProperty('--wbp-tab-right',x==null?(tabPos.edge==='right'?'0px':'auto'):'auto');
    root.classList.toggle('wbp-tab-left',x==null?tabPos.edge==='left':x<(window.innerWidth-TAB_W)/2);
  }
  applyTabPosition();
  window.addEventListener('resize',function(){if(!dragging)applyTabPosition();});
  ap.template.miniSwitcher.addEventListener('click',function(e){if(suppressClick){e.preventDefault();e.stopImmediatePropagation();suppressClick=false;}},true);
  ap.template.miniSwitcher.addEventListener('pointerdown',function(e){
    if(ap.mode!=='mini'||e.button!==0)return;
    var box=ap.template.body.getBoundingClientRect();
    dragging={id:e.pointerId,startX:e.clientX,startY:e.clientY,left:box.left,top:box.top,moved:false};
    try{ap.template.miniSwitcher.setPointerCapture(e.pointerId);}catch(err){}
  });
  ap.template.miniSwitcher.addEventListener('pointermove',function(e){
    if(!dragging||dragging.id!==e.pointerId)return;
    var dx=e.clientX-dragging.startX,dy=e.clientY-dragging.startY;
    if(!dragging.moved&&Math.hypot(dx,dy)<7)return;
    dragging.moved=true;root.classList.add('wbp-dragging');
    applyTabPosition(Math.max(0,Math.min(window.innerWidth-TAB_W,dragging.left+dx)),Math.max(8,Math.min(maxTabY(),dragging.top+dy)));
    e.preventDefault();
  });
  function endTabDrag(e,cancelled){
    if(!dragging||dragging.id!==e.pointerId)return;
    if(dragging.moved&&!cancelled){
      var x=Math.max(0,Math.min(window.innerWidth-TAB_W,dragging.left+e.clientX-dragging.startX));
      var y=Math.max(8,Math.min(maxTabY(),dragging.top+e.clientY-dragging.startY));
      tabPos={edge:x+TAB_W/2<window.innerWidth/2?'left':'right',y:(y-8)/Math.max(1,maxTabY()-8)};
      try{localStorage.setItem(positionKey,JSON.stringify(tabPos));}catch(err){}
      suppressClick=true;setTimeout(function(){suppressClick=false;},400);
    }
    dragging=null;root.classList.remove('wbp-dragging');applyTabPosition();
  }
  ap.template.miniSwitcher.addEventListener('pointerup',function(e){endTabDrag(e,false);});
  ap.template.miniSwitcher.addEventListener('pointercancel',function(e){endTabDrag(e,true);});
  // 展开的播放器：按住歌名区域拖到任意位置（桌面、手机都行），位置存本浏览器；双击歌名区域回到默认位置。
  var moveKey='wbp_player_pos_v1', off={x:0,y:0}, applied={x:0,y:0}, mv=null, handle=root.querySelector('.aplayer-music');
  try{var so=JSON.parse(localStorage.getItem(moveKey));if(so&&isFinite(so.x)&&isFinite(so.y))off={x:+so.x,y:+so.y};}catch(e){}
  function putOff(x,y){applied={x:Math.round(x),y:Math.round(y)};root.style.setProperty('--wbp-dx',applied.x+'px');root.style.setProperty('--wbp-dy',applied.y+'px');placeLib();}
  // 播放器拖到上半屏时曲库放不下，就翻到播放器下方（libFlip）；翻下去底部还是超出视口（手机从半屏把手展开时常见），
  // 就把歌曲列表的最大高度减掉超出的部分（libCut，列表至少留 LIB_MIN_LIST），面板整体仍贴在播放器下方。
  // 左右任一边超出视口时整体平移收回，离边至少 LIB_EDGE（libShift）。桌面上曲库和本体同宽同左，正常不会触发，这是兜底。
  var libFlip=0,libShift=0,libCut=0,LIB_EDGE=4,LIB_MIN_LIST=96,libList=ap.template.list.querySelector('ol');
  function setLibVar(name,v){root.style.setProperty(name,v+'px');}
  // 曲库左边和宽度直接量播放器本体（去掉拖动位移）后写到行内样式：不管 CSS 断点怎么改、什么尺寸的屏幕，两者都自动对齐。
  function syncLibBox(){
    var b=ap.template.body.getBoundingClientRect();if(!b.width||b.width<120){return;}
    var l=Math.round(b.left-applied.x),w=Math.round(b.width),ps=panel.style;
    if(ps.left!==l+'px'){ps.left=l+'px';}if(ps.right!=='auto'){ps.right='auto';}if(ps.width!==w+'px'){ps.width=w+'px';}
  }
  function placeLib(){
    if(panel.hidden||ap.mode==='mini'){return;}
    syncLibBox();
    var r=panel.getBoundingClientRect();if(!r.width){return;}
    var vh=window.innerHeight,vw=window.innerWidth,h0=r.height+libCut,nb=r.bottom-libFlip,f=0,cut=0;
    if(nb-h0<LIB_EDGE){
      var top=ap.template.body.getBoundingClientRect().bottom+8,over=top+h0-(vh-LIB_EDGE);
      if(over>0&&libList){cut=Math.max(0,Math.min(Math.ceil(over),libList.getBoundingClientRect().height+libCut-LIB_MIN_LIST));}
      f=Math.round(top-(nb-(h0-cut)));
    }
    if(cut!==libCut){libCut=cut;setLibVar('--wbp-lib-cut',libCut);}
    if(f!==libFlip){libFlip=f;setLibVar('--wbp-lib-flip',libFlip);}
    var nl=r.left-libShift,nr=nl+r.width,s=0;
    if(r.width>vw-2*LIB_EDGE||nl<LIB_EDGE){s=LIB_EDGE-nl;}else if(nr>vw-LIB_EDGE){s=vw-LIB_EDGE-nr;}
    s=s>0?Math.ceil(s):Math.floor(s);
    if(s!==libShift){libShift=s;setLibVar('--wbp-lib-shift',libShift);}
  }
  // 列表实际高度和预估有出入（歌少时列表没到最大高度），下一帧按真实尺寸再校正一次。
  function placeLibSoon(){placeLib();setTimeout(placeLib,0);}
  ap.on('listshow',placeLibSoon);
  ['listadd','listremove','listclear'].forEach(function(ev){ap.on(ev,placeLibSoon);});
  window.addEventListener('resize',function(){placeLib();});
  // 窗口变化时 fitOff 把播放器挪回视口，本体的 transform 有 .3s 过渡，过渡途中量到的是旧位置；过渡结束再按最终位置算一次。
  ap.template.body.addEventListener('transitionend',function(e){if(e.target===ap.template.body&&e.propertyName==='transform'){placeLib();}});
  colorControl.addEventListener('click',placeLibSoon);
  function clampTo(home,b,x,y){return {x:Math.max(4-home.left,Math.min(window.innerWidth-b.width-4-home.left,x)),y:Math.max(4-home.top,Math.min(window.innerHeight-b.height-4-home.top,y))};}
  function homeRect(){var b=ap.template.body.getBoundingClientRect();return {home:{left:b.left-applied.x,top:b.top-applied.y},b:b};}
  function fitOff(){if(ap.mode==='mini'||mv)return;var r=homeRect();if(!r.b.width)return;off=clampTo(r.home,r.b,off.x,off.y);putOff(off.x,off.y);}
  putOff(off.x,off.y);setTimeout(fitOff,400);
  window.addEventListener('resize',function(){fitOff();});
  // 收起 ↔ 展开跟着位置走：从把手展开时贴着把手那一侧、同一高度展开；展开状态收起时把手吸到播放器所在那一侧、同一高度。
  var preRect=null;
  ap.template.miniSwitcher.addEventListener('pointerdown',function(){preRect=ap.mode==='mini'?null:ap.template.body.getBoundingClientRect();},true);
  ap.template.miniSwitcher.addEventListener('click',function(){
    if(suppressClick)return;
    if(ap.mode==='mini'){
      var pr=preRect||null;preRect=null;
      if(pr&&pr.width){tabPos={edge:pr.left+pr.width/2<window.innerWidth/2?'left':'right',y:Math.max(0,Math.min(1,(pr.top+pr.height/2-26-8)/Math.max(1,maxTabY()-8)))};try{localStorage.setItem(positionKey,JSON.stringify(tabPos));}catch(e){}applyTabPosition();}
      return;
    }
    preRect=null;
    root.classList.add('wbp-moving');putOff(0,0);
    var b=ap.template.body.getBoundingClientRect(),home={left:b.left,top:b.top};
    var tabTop=8+tabPos.y*(maxTabY()-8);
    var tx=tabPos.edge==='left'?4:window.innerWidth-b.width-4,ty=tabTop+26-b.height/2;
    off=clampTo(home,b,tx-home.left,ty-home.top);putOff(off.x,off.y);saveOff();
    requestAnimationFrame(function(){requestAnimationFrame(function(){root.classList.remove('wbp-moving');});});
  });
  function saveOff(){try{localStorage.setItem(moveKey,JSON.stringify(off));}catch(e){}}
  if(handle){
    handle.title='按住拖动播放器，双击回到原位';
    handle.addEventListener('pointerdown',function(e){
      if(ap.mode==='mini'||(e.pointerType==='mouse'&&e.button!==0))return;
      var r=homeRect();mv={id:e.pointerId,sx:e.clientX,sy:e.clientY,base:{x:applied.x,y:applied.y},home:r.home,b:r.b,moved:false};
      try{handle.setPointerCapture(e.pointerId);}catch(err){}
    });
    handle.addEventListener('pointermove',function(e){
      if(!mv||mv.id!==e.pointerId)return;
      var dx=e.clientX-mv.sx,dy=e.clientY-mv.sy;
      if(!mv.moved&&Math.hypot(dx,dy)<5)return;
      mv.moved=true;root.classList.add('wbp-moving');
      off=clampTo(mv.home,mv.b,mv.base.x+dx,mv.base.y+dy);putOff(off.x,off.y);e.preventDefault();
    });
    var endMove=function(e){if(!mv||mv.id!==e.pointerId)return;if(mv.moved)saveOff();mv=null;root.classList.remove('wbp-moving');};
    handle.addEventListener('pointerup',endMove);handle.addEventListener('pointercancel',endMove);
    handle.addEventListener('dblclick',function(){off={x:0,y:0};putOff(0,0);saveOff();});
  }
  /* 音量条（2026-12-03 用户反馈「无法用鼠标调节」）：APlayer 用 offsetTop 链算音量条位置，量不到上面 --wbp-dx/--wbp-dy 的 transform 位移，
     播放器拖离原位后点哪都算成 0 或 1（往上拖过就总是 1）。这里在音量条外层捕获阶段接管 mousedown，按 getBoundingClientRect 的真实位置算，
     拦住 APlayer 自己的处理；手机 APlayer 本来就不绑音量条，这里也只认鼠标。 */
  (function(){
    var vWrap=ap.template.volumeBarWrap,vBar=ap.template.volumeBar,vOuter=vWrap&&vWrap.parentNode;
    if(!vWrap||!vBar||!vOuter)return;
    function volAt(e){var r=vBar.getBoundingClientRect();if(!r.height)return null;return Math.max(0,Math.min(1,1-(e.clientY-r.top)/r.height));}
    function setVol(e){var v=volAt(e);if(v!==null)ap.volume(v);}
    vOuter.addEventListener('mousedown',function(e){
      if(e.button!==0||!vWrap.contains(e.target))return;
      e.stopPropagation();e.preventDefault();
      vWrap.classList.add('aplayer-volume-bar-wrap-active');setVol(e);
      var move=function(ev){setVol(ev);ev.preventDefault();};
      var up=function(ev){document.removeEventListener('mousemove',move,true);document.removeEventListener('mouseup',up,true);
        vWrap.classList.remove('aplayer-volume-bar-wrap-active');setVol(ev);};
      document.addEventListener('mousemove',move,true);document.addEventListener('mouseup',up,true);
    },true);
  })();
  /* 进度条（2026-12-03）：与上面音量条同因，APlayer 用 offsetLeft 链算进度条位置，量不到 transform 位移，
     播放器拖离原位后点中间会跳到结尾或开头。同样在外层捕获阶段接管 mousedown / touchstart，按 getBoundingClientRect 算。 */
  (function(){
    var pWrap=ap.template.barWrap,pOuter=pWrap&&pWrap.parentNode;
    if(!pWrap||!pOuter)return;
    function pctAt(e){var r=pWrap.getBoundingClientRect(),x=e.changedTouches&&e.changedTouches.length?e.changedTouches[0].clientX:e.clientX;
      if(!r.width||typeof x!=='number')return null;return Math.max(0,Math.min(1,(x-r.left)/r.width));}
    function show(p){ap.bar.set('played',p,'width');var d=ap.duration||(ap.audio&&ap.audio.duration)||0;
      if(ap.lrc)ap.lrc.update(p*d);if(ap.template.ptime&&ap.constructor){try{ap.template.ptime.innerHTML=fmtT(p*d);}catch(x){}}}
    function fmtT(s){s=isFinite(s)?Math.floor(s):0;var h=Math.floor(s/3600),m=Math.floor((s-h*3600)/60),c=s-h*3600-m*60;
      var a=h>0?[h,m,c]:[m,c];for(var i=0;i<a.length;i++)a[i]=a[i]<10?'0'+a[i]:''+a[i];return a.join(':');}
    var lastTouch=0;
    function start(e,touch){
      if(!pWrap.contains(e.target))return;
      if(touch)lastTouch=Date.now();
      else if(e.button!==0||Date.now()-lastTouch<800){e.stopPropagation();return;}  // 触屏点按后浏览器补发的 mousedown 不再重复跳转
      e.stopPropagation();if(!touch)e.preventDefault();
      var mv=touch?'touchmove':'mousemove',en=touch?'touchend':'mouseup',last=pctAt(e);
      ap.disableTimeupdate=true;if(last!==null)show(last);
      var move=function(ev){var p=pctAt(ev);if(p!==null){last=p;show(p);}if(ev.cancelable)ev.preventDefault();};
      var up=function(ev){document.removeEventListener(mv,move,true);document.removeEventListener(en,up,true);
        if(touch)document.removeEventListener('touchcancel',up,true);
        var p=pctAt(ev);if(p===null)p=last;
        if(p!==null){show(p);var d=ap.duration||(ap.audio&&ap.audio.duration)||0;if(d)ap.seek(p*d);}
        ap.disableTimeupdate=false;};
      document.addEventListener(mv,move,{capture:true,passive:false});document.addEventListener(en,up,true);
      if(touch)document.addEventListener('touchcancel',up,true);
    }
    pOuter.addEventListener('mousedown',function(e){start(e,false);},true);
    pOuter.addEventListener('touchstart',function(e){start(e,true);},{capture:true,passive:true});
  })();
  // 锁屏 / 控制中心 / 耳机线控：Media Session。设置了上一首/下一首，iOS 就不再显示 ±10 秒。
  if ('mediaSession' in navigator) {
    var msS = navigator.mediaSession, msLast = 0;
    var msMeta = function () {
      var a = ap.list.audios[ap.list.index];
      if (!a || typeof MediaMetadata === 'undefined') return;
      var art = [];
      try { if (a.cover) art.push({src: new URL(a.cover, location.href).href, sizes: '256x256', type: 'image/jpeg'}); } catch (e) {}
      try { msS.metadata = new MediaMetadata({title: a.name || '', artist: a.artist || '', album: (function(){try{return (window.top.document.title||'工作台');}catch(e){return document.title||'工作台';}})(), artwork: art}); } catch (e) {}
    };
    var msPos = function (force) {
      var au = ap.audio, now = Date.now();
      // 播放状态以真实音频为准：切歌时的瞬时 pause、静音保活停下都可能把锁屏按钮留在「暂停」。
      if (au) { var st = au.paused ? 'paused' : 'playing'; try { if (msS.playbackState !== st) msS.playbackState = st; } catch (e) {} }
      if (!msS.setPositionState || !au || !isFinite(au.duration) || au.duration <= 0) return;
      if (!force && now - msLast < 1000) return;
      msLast = now;
      try { msS.setPositionState({duration: au.duration, playbackRate: au.playbackRate || 1, position: Math.min(au.currentTime || 0, au.duration)}); } catch (e) {}
    };
    var msAct = function (name, fn) { try { msS.setActionHandler(name, fn); } catch (e) {} };
    // 后台切歌：iOS 在旧曲停下、新曲还在缓冲的空档会把页面挂起，要等打开页面才继续。
    // 切歌时用 Web Audio 放静音撑住音频会话，新曲真正 playing 后再挂起。
    // 不能用第二个 <audio>：iOS 锁屏的播放/暂停按钮会跟着那个静音元素走，主音频在放也显示三角形。
    var AC = window.AudioContext || window.webkitAudioContext, ctx = null, keepOn = false;
    var keepUnlock = function () {
      if (ctx || !AC) return;
      try {
        ctx = new AC();
        var src = ctx.createBufferSource(); src.buffer = ctx.createBuffer(1, ctx.sampleRate / 2, ctx.sampleRate); src.loop = true;
        src.connect(ctx.destination); src.start(0);
        if (!keepOn && ctx.suspend) ctx.suspend();
      } catch (e) { ctx = null; }
    };
    ['touchend', 'click', 'keydown'].forEach(function (t) { document.addEventListener(t, keepUnlock, true); });
    var keepStart = function () { keepOn = true; try { if (ctx && ctx.state !== 'running') { var pr = ctx.resume(); if (pr && pr.catch) pr.catch(function () {}); } } catch (e) {} };
    var keepStop = function () { var was = keepOn; keepOn = false; try { if (ctx && ctx.state === 'running') { var pr = ctx.suspend(); if (pr && pr.catch) pr.catch(function () {}); } } catch (e) {} if (was) setTimeout(function () { msPos(true); }, 300); };
    var apPause = ap.pause; ap.pause = function () { keepStop(); return apPause.apply(this, arguments); };
    // 换曲后立刻换锁屏信息，并清掉旧曲进度（新曲时长要等元数据，旧进度不清会被 iOS 接着往前推）。
    var msSwitched = function () {
      msMeta();
      try { if (msS.setPositionState) msS.setPositionState(); } catch (e) {}
      try { msS.playbackState = 'playing'; } catch (e) {}
    };
    // 同步完成：保活先开 → 换源 → 主音频 play，不等任何异步。
    var msJump = function (back) {
      keepStart();
      if (back) ap.skipBack(); else ap.skipForward();
      ap.play(); msSwitched();
    };
    // iOS 会忽略音频成为「正在播放」之前注册的处理器（仍显示 ±10 秒），所以每次 playing 都重注册一遍。
    var msBind = function () {
      msAct('play', function () { ap.play(); try { msS.playbackState = 'playing'; } catch (e) {} });
      msAct('pause', function () { ap.pause(); try { msS.playbackState = 'paused'; } catch (e) {} msPos(true); });
      msAct('previoustrack', function () { msJump(true); });
      msAct('nexttrack', function () { msJump(false); });
      msAct('seekto', function (d) { if (d && typeof d.seekTime === 'number') { ap.seek(d.seekTime); msPos(true); } });
      msAct('seekbackward', null); msAct('seekforward', null);
    };
    msBind();
    ap.on('playing', function () { keepStop(); msBind(); msMeta(); msPos(true); });
    // 一首放完自动下一首：APlayer 自己的 ended 处理已换源并 play；这里开保活撑过缓冲空档，并立即更新锁屏信息。
    ap.on('ended', function () { if (ap.list.audios.length > 1 && ap.options.loop !== 'one') { keepStart(); ap.play(); msSwitched(); } });
    ap.on('error', function () { setTimeout(keepStop, 2500); });
    ap.on('listswitch', function () { setTimeout(function () { msMeta(); msPos(true); }, 0); });
    ap.on('play', function () { msMeta(); try { msS.playbackState = 'playing'; } catch (e) {} msPos(true); });
    ap.on('pause', function () { setTimeout(function () { msPos(true); }, 300); });
    ap.on('loadedmetadata', function () { msMeta(); msPos(true); });
    ap.on('timeupdate', function () { msPos(false); });
    // 锁屏进度是按「上次报的位置 + 流逝时间」自己往前走的；缓冲卡顿、拖动、时长变化后都要立刻重报，不然和页面对不上。
    ['waiting', 'stalled', 'seeked', 'durationchange', 'ratechange', 'canplay'].forEach(function (ev) { ap.on(ev, function () { msPos(true); }); });
  }
  /* 续播（2026-11-28）：播放状态存服务器 /api/player/state（data/player_state.json），换设备接着放。
     设备 id 前端随机生成存 localStorage wbp_player_device_v1，名称按 UA 粗略推断；wbp_player_resume_v1 记本机见过/写过的最新服务器 updated。
     本设备真正放过歌（rsOwned）才上报：播放中每 15 秒；暂停、切歌、拖进度、循环/随机变化时也报，统一节流 2 秒、只发最新一份；
     队列没变就不重复带。页面隐藏 / pagehide 用 fetch keepalive（能带 X-WB；sendBeacon 带不了自定义头，不用），超过 60KB 就不带队列。
     失败静默退避重试（5 秒起，最多 60 秒），4xx 不重试；上报从不碰 audio，不影响播放。
     打开页面：服务器记录比本地记的新（或就是本机写的）→ 恢复到那首歌和进度、保持暂停，条上提示「从 iPhone 接着放：歌名 2:31」，点一下从那里播放。
     另一台设备 30 秒内更新过且在放 →「另一台设备（X）正在播放 · 在这里接着放」，进度按经过时间估算。本地正在播放时一律不恢复、不提示。
     切回本页（visibilitychange）且本地没在放时再查一次，别的设备有新记录只提示，点了才换歌。 */
  var RS_DEV = 'wbp_player_device_v1', RS_SEEN = 'wbp_player_resume_v1', RS_URL = '/api/player/state';
  var RS_QMAX = 500, RS_EVERY = 15000, RS_GAP = 2000, RS_LIVE = 30000, RS_KA_MAX = 60000;
  function rsId() {
    var c = 'abcdefghijklmnopqrstuvwxyz0123456789', s = 'd', b = null, i;
    try { b = new Uint8Array(16); (window.crypto || window.msCrypto).getRandomValues(b); } catch (e) { b = null; }
    for (i = 0; i < 16; i++) s += c.charAt((b ? b[i] : Math.floor(Math.random() * 256)) % 36);
    return s;
  }
  function rsDevName() {
    var u = navigator.userAgent || '';
    if (/iPhone|iPod/.test(u)) return 'iPhone';
    if (/iPad/.test(u) || (/Macintosh/.test(u) && navigator.maxTouchPoints > 1)) return 'iPad';
    if (/Android/.test(u)) return /Mobile/.test(u) ? 'Android 手机' : 'Android 平板';
    if (/Windows/.test(u)) return 'Windows';
    if (/Macintosh|Mac OS X/.test(u)) return 'Mac';
    if (/CrOS/.test(u)) return 'Chromebook';
    if (/Linux/.test(u)) return 'Linux';
    return '浏览器';
  }
  var rsDev = {id: '', name: rsDevName()};
  try { rsDev.id = localStorage.getItem(RS_DEV) || ''; } catch (e) {}
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(rsDev.id)) { rsDev.id = rsId(); try { localStorage.setItem(RS_DEV, rsDev.id); } catch (e) {} }
  var rsOwned = false, rsQuiet = 0, rsLastAt = 0, rsSeen = 0, rsQSent = '';
  try { rsSeen = parseInt(localStorage.getItem(RS_SEEN), 10) || 0; } catch (e) {}
  function rsMark(upd) { if (upd > rsSeen) { rsSeen = upd; try { localStorage.setItem(RS_SEEN, String(upd)); } catch (e) {} } }
  function rsTime(sec) { sec = Math.max(0, Math.floor(sec || 0)); var m = Math.floor(sec / 60), x = sec % 60; return m + ':' + (x < 10 ? '0' : '') + x; }
  function rsSnap(withQueue, playing) {
    var a = ap.list.audios[ap.list.index], au = ap.audio;
    if (!a || !a.nd) return null;
    rsLastAt = Math.max(Date.now(), rsLastAt + 1);
    var s = {device: {id: rsDev.id, name: rsDev.name}, at: rsLastAt, song: a.nd,
      position: Math.round((au.currentTime || 0) * 10) / 10, playing: playing == null ? !au.paused : playing,
      loop: ap.options.loop, order: ap.options.order};
    if (isFinite(au.volume)) s.volume = Math.round(au.volume * 100) / 100;
    if (withQueue) {   // 队列最多 RS_QMAX 首：以当前歌为中心截一段
      var list = ap.list.audios, i = ap.list.index, q = [], idx = -1, k;
      var from = Math.max(0, Math.min(i - Math.floor(RS_QMAX / 2), list.length - RS_QMAX));
      for (k = from; k < list.length && q.length < RS_QMAX; k++) { if (list[k].nd) { if (k === i) idx = q.length; q.push(list[k].nd); } }
      if (idx >= 0) { s.queue = q; s.index = idx; }
    }
    return s;
  }
  function rsSig(s) { if (!s.queue) return ''; var ids = [], i; for (i = 0; i < s.queue.length; i++) ids.push(s.queue[i].id); return s.index + '#' + ids.join('|'); }
  function rsPost(s, keep) {
    return fetch(RS_URL, {method: 'POST', credentials: 'same-origin', keepalive: !!keep, cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-WB': '1'}, body: JSON.stringify(s)}).then(function (r) {
      return r.json().then(function (d) {
        if (!r.ok || !d.ok) { var er = new Error(d.msg || 'fail'); er.status = r.status; throw er; }
        return d;
      }, function () { var er = new Error('bad json'); er.status = r.status; throw er; });
    });
  }
  var rsPending = null, rsSending = false, rsTimer = null, rsTry = 0, rsLastSend = 0;
  function rsFlush() {
    if (rsSending || rsTimer || !rsPending) return;
    var wait = RS_GAP - (Date.now() - rsLastSend);
    if (wait > 0) { rsTimer = setTimeout(function () { rsTimer = null; rsFlush(); }, wait); return; }
    var s = rsPending, sig = rsSig(s), withQ = !!(sig && sig !== rsQSent);
    rsPending = null;
    if (!withQ) { delete s.queue; delete s.index; }
    rsSending = true; rsLastSend = Date.now();
    rsPost(s, false).then(function (d) {
      rsSending = false; rsTry = 0;
      if (withQ) rsQSent = sig;
      if (d.updated) rsMark(d.updated);
      rsFlush();
    }, function (e) {
      rsSending = false;
      var st = e && e.status;
      if (st >= 400 && st < 500 && st !== 408 && st !== 429) { rsTry = 0; rsFlush(); return; }   // 登录失效/内容不合法：重试没用
      if (!rsPending) rsPending = s;
      rsTry++;
      rsTimer = setTimeout(function () { rsTimer = null; rsFlush(); }, Math.min(60000, 5000 * Math.pow(2, rsTry - 1)));
    });
  }
  function rsReport() {
    if (!rsOwned || rsQuiet || typeof fetch !== 'function') return;
    var s = rsSnap(true);
    if (s) { rsPending = s; rsFlush(); }
  }
  // 页面隐藏/关闭：立即发一份 keepalive（不受节流），关闭时 playing 记成 false（页面没了，歌也停了）。
  function rsBeacon(closing) {
    if (!rsOwned || rsQuiet || typeof fetch !== 'function') return;
    var s = rsSnap(true, closing ? false : null), sig;
    if (!s) return;
    sig = rsSig(s);
    if (!sig || sig === rsQSent || JSON.stringify(s).length > RS_KA_MAX) { delete s.queue; delete s.index; sig = ''; }
    rsPending = null;
    try {
      rsPost(s, true).then(function (d) { if (sig) rsQSent = sig; if (d.updated) rsMark(d.updated); }, function () {});
    } catch (e) {}
  }
  setInterval(function () { if (!ap.audio.paused) rsReport(); }, RS_EVERY);
  ap.on('play', function () { rsOwned = true; rsHide(); rsReport(); });
  ap.on('pause', function () { rsReport(); });
  ap.on('seeked', function () { if (!rsQuiet) rsReport(); });
  ap.on('listswitch', function () { rsSeekTok++; if (!rsQuiet) setTimeout(rsReport, 0); });
  [ap.template.loop, ap.template.order].forEach(function (b) { if (b) b.addEventListener('click', function () { if (!rsQuiet) setTimeout(rsReport, 0); }); });
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') rsBeacon(false);
    else if (ap.audio.paused) resumeCheck(true);
  });
  window.addEventListener('pagehide', function () { rsBeacon(true); });

  var rsHint = null, rsHintTimer = null, rsSrvNow = 0, rsFetchedAt = 0, rsSeekTok = 0;
  function rsLive(st) { return !!(st.playing && st.device.id !== rsDev.id && rsSrvNow - st.updated < RS_LIVE); }
  // 进度：在放的另一台设备按「服务器时间差 + 本页取到记录后过去的时间」往前推，不靠两台设备的时钟。
  function rsPos(st) {
    var p = st.position || 0, d = st.song.duration || 0;
    if (rsLive(st)) p += Math.max(0, (rsSrvNow - st.updated) + (Date.now() - rsFetchedAt)) / 1000;
    if (d > 0 && p > d - 1) p = Math.max(0, d - 1);
    return p;
  }
  function rsSetModes(st) {
    var i;
    for (i = 0; i < 3 && ap.template.loop && ap.options.loop !== st.loop; i++) ap.template.loop.click();
    if (ap.template.order && ap.options.order !== st.order) ap.template.order.click();
  }
  // 换到记录里的队列和那首歌（暂停，不自动播放）。曲库选择框多一项「接着放的队列」。
  function rsApply(st) {
    rsQuiet++;
    try {
      var hasQ = st.queue && st.queue.length, q = hasQ ? st.queue : [st.song], idx = hasQ ? st.index : 0;
      resumeQ = q;
      var opt = select.querySelector('option[value=resume]');
      if (!opt) { opt = document.createElement('option'); opt.value = 'resume'; select.insertBefore(opt, select.firstChild); }
      opt.textContent = '接着放的队列（' + q.length + ' 首）';
      select.value = 'resume';
      loadSelection();
      rsSetModes(st);
      if (ap.list.index !== idx) ap.list.switch(idx);
    } finally { rsQuiet--; }
  }
  function rsIsCur(st) { var a = ap.list.audios[ap.list.index]; return !!(a && a.nd && a.nd.id === st.song.id); }
  // 跳到 pos：元数据没到时先设 currentTime（浏览器记作起播位置），到了再校正一次；中途换歌就作废。
  function rsSeekTo(pos, play) {
    var tok = ++rsSeekTok, au = ap.audio;
    var go = function () { if (tok === rsSeekTok && pos > 0 && Math.abs((au.currentTime || 0) - pos) > 1) ap.seek(pos); };
    if (au.readyState >= 1 && au.duration > 0) go();
    else {
      try { if (pos > 0) au.currentTime = pos; } catch (e) {}
      var once = function () { au.removeEventListener('loadedmetadata', once); go(); };
      au.addEventListener('loadedmetadata', once);
    }
    if (play) ap.play();
  }
  function rsHide() {
    if (rsHintTimer) { clearInterval(rsHintTimer); rsHintTimer = null; }
    if (rsHint && rsHint.parentNode) rsHint.parentNode.removeChild(rsHint);
    rsHint = null;
  }
  // 完整播放器：贴在播放器上方（贴顶时放下方），同宽；收起把手/封面模式：屏幕底部居中一条（手机在底部导航之上）。
  function rsPlace() {
    if (!rsHint) return;
    var b = ap.template.body.getBoundingClientRect(), full = isFull() && b.width > 120, s = rsHint.style;
    rsHint.classList.toggle('wbp-resume-float', !full);
    if (full) {
      s.left = Math.round(b.left) + 'px'; s.width = Math.round(b.width) + 'px';
      s.top = Math.round(b.top >= 46 ? b.top - 40 : b.bottom + 6) + 'px';
    } else { s.left = ''; s.width = ''; s.top = ''; }
  }
  function rsShow(text, btn, onGo) {
    rsHide();
    var el = document.createElement('div'), go = document.createElement('button'), x = document.createElement('button'), t = document.createElement('span');
    el.className = 'wbp-resume'; el.setAttribute('role', 'status');
    go.type = 'button'; go.className = 'wbp-resume-go';
    go.innerHTML = '<span class="wbp-resume-ico" aria-hidden="true">&#9654;</span>';
    t.className = 'wbp-resume-text'; t.textContent = text; go.appendChild(t);
    if (btn) { var bb = document.createElement('span'); bb.className = 'wbp-resume-btn'; bb.textContent = btn; go.appendChild(bb); }
    go.title = btn ? text + ' · ' + btn : text;
    go.addEventListener('click', function () { rsHide(); onGo(); });
    x.type = 'button'; x.className = 'wbp-resume-x'; x.setAttribute('aria-label', '不用了'); x.title = '不用了'; x.textContent = '×';
    x.addEventListener('click', rsHide);
    el.appendChild(go); el.appendChild(x);
    document.body.appendChild(el);
    rsHint = el; rsPlace();
    rsHintTimer = setInterval(rsPlace, 300);   // 播放器拖动/展开收起/切封面模式时跟着走
  }
  function resumeCheck(fromVisible) {
    if (typeof fetch !== 'function') return;
    fetch(RS_URL, {credentials: 'same-origin', cache: 'no-store', headers: {'X-WB': '1'}}).then(function (r) {
      return r.json().then(function (d) { if (!r.ok || !d.ok) throw new Error('x'); return d; });
    }).then(function (d) {
      var st = d && d.state;
      if (!st || !st.song || !st.device) return;
      if (knownSources && sidOf(st.song.id) !== 'nd' && !knownSources[sidOf(st.song.id)]) return;   // 记录里的歌所在音源已删除
      rsSrvNow = +d.now || st.updated; rsFetchedAt = Date.now();
      if (!ap.audio.paused) return;                      // 本地正在播放：不打断
      var own = st.device.id === rsDev.id;
      if (fromVisible ? (own || st.updated <= rsSeen) : (rsOwned || (!own && st.updated <= rsSeen))) return;
      var live = rsLive(st), name = st.device.name || '另一台设备';
      if (!fromVisible) { rsApply(st); rsSeekTo(rsPos(st), false); }
      var onGo = function () { if (!rsIsCur(st)) rsApply(st); rsSeekTo(rsPos(st), true); };
      if (live) rsShow('另一台设备正在播放（' + name + '）', '在这里接着放', onGo);   // 放不下时截掉的是设备名
      else rsShow((own ? '接着放：' : '从 ' + name + ' 接着放：') + (st.song.title || '未命名曲目') + ' ' + rsTime(st.position), '', onGo);
      rsMark(st.updated);
    }).catch(function () {});
  }
  // 按当前源的能力集摆曲库：排序/搜索/全部歌曲；源名和切换下拉（有两个以上源才显示下拉）。
  function applySource() {
    if (!srcInfo) { sourceBar.hidden = true; return; }
    sourceBar.hidden = false; sourceName.textContent = srcInfo.name || '';
    var list = [], ids = {};
    (knownSourcesList || []).forEach(function (s) { ids[s.id] = 1; list.push(s); });
    knownSources = ids;
    sourceSelect.innerHTML = '';
    list.forEach(function (s) { var o = document.createElement('option'); o.value = s.id; o.textContent = s.name; if (s.id === srcInfo.id) o.selected = true; sourceSelect.appendChild(o); });
    sourceSelect.hidden = list.length < 2; sourceName.hidden = list.length >= 2;
    sort.hidden = !hasCap('sort'); searchForm.hidden = !hasCap('search');
    allOpt.textContent = hasCap('songs') ? '全部歌曲' : '搜索结果';
  }
  var knownSourcesList = null;
  function takeDirect(d) {
    direct = d.direct && d.base && d.q ? {base: d.base, q: d.q, sid: d.sid || 'nd'} : null;
    srcInfo = d.source && d.source.id ? d.source : null;
    knownSourcesList = d.sources && d.sources.length ? d.sources : (srcInfo ? [srcInfo] : null);
    applySource();
  }
  function start() {
    Array.prototype.slice.call(select.options).forEach(function (o) { if (o !== allOpt && o.value !== 'resume') select.removeChild(o); });
    var lists = request('/api/player/playlists').then(function(d){
      function add(p, kind){var o=document.createElement('option');o.value=p.id;o.textContent=(kind==='daily'?'☀ ':kind==='liked'?'♥ ':kind==='recent'?'↺ ':'')+p.name+(p.songCount?'（'+p.songCount+' 首）':'');select.appendChild(o);return o;}
      (d.special || []).forEach(function(p){ add(p, p.kind); });
      (hasCap('playlists') ? (d.playlists || []) : []).forEach(function(p){ add(p); });
    }).catch(function(e){ if (!hasCap('songs')) showStatus((e && e.message) || '歌单读取失败'); /* 全部歌曲仍可独立使用 */ });
    if (hasCap('songs')) { select.value = 'all'; return loadSelection(); }
    // 没有「全部歌曲」的源（网易云）：等歌单列表回来，默认选第一项（我喜欢）
    return lists.then(function () {
      var first = null;
      Array.prototype.forEach.call(select.options, function (o) { if (!first && o !== allOpt && o.value !== 'resume') first = o; });
      if (!first) return false;                                    // 没有歌单（多半是没登录）：留着上面的提示，搜索仍可用
      if (select.value !== 'resume') select.value = first.value;
      return loadSelection();
    });
  }
  // 曲库里切换音乐源：服务器记住新的当前源，然后按新源的能力集重摆曲库（当前在放的歌会停）。
  sourceSelect.addEventListener('change', function () {
    var id = sourceSelect.value; sourceSelect.disabled = true; showStatus('正在切换音乐源…');
    fetch('/api/player/source', {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-WB': '1'}, body: JSON.stringify({id: id})}).then(function (r) {
      return r.json().then(function (d) { if (!r.ok || !d.ok) throw new Error(d.msg || '切换失败'); return d; });
    }).then(function () { return request('/api/player/direct'); }).then(function (d) {
      takeDirect(d); generation++; search.value = ''; return start();
    }).catch(function (e) { showStatus((e && e.message) || '切换失败'); if (srcInfo) sourceSelect.value = srcInfo.id; })
      .then(function () { sourceSelect.disabled = false; });
  });
  function startResume() { resumeCheck(false); }
  request('/api/player/direct').then(takeDirect)
    .catch(function () {}).then(start).then(startResume, startResume);
})();
